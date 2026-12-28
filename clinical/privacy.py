"""Made-up IDs, date shifting, and the final check that nothing identifying got out."""

import hashlib
import hmac
import logging
import os
import re
import secrets
import tempfile
from pathlib import Path

from .database import Connection, single_value
from .errors import BadKeyFile, PrivacyLeak
from .rules import MAX_TEXT_LENGTH

log = logging.getLogger(__name__)
KEY_BYTES = 32

# Identifier shapes that must never appear anywhere inside a text value of the output.
ID_PATTERNS = {
    "UUID": r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}",
    "SSN": r"\b\d{3}-\d{2}-\d{4}\b",
}
# A full calendar date written inside text: 1960-05-20, 20/05/1960, 19600520, 20 May 1960 or May 20, 1960.
_MONTH = "(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*[.]?"
DATE_IN_TEXT = "(?i)" + "|".join(
    [
        r"\b\d{4}[-/.]\d{1,2}[-/.]\d{1,2}",
        r"\b\d{1,2}[-/.]\d{1,2}[-/.](\d{4}|\d{2})\b",
        r"\b(18|19|20)\d{2}(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])\b",
        rf"\b\d{{1,2}}(st|nd|rd|th)?[ -]+{_MONTH},?[ -]+\d{{2,4}}\b",
        rf"\b{_MONTH} *\d{{1,2}}(st|nd|rd|th)?,? +\d{{2,4}}\b",
    ]
)

# Columns that hold SNOMED, RxNorm or LOINC codes. A folder may number its patients or visits 1, 2, 3..., and
# such a number can equal a genuine code. Only that case is excused, only in these columns: every other
# identifier (SSN, licence, passport, name, address, or a record ID that is not a plain number) still counts.
CODE_COLUMNS = {"code", "reason_code"}

# ZIP is left out: a five-digit ZIP can equal a genuine drug code and would raise a false alarm.
IDENTIFYING_COLUMNS = ["Id", "SSN", "DRIVERS", "PASSPORT", "FIRST", "LAST", "MAIDEN", "BIRTHPLACE", "ADDRESS"]

# Lower case, punctuation as spaces, padded: searching this for ' ann ' finds the name but not "annual".
WORDS_MACRO = """CREATE OR REPLACE TEMP MACRO words(s) AS
    ' ' || trim(regexp_replace(lower(s), '[^a-z0-9-]+', ' ', 'g')) || ' '"""


class Pseudonymizer:
    """The same key always gives the same made-up IDs; without the key they cannot be recomputed."""

    def __init__(self, key: bytes):
        if len(key) != KEY_BYTES:
            raise BadKeyFile(f"The key must be exactly {KEY_BYTES} bytes.")
        self._key = key

    @classmethod
    def from_file(cls, path: Path) -> "Pseudonymizer":
        """Read the secret key, creating it (readable only by this user) on the first run.

        A damaged key is never replaced: a new one would silently change every made-up ID.
        """
        if not path.exists():
            _create_key(path)
        text = path.read_bytes().decode("ascii", errors="replace").strip()
        if not re.fullmatch(rf"[0-9a-fA-F]{{{KEY_BYTES * 2}}}", text):
            raise BadKeyFile(
                f"The key file {path} is damaged: it must hold exactly {KEY_BYTES * 2} hex digits. Restore it from a "
                "backup. Only delete it if you accept that every made-up ID will change."
            )
        if os.name == "posix" and path.stat().st_mode & 0o077:
            log.warning("The key file can be read by other users of this computer. Fix it with chmod 600.")
        return cls(bytes.fromhex(text))

    def _digest(self, kind: str, value: str) -> str:
        return hmac.new(self._key, f"{kind}|{value}".encode(), hashlib.sha256).hexdigest()

    def token(self, kind: str, value: str) -> str:
        """A stable made-up ID such as PAT-3f9a... The kind keeps equal values in different fields apart."""
        return f"{kind}-{self._digest(kind, value)[:16]}"

    def shift_days(self, patient_id: str) -> int:
        """One offset per patient, from -365 to 365 and never 0."""
        number = int(self._digest("shift", patient_id)[:12], 16) % 730
        return number - 365 if number < 365 else number - 364


def _create_key(path: Path) -> None:
    """Write a complete key under another name, then link it into place.

    The link fails if the file exists, so when two first runs race, both end up reading the same whole key.
    """
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    handle, temporary = tempfile.mkstemp(dir=path.parent)  # mkstemp makes it readable by this user only
    try:
        with os.fdopen(handle, "w") as f:
            f.write(secrets.token_hex(KEY_BYTES))
        os.link(temporary, path)
    except FileExistsError:
        pass
    finally:
        os.unlink(temporary)


def find_text_naming_a_patient(con: Connection) -> None:
    """Fill naming_text with every short text result that mentions a patient's name, address or ID number."""
    con.execute(WORDS_MACRO)
    con.execute("CREATE OR REPLACE TEMP TABLE personal_words (word VARCHAR)")
    for column in ["FIRST", "LAST", "MAIDEN", "ADDRESS", "SSN", "DRIVERS", "PASSPORT", "Id"]:
        con.execute(
            f'INSERT INTO personal_words SELECT DISTINCT words("{column}") FROM raw_patients WHERE length("{column}") >= 3'
        )
    con.execute(f"""
        CREATE TEMP TABLE naming_text AS
        SELECT DISTINCT value FROM (
            SELECT DISTINCT VALUE AS value FROM raw_observations WHERE TYPE = 'text' AND length(VALUE) <= {MAX_TEXT_LENGTH}
        ) JOIN personal_words ON contains(words(value), word)
    """)


def check_no_identifiers(con: Connection, schema: str) -> int:
    """Look for raw identifiers in every text value of the output. Raises PrivacyLeak on a match.

    Whole values are compared with every identifier. Longer text is also searched for full names,
    addresses, birth dates and ID numbers. Single names are not searched for there, since "Long" or "Stage"
    can be both a surname and part of a diagnosis.
    """
    con.execute("CREATE OR REPLACE TEMP TABLE secret_values (value VARCHAR, is_record_number BOOLEAN)")
    for column in IDENTIFYING_COLUMNS:
        _add_secrets(con, "patients", column)
    for table in ("conditions", "medications", "observations"):
        _add_secrets(con, table, "PATIENT")  # also holds IDs that are not in patients.csv
        _add_secrets(con, table, "ENCOUNTER")
    _add_secrets(con, "medications", "PAYER")

    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE secret_phrases AS
        SELECT DISTINCT words(phrase) AS phrase, is_record_number FROM (
            SELECT unnest([FIRST || ' ' || LAST, ADDRESS, BIRTHDATE, SSN, DRIVERS, PASSPORT]) AS phrase,
                false AS is_record_number
            FROM raw_patients
            UNION ALL SELECT Id, {_is_record_number("Id")} FROM raw_patients
        ) WHERE length(phrase) >= 5  -- anything shorter turns up in ordinary text
    """)

    checked = 0
    text_columns = con.execute(
        "SELECT table_name, column_name FROM duckdb_columns() WHERE database_name = ? AND data_type = 'VARCHAR'", [schema]
    ).fetchall()
    for table, column in text_columns:
        con.execute(
            f'CREATE OR REPLACE TEMP TABLE shown AS SELECT DISTINCT "{column}" AS value FROM {schema}.{table} '
            f'WHERE "{column}" IS NOT NULL'
        )
        checked += single_value(con, "SELECT count(*) FROM shown")
        compare = "NOT is_record_number" if column in CODE_COLUMNS else "true"
        if single_value(con, f"SELECT count(*) FROM shown JOIN secret_values USING (value) WHERE {compare}"):
            raise PrivacyLeak(f"{table}.{column} contains a raw identifier")
        # Columns of made-up IDs are skipped here: they hold no phrases, and there are too many to search.
        if not column.endswith("_id") and single_value(
            con, f"SELECT count(*) FROM shown JOIN secret_phrases ON contains(words(value), phrase) WHERE {compare}"
        ):
            raise PrivacyLeak(f"{table}.{column} mentions a patient")
        for name, pattern in ID_PATTERNS.items():
            if single_value(con, "SELECT count(*) FROM shown WHERE regexp_matches(value, ?)", [pattern]):
                raise PrivacyLeak(f"{table}.{column} contains something shaped like a {name}")
    return checked


def _add_secrets(con: Connection, table: str, column: str) -> None:
    con.execute(
        f'INSERT INTO secret_values SELECT DISTINCT "{column}", {_is_record_number(column)} FROM raw_{table} '
        f'WHERE "{column}" IS NOT NULL'
    )


def _is_record_number(column: str) -> str:
    """SQL that is true when an identifier is a patient, visit or payer ID written as a plain number."""
    return f"regexp_full_match({column}, '[0-9]+')" if column in ("Id", "PATIENT", "ENCOUNTER", "PAYER") else "false"
