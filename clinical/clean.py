"""Clean, standardise and de-identify the raw tables, and write them to the attached 'clean' database.

Each file follows the same three steps:
  1. staged_<file>: parsed columns plus `problem`, the first rule the row breaks (NULL if none)
  2. rows with a problem go to clean.rejected_rows, with the rule but never the raw values
  3. the rest go to clean.<file>, with made-up IDs and shifted dates
"""

from collections.abc import Sequence

from .database import Connection, single_value
from .drugs import generic_name
from .privacy import DATE_IN_TEXT, Pseudonymizer, find_text_naming_a_patient
from .rules import (
    LAB_LIMITS,
    LAYOUT,
    MAX_AGE,
    MAX_TEXT_LENGTH,
    REJECTIONS,
    UNIT_CONVERSIONS,
    UNIT_LABEL_FIXES,
    UNIT_SYNONYMS,
    WHY,
)

MACROS = f"""
-- The calendar date exactly as written. NULL when it is not a real date.
CREATE OR REPLACE TEMP MACRO as_date(s) AS
    CASE WHEN regexp_matches(s, '^\\d{{4}}-\\d{{2}}-\\d{{2}}($|[T ])') THEN try_cast(left(s, 10) AS DATE) END;
-- Whole years between two dates: one less if the birthday has not come yet that year.
CREATE OR REPLACE TEMP MACRO age_on(birth, d) AS
    year(d) - year(birth) - CASE WHEN month(d) * 100 + day(d) < month(birth) * 100 + day(birth) THEN 1 ELSE 0 END;
-- Unknown birth date must stay unknown: least(NULL, 90) would be 90.
CREATE OR REPLACE TEMP MACRO shown_age(birth, d) AS CASE WHEN birth IS NOT NULL THEN least(age_on(birth, d), {MAX_AGE}) END;
-- True if stop is a real date and not before start. The time of day only counts when both sides have one.
CREATE OR REPLACE TEMP MACRO stop_is_usable(start, stop) AS coalesce(
    as_date(stop) > as_date(start)
    OR (as_date(stop) = as_date(start) AND (length(start) = 10 OR length(stop) = 10 OR stop >= start)), false);
"""

OUTPUT_TABLES = """
-- counted_as: 'loaded row' counts the readable data rows from 1; 'line in file' is used for malformed rows.
CREATE TABLE clean.rejected_rows (
    source_file VARCHAR, row_number BIGINT, counted_as VARCHAR, patient_id VARCHAR, rule VARCHAR);
CREATE TABLE clean.rule_report (source_file VARCHAR, rule VARCHAR, action VARCHAR, rows BIGINT, why VARCHAR);
"""


def clean(con: Connection, ids: Pseudonymizer) -> None:
    con.execute(MACROS)
    con.execute(OUTPUT_TABLES)
    con.create_function("token", ids.token, ["VARCHAR", "VARCHAR"], "VARCHAR")
    con.create_function("shift_days", ids.shift_days, ["VARCHAR"], "INTEGER")
    con.create_function("generic_name", generic_name, ["VARCHAR"], "VARCHAR")

    con.execute("""INSERT INTO clean.rejected_rows
        SELECT source_file, line_number, 'line in file', NULL, 'malformed_row' FROM malformed_rows ORDER BY ALL""")
    _patients(con)
    _encounter_ids(con)
    _conditions(con)
    _medications(con)
    _observations(con)
    _report_rejections(con)


def _patients(con: Connection) -> None:
    con.execute(f"""
        CREATE TEMP TABLE staged_patients AS
        SELECT *, rowid + 1 AS row_number, as_date(BIRTHDATE) AS birth, as_date(DEATHDATE) AS death,
            CASE
                WHEN Id IS NULL THEN 'missing_patient_id'
                WHEN {_is_repeat("patients")} THEN 'repeated_row'
                WHEN row_number() OVER (PARTITION BY Id ORDER BY r.rowid) > 1 THEN 'conflicting_patient_id'
            END AS problem
        FROM raw_patients r;
        UPDATE staged_patients SET birth = NULL WHERE birth > current_date;

        -- The only link between real and made-up IDs. It lives in memory and is never written out.
        CREATE TEMP TABLE known_patients AS
        SELECT Id AS raw_id, token('PAT', Id) AS patient_id, shift_days(Id) AS shift, birth,
            CASE WHEN death < birth THEN NULL ELSE death END AS death
        FROM staged_patients WHERE problem IS NULL;

        INSERT INTO clean.rejected_rows
        SELECT 'patients', row_number, 'loaded row', token('PAT', Id), problem
        FROM staged_patients WHERE problem IS NOT NULL ORDER BY row_number;

        -- Sorted by the made-up ID so that row order does not give away who is who.
        CREATE TABLE clean.patients AS
        SELECT k.patient_id,
            token('NAME', concat_ws('|', PREFIX, FIRST, LAST, SUFFIX, MAIDEN)) AS name_id,
            token('ADDR', concat_ws('|', ADDRESS, CITY, STATE, COUNTY, ZIP)) AS address_id,
            token('SSN', SSN) AS ssn_id, token('DRV', DRIVERS) AS drivers_id, token('PASS', PASSPORT) AS passport_id,
            GENDER AS gender, RACE AS race, ETHNICITY AS ethnicity, k.death + k.shift AS death_date
        FROM staged_patients s JOIN known_patients k ON s.Id = k.raw_id
        WHERE problem IS NULL ORDER BY k.patient_id;
    """)
    good = "FROM staged_patients WHERE problem IS NULL"
    _report(con, "patients", "bad_birth_date_blanked", "fixed", f"SELECT count(*) {good} AND birth IS NULL")
    _report(
        con,
        "patients",
        "bad_death_date_blanked",
        "fixed",
        f"SELECT count(*) {good} AND DEATHDATE IS NOT NULL AND (death IS NULL OR death < birth)",
    )


def _encounter_ids(con: Connection) -> None:
    """Visits are shared between files, so each gets one made-up ID used everywhere."""
    con.execute("""
        CREATE TEMP TABLE encounters AS
        SELECT raw_id, token('ENC', raw_id) AS encounter_id FROM (
            SELECT ENCOUNTER AS raw_id FROM raw_conditions UNION SELECT ENCOUNTER FROM raw_medications
            UNION SELECT ENCOUNTER FROM raw_observations
        ) WHERE raw_id IS NOT NULL
    """)


def _conditions(con: Connection) -> None:
    con.execute(f"""
        CREATE TEMP TABLE staged_conditions AS
        SELECT r.*, r.rowid + 1 AS row_number, as_date(START) AS start_date,
            CASE WHEN stop_is_usable(START, STOP) THEN as_date(STOP) END AS stop_date,
            k.patient_id, k.shift, k.birth, CASE {_common_problems("conditions", "START")} END AS problem
        FROM raw_conditions r LEFT JOIN known_patients k ON r.PATIENT = k.raw_id;

        CREATE TEMP TABLE conditions_names AS {_most_common("DESCRIPTION", "staged_conditions WHERE problem IS NULL")};

        CREATE TABLE clean.conditions AS
        SELECT patient_id, encounter_id, CODE AS code, n.most_common AS description,
            start_date + shift AS start_date, stop_date + shift AS stop_date,
            shown_age(birth, start_date) AS age_at_start
        FROM staged_conditions s LEFT JOIN encounters ON ENCOUNTER = raw_id
            LEFT JOIN conditions_names n ON s.CODE = n.for_code
        WHERE problem IS NULL ORDER BY patient_id, start_date, code, row_number;
    """)
    _reject(con, "conditions")
    _report_descriptions(con, "conditions")
    _report_stops(con, "conditions")


def _medications(con: Connection) -> None:
    con.execute(f"""
        CREATE TEMP TABLE staged_medications AS
        SELECT r.*, r.rowid + 1 AS row_number, as_date(START) AS start_date,
            CASE WHEN stop_is_usable(START, STOP) THEN as_date(STOP) END AS stop_date,
            k.patient_id, k.shift, k.birth, CASE {_common_problems("medications", "START")} END AS problem
        FROM raw_medications r LEFT JOIN known_patients k ON r.PATIENT = k.raw_id;

        CREATE TEMP TABLE drug_names AS
        SELECT description, generic_name(description) AS generic_name
        FROM (SELECT DISTINCT DESCRIPTION AS description FROM raw_medications WHERE DESCRIPTION IS NOT NULL);

        CREATE TABLE clean.medications AS
        SELECT patient_id, encounter_id, token('PAYER', PAYER) AS payer_id, CODE AS code, d.generic_name,
            start_date + shift AS start_date, stop_date + shift AS stop_date,
            shown_age(birth, start_date) AS age_at_start,
            try_cast(DISPENSES AS INTEGER) AS dispenses, REASONCODE AS reason_code, REASONDESCRIPTION AS reason
        FROM staged_medications s LEFT JOIN encounters ON ENCOUNTER = raw_id
            LEFT JOIN drug_names d ON s.DESCRIPTION = d.description
        WHERE problem IS NULL ORDER BY patient_id, start_date, code, row_number;
    """)
    _reject(con, "medications")
    _report_stops(con, "medications")
    _report(
        con,
        "medications",
        "generic_drug_name",
        "fixed",
        """
        SELECT count(*) FROM staged_medications s JOIN drug_names d ON s.DESCRIPTION = d.description
        WHERE problem IS NULL AND d.generic_name <> s.DESCRIPTION""",
    )
    _report(
        con,
        "medications",
        "blank_drug_name_kept",
        "kept",
        "SELECT count(*) FROM staged_medications WHERE problem IS NULL AND DESCRIPTION IS NULL",
    )


def _observations(con: Connection) -> None:
    _load_unit_tables(con)
    find_text_naming_a_patient(con)
    con.execute(f"""
        CREATE TEMP TABLE parsed_observations AS
        SELECT r.*, r.rowid + 1 AS row_number, as_date(DATE) AS event_date,
            k.patient_id, k.shift, k.birth, k.death,
            TYPE IS DISTINCT FROM 'text' AS is_number,
            CASE WHEN isfinite(try_cast(VALUE AS DOUBLE)) THEN try_cast(VALUE AS DOUBLE) END AS number,
            CASE WHEN s.spelling IS NOT NULL THEN s.unit ELSE UNITS END AS spelled_unit,
            {_is_repeat("observations")} AS is_repeat
        FROM raw_observations r LEFT JOIN known_patients k ON r.PATIENT = k.raw_id
            LEFT JOIN unit_synonyms s ON lower(r.UNITS) = lower(s.spelling);

        CREATE TEMP TABLE labelled_observations AS
        SELECT p.*, coalesce(f.real_unit, spelled_unit) AS true_unit
        FROM parsed_observations p LEFT JOIN unit_label_fixes f
            ON p.CODE = f.loinc AND p.spelled_unit = f.label AND number BETWEEN f.low AND f.high;
        DROP TABLE parsed_observations;  -- each step copies 1.5 million rows, so free the one before

        -- One standard unit per test: the one we convert to, otherwise the most common one in the data.
        CREATE TEMP TABLE standard_units AS
        SELECT DISTINCT loinc, to_unit AS unit FROM unit_conversions
        UNION ALL
        SELECT for_code, most_common FROM ({_most_common("true_unit", "labelled_observations WHERE is_number")})
        WHERE for_code NOT IN (SELECT loinc FROM unit_conversions);

        CREATE TEMP TABLE converted_observations AS
        SELECT o.*, s.unit AS standard_unit, true_unit = s.unit AS already_standard,
            CASE WHEN true_unit = s.unit THEN number ELSE number * c.factor + c.add END AS standard_number
        FROM labelled_observations o LEFT JOIN standard_units s ON o.CODE = s.loinc AND is_number
            LEFT JOIN unit_conversions c ON o.CODE = c.loinc AND true_unit = c.from_unit;
        DROP TABLE labelled_observations;

        CREATE TEMP TABLE staged_observations AS
        SELECT o.*, CASE
                {_common_problems("observations", "DATE")}
                WHEN VALUE IS NULL THEN 'blank_value'
                WHEN is_number AND number IS NULL THEN 'not_a_number'
                WHEN is_number AND true_unit IS NULL THEN 'missing_unit'
                WHEN is_number AND standard_number IS NULL THEN 'unconvertible_unit'
                WHEN is_number AND standard_number NOT BETWEEN l.low AND l.high THEN 'impossible_value'
            END AS problem
        FROM converted_observations o LEFT JOIN lab_limits l ON o.CODE = l.loinc;
        DROP TABLE converted_observations;

        CREATE TEMP TABLE observations_names AS
        {_most_common("DESCRIPTION", "staged_observations WHERE problem IS NULL")};

        CREATE TABLE clean.observations AS
        SELECT patient_id, encounter_id, CODE AS code, n.most_common AS description,
            event_date + shift AS date, shown_age(birth, event_date) AS age,
            CASE WHEN is_number THEN standard_number END AS value_number,
            CASE WHEN NOT is_number AND length(VALUE) <= {MAX_TEXT_LENGTH}
                AND VALUE NOT IN (SELECT value FROM naming_text)
                AND NOT regexp_matches(VALUE, '{DATE_IN_TEXT}') THEN VALUE END AS value_text,
            CASE WHEN is_number THEN standard_unit END AS unit
        FROM staged_observations s LEFT JOIN encounters ON ENCOUNTER = raw_id
            LEFT JOIN observations_names n ON s.CODE = n.for_code
        WHERE problem IS NULL ORDER BY patient_id, date, code, row_number;
    """)
    _reject(con, "observations")
    _report_descriptions(con, "observations")
    kept = "SELECT count(*) FROM staged_observations WHERE problem IS NULL AND"
    _report(con, "observations", "timestamp_to_date", "fixed", f"{kept} length(DATE) > 10")
    _report(con, "observations", "unit_spelling", "fixed", f"{kept} UNITS IS DISTINCT FROM spelled_unit")
    _report(con, "observations", "unit_label_fixed", "fixed", f"{kept} spelled_unit IS DISTINCT FROM true_unit")
    _report(con, "observations", "unit_converted", "fixed", f"{kept} is_number AND NOT already_standard")
    _report(con, "observations", "text_withheld", "fixed", f"{kept} NOT is_number AND length(VALUE) > {MAX_TEXT_LENGTH}")
    _report(
        con,
        "observations",
        "name_in_text_withheld",
        "fixed",
        f"{kept} NOT is_number AND VALUE IN (SELECT value FROM naming_text)",
    )
    _report(
        con,
        "observations",
        "date_in_text_withheld",
        "fixed",
        f"{kept} NOT is_number AND length(VALUE) <= {MAX_TEXT_LENGTH} AND regexp_matches(VALUE, '{DATE_IN_TEXT}')",
    )
    _report(con, "observations", "blank_unit_kept", "kept", f"{kept} NOT is_number AND spelled_unit IS NULL")
    _report(
        con,
        "observations",
        "same_time_other_value_kept",
        "kept",
        """
        SELECT coalesce(sum(n), 0) FROM (SELECT count(*) AS n FROM staged_observations WHERE problem IS NULL
            GROUP BY PATIENT, CODE, DATE HAVING count(DISTINCT VALUE) > 1)""",
    )
    _report(con, "observations", "blank_encounter_kept", "kept", f"{kept} ENCOUNTER IS NULL")
    _report(con, "observations", "after_death_kept", "kept", f"{kept} event_date > death")


def _load_unit_tables(con: Connection) -> None:
    """Put the hand-written tables from rules.py where SQL can join to them."""
    tables: dict[str, Sequence[Sequence[object]]] = {
        "unit_synonyms (spelling VARCHAR, unit VARCHAR)": list(UNIT_SYNONYMS.items()),
        "unit_label_fixes (loinc VARCHAR, label VARCHAR, real_unit VARCHAR, low DOUBLE, high DOUBLE)": UNIT_LABEL_FIXES,
        "unit_conversions (loinc VARCHAR, from_unit VARCHAR, to_unit VARCHAR, factor DOUBLE, add DOUBLE)": UNIT_CONVERSIONS,
        "lab_limits (loinc VARCHAR, low DOUBLE, high DOUBLE)": [(c, *limits) for c, limits in LAB_LIMITS.items()],
    }
    for definition, rows in tables.items():
        con.execute(f"CREATE TEMP TABLE {definition}")
        marks = ", ".join("?" * len(rows[0]))
        con.executemany(f"INSERT INTO {definition.split()[0]} VALUES ({marks})", [list(r) for r in rows])


def _most_common(column: str, source: str) -> str:
    """SQL for the most common `column` of each CODE, as (for_code, most_common). Ties go to the first in the alphabet."""
    return f"""SELECT for_code, first(choice ORDER BY n DESC, choice) AS most_common FROM (
            SELECT CODE AS for_code, {column} AS choice, count(*) AS n
            FROM {source} AND {column} IS NOT NULL GROUP BY ALL
        ) GROUP BY for_code"""


def _is_repeat(table: str) -> str:
    """SQL that is true for the second and later copies of an identical row in the raw table `r`."""
    columns = ", ".join(f'"{c}"' for c in LAYOUT[table])
    return f"row_number() OVER (PARTITION BY {columns} ORDER BY r.rowid) > 1"


def _common_problems(table: str, date_column: str) -> str:
    """The WHEN branches shared by the three event files. The first match names the rejection."""
    repeat = "is_repeat" if table == "observations" else _is_repeat(table)
    return f"""
        WHEN {repeat} THEN 'repeated_row'
        WHEN PATIENT IS NULL THEN 'missing_patient_id'
        WHEN patient_id IS NULL THEN 'unknown_patient'
        WHEN CODE IS NULL THEN 'missing_code'
        WHEN as_date({date_column}) IS NULL THEN 'bad_date'
        WHEN as_date({date_column}) < birth THEN 'date_before_birth'
        WHEN as_date({date_column}) > current_date THEN 'date_in_future'"""


def _reject(con: Connection, table: str) -> None:
    con.execute(f"""INSERT INTO clean.rejected_rows
        SELECT '{table}', row_number, 'loaded row', token('PAT', PATIENT), problem
        FROM staged_{table} WHERE problem IS NOT NULL ORDER BY row_number""")


def _report(con: Connection, table: str, rule: str, action: str, count_sql: str) -> None:
    rows = single_value(con, count_sql)
    con.execute("INSERT INTO clean.rule_report VALUES (?, ?, ?, ?, ?)", [table, rule, action, rows, WHY[rule]])


def _report_stops(con: Connection, table: str) -> None:
    kept = f"SELECT count(*) FROM staged_{table} WHERE problem IS NULL AND"
    _report(con, table, "timestamp_to_date", "fixed", f"{kept} length(START) > 10")
    _report(con, table, "bad_stop_blanked", "fixed", f"{kept} STOP IS NOT NULL AND stop_date IS NULL")
    _report(con, table, "blank_stop_kept", "kept", f"{kept} STOP IS NULL")


def _report_descriptions(con: Connection, table: str) -> None:
    _report(
        con,
        table,
        "one_description_per_code",
        "fixed",
        f"""
        SELECT count(*) FROM staged_{table} s LEFT JOIN {table}_names n ON s.CODE = n.for_code
        WHERE problem IS NULL AND DESCRIPTION IS DISTINCT FROM n.most_common""",
    )


def _report_rejections(con: Connection) -> None:
    """One line per check, including the checks that found nothing."""
    for table, rules in REJECTIONS.items():
        for rule in rules:
            _report(
                con,
                table,
                rule,
                "rejected",
                f"SELECT count(*) FROM clean.rejected_rows WHERE source_file = '{table}' AND rule = '{rule}'",
            )
