"""Break our own pipeline: add bad rows to a copy of the data and show how each one is handled.

The bad lab rows are given to a patient who meets every condition of the research question except the
high HbA1c. If the pipeline believed any of them, the answer would go up by one. A last run with a
valid high result for the same patient proves that.
"""

import csv
import shutil
import tempfile
from collections import Counter
from pathlib import Path

import duckdb

from . import pipeline
from .cli import RESEARCH_QUESTION
from .query import Gate, Question, ask, matching_steps
from .rules import LAYOUT

HBA1C = {"CODE": "4548-4", "DESCRIPTION": "Hemoglobin A1c", "UNITS": "%", "TYPE": "numeric", "DATE": "2021-06-01T09:00:00Z"}


def demonstrate(data: Path, key_file: Path) -> bool:
    """Print the results. Returns True if every bad input was handled as expected."""
    question = Question.from_file(RESEARCH_QUESTION)
    with tempfile.TemporaryDirectory() as folder:
        folder = Path(folder)
        print("Running the pipeline on the original data...")
        before = pipeline.run(data, folder / "before.duckdb", key_file)
        target, can_change_answer = _patient_without_high_hba1c(data)
        cases = _bad_rows(target, _first_row(data / "patients.csv"), _first_row(data / "conditions.csv"))

        broken = folder / "broken"
        shutil.copytree(data, broken, ignore=lambda _, names: [n for n in names if n.removesuffix(".csv") not in LAYOUT])
        for _, table, row, _ in cases:
            _append(broken / f"{table}.csv", row)
        print(f"Running it again with {len(cases)} bad rows added...\n")
        after = pipeline.run(broken, folder / "after.duckdb", key_file)

        ok = _print_row_results(cases, _rule_counts(before), _rule_counts(after))
        same = _answer(folder / "before.duckdb", question) == _answer(folder / "after.duckdb", question)
        print(f"\nResearch answer after adding the bad rows: {'unchanged' if same else 'CHANGED'}")
        if can_change_answer:
            _append(broken / "observations.csv", {**HBA1C, "PATIENT": target, "VALUE": "9.9"})
            pipeline.run(broken, folder / "control.duckdb", key_file)
            added = len(_answer(folder / "control.duckdb", question) - _answer(folder / "after.duckdb", question))
            print(f"After also adding one valid HbA1c of 9.9 %: {added} more patient (1 expected)")
            ok &= added == 1
        with duckdb.connect(str(folder / "after.duckdb"), read_only=True) as con:
            return _print_query_results(con, question) and ok and same


def _answer(database: Path, question: Question) -> frozenset[str]:
    with duckdb.connect(str(database), read_only=True) as con:
        return matching_steps(con, question)[-1][1]


def _bad_rows(target: str, patient: dict, condition: dict) -> list[tuple[str, str, object, str]]:
    """(what is wrong, file, row, rule that must catch it)"""

    def lab(**changes) -> dict:
        return {**HBA1C, "PATIENT": target, "VALUE": "9.9", **changes}

    return [
        ("HbA1c of 650 %", "observations", lab(VALUE="650"), "impossible_value"),
        ("HbA1c in the wrong unit (g/dL)", "observations", lab(UNITS="g/dL"), "unconvertible_unit"),
        ("HbA1c with no unit", "observations", lab(UNITS=""), "missing_unit"),
        ("HbA1c of 'high'", "observations", lab(VALUE="high"), "not_a_number"),
        ("HbA1c of 'NaN', which sorts above 5.7", "observations", lab(VALUE="NaN"), "not_a_number"),
        ("HbA1c with a blank value", "observations", lab(VALUE=""), "blank_value"),
        ("Lab dated 30 February", "observations", lab(DATE="2021-02-30T09:00:00Z"), "bad_date"),
        ("Lab dated 1850, before birth", "observations", lab(DATE="1850-01-01T09:00:00Z"), "date_before_birth"),
        ("Lab dated 2999", "observations", lab(DATE="2999-01-01T09:00:00Z"), "date_in_future"),
        ("Lab for a patient who does not exist", "observations", lab(PATIENT="no-such-patient"), "unknown_patient"),
        ("Patient's name typed into a comment", "observations",
         lab(VALUE=f"Seen by {patient['FIRST']} {patient['LAST']}", TYPE="text", UNITS=""), "name_in_text_withheld"),
        ("Row with a column missing", "observations", "2021-06-01T09:00:00Z,x,4548-4,9.9", "malformed_row"),
        ("Diagnosis row exported twice", "conditions", condition, "repeated_row"),
        ("Second patient using an existing ID", "patients", {**patient, "FIRST": "Someone", "LAST": "Else"}, "conflicting_patient_id"),
    ]


def _print_row_results(cases, before: Counter, after: Counter) -> bool:
    expected = Counter((table, rule) for _, table, _, rule in cases)
    all_ok = True
    print(f"{'BAD INPUT':<42}{'WHAT THE PIPELINE DID':<38}RESULT")
    for name, table, _, rule in cases:
        caught = after[table, rule] - before[table, rule] == expected[table, rule]
        all_ok &= caught
        print(f"{name:<42}{('' if rule.endswith('withheld') else 'rejected: ') + rule:<38}{'as expected' if caught else 'NOT CAUGHT'}")
    return all_ok


def _print_query_results(con, question: Question) -> bool:
    """Two queries that try to learn about a very small group."""
    print("\nQueries that try to single people out:")
    rare = con.execute(
        "SELECT code, any_value(description) FROM conditions GROUP BY code ORDER BY count(DISTINCT patient_id), code LIMIT 1"
    ).fetchone()
    rare_result = ask(con, Question(diagnosis=rare[0]), Gate())
    print(f"  1. Count patients with the rarest diagnosis in the data\n     {rare_result['status']}: {rare_result.get('reason')}")

    # Someone asks a fair question, then nudges it so that the difference is only a few patients.
    gate = Gate()
    first = ask(con, question, gate)
    nudged = Question(**{**question.__dict__, "above": None, "at_least": question.above})
    second = ask(con, nudged, gate)
    print(f"  2. Ask for HbA1c above {question.above}, then at least {question.above}, and subtract")
    print(f"     first: {first['status']}, second: {second['status']}. {second.get('reason', 'The two groups are far enough apart or equal.')}")
    return rare_result["status"] == "refused"


def _patient_without_high_hba1c(data: Path) -> tuple[str, bool]:
    """A patient ID that misses the answer only because of HbA1c, and True. Any ID and False if there is none."""
    con = duckdb.connect()
    read = {t: f"read_csv('{str(data / t).replace(chr(39), chr(39) * 2)}.csv', header=true, all_varchar=true)" for t in LAYOUT}
    row = con.execute(f"""
        SELECT Id FROM {read['patients']} p JOIN (
                SELECT PATIENT, min(START) AS first_start FROM {read['medications']} WHERE DESCRIPTION ILIKE '%metformin%' GROUP BY 1
            ) m ON p.Id = m.PATIENT
        WHERE first_start < '2021' AND try_cast(left(first_start, 4) AS INT) - try_cast(left(BIRTHDATE, 4) AS INT) > 18
            AND Id IN (SELECT PATIENT FROM {read['conditions']} WHERE CODE = '44054006')
            AND Id NOT IN (SELECT PATIENT FROM {read['observations']} WHERE CODE = '4548-4' AND try_cast(VALUE AS DOUBLE) > 5.7)
        ORDER BY Id LIMIT 1""").fetchone()
    return (row[0], True) if row else (_first_row(data / "patients.csv")["Id"], False)


def _first_row(path: Path) -> dict:
    with open(path, newline="", encoding="utf-8-sig") as f:
        return next(csv.DictReader(f))


def _append(path: Path, row) -> None:
    with open(path, newline="", encoding="utf-8-sig") as f:
        header = next(csv.reader(f))
    with open(path, "rb+") as f:
        f.seek(-1, 2)
        if f.read(1) != b"\n":
            f.write(b"\n")
    with open(path, "a", newline="", encoding="utf-8") as f:
        if isinstance(row, str):
            f.write(row + "\n")
        else:
            csv.DictWriter(f, header, restval="", extrasaction="ignore", lineterminator="\n").writerow(row)


def _rule_counts(summary: dict) -> Counter:
    return Counter({(file, rule): rows for file, rule, _, rows, _ in summary["rules"]})
