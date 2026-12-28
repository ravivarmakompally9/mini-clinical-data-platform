"""Made-up IDs, date shifting, and the final check that nothing identifying got out."""

import hashlib
import hmac
import os
import secrets
from pathlib import Path

from .rules import MAX_TEXT_LENGTH

# Identifier shapes that must never appear anywhere inside a text value of the output.
ID_PATTERNS = {
    "UUID": r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}",
    "SSN": r"\b\d{3}-\d{2}-\d{4}\b",
}
# ZIP is left out: a five-digit ZIP can equal a genuine drug code and would raise a false alarm.
IDENTIFYING_COLUMNS = ["Id", "SSN", "DRIVERS", "PASSPORT", "FIRST", "LAST", "MAIDEN", "BIRTHPLACE", "ADDRESS"]


# Lower case, punctuation as spaces, padded: searching this for ' ann ' finds the name but not "annual".
WORDS_MACRO = "CREATE OR REPLACE TEMP MACRO words(s) AS ' ' || trim(regexp_replace(lower(s), '[^a-z0-9-]+', ' ', 'g')) || ' '"


class PrivacyLeak(Exception):
    pass


class Pseudonymizer:
    """The same key always gives the same made-up IDs; without the key they cannot be recomputed."""

    def __init__(self, key: bytes):
        self._key = key

    @classmethod
    def from_file(cls, path: Path) -> "Pseudonymizer":
        """Read the secret key, creating it (readable only by this user) on the first run."""
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            handle = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(handle, "w") as f:
                f.write(secrets.token_hex(32))
        return cls(bytes.fromhex(path.read_text().strip()))

    def _digest(self, kind: str, value: str) -> str:
        return hmac.new(self._key, f"{kind}|{value}".encode(), hashlib.sha256).hexdigest()

    def token(self, kind: str, value: str) -> str:
        """A stable made-up ID such as PAT-3f9a... The kind keeps equal values in different fields apart."""
        return f"{kind}-{self._digest(kind, value)[:16]}"

    def shift_days(self, patient_id: str) -> int:
        """One offset per patient, from -365 to 365 and never 0."""
        number = int(self._digest("shift", patient_id)[:12], 16) % 730
        return number - 365 if number < 365 else number - 364


def find_text_naming_a_patient(con) -> None:
    """Fill naming_text with every short text result that mentions a patient's name, address or ID number."""
    con.execute(WORDS_MACRO)
    con.execute("CREATE OR REPLACE TEMP TABLE personal_words (word VARCHAR)")
    for column in ["FIRST", "LAST", "MAIDEN", "ADDRESS", "SSN", "DRIVERS", "PASSPORT", "Id"]:
        con.execute(f'INSERT INTO personal_words SELECT DISTINCT words("{column}") FROM raw_patients WHERE length("{column}") >= 3')
    con.execute(f"""
        CREATE TEMP TABLE naming_text AS
        SELECT DISTINCT value FROM (
            SELECT DISTINCT VALUE AS value FROM raw_observations WHERE TYPE = 'text' AND length(VALUE) <= {MAX_TEXT_LENGTH}
        ) JOIN personal_words ON contains(words(value), word)
    """)


def check_no_identifiers(con, schema: str) -> int:
    """Look for raw identifiers in every text value of the output. Raises PrivacyLeak on a match.

    Whole values are compared with every identifier. Longer text is also searched for full names,
    addresses and ID numbers. Single names are not searched for there, since "Long" or "Stage" can be both
    a surname and part of a diagnosis.
    """
    con.execute("CREATE OR REPLACE TEMP TABLE secret_values (value VARCHAR)")
    for column in IDENTIFYING_COLUMNS:
        con.execute(f'INSERT INTO secret_values SELECT DISTINCT "{column}" FROM raw_patients WHERE "{column}" IS NOT NULL')
    for table, column in [("conditions", "ENCOUNTER"), ("medications", "ENCOUNTER"), ("medications", "PAYER"), ("observations", "ENCOUNTER")]:
        con.execute(f"INSERT INTO secret_values SELECT DISTINCT {column} FROM raw_{table} WHERE {column} IS NOT NULL")

    con.execute("""
        CREATE OR REPLACE TEMP TABLE secret_phrases AS
        SELECT DISTINCT words(phrase) AS phrase FROM (
            SELECT unnest([FIRST || ' ' || LAST, ADDRESS, SSN, DRIVERS, PASSPORT, Id]) AS phrase FROM raw_patients
        ) WHERE length(phrase) >= 5  -- anything shorter turns up in ordinary text
    """)

    checked = 0
    text_columns = con.execute(
        "SELECT table_name, column_name FROM duckdb_columns() WHERE database_name = ? AND data_type = 'VARCHAR'", [schema]
    ).fetchall()
    for table, column in text_columns:
        con.execute(f'CREATE OR REPLACE TEMP TABLE shown AS SELECT DISTINCT "{column}" AS value FROM {schema}.{table} WHERE "{column}" IS NOT NULL')
        checked += con.execute("SELECT count(*) FROM shown").fetchone()[0]
        if con.execute("SELECT count(*) FROM shown JOIN secret_values USING (value)").fetchone()[0]:
            raise PrivacyLeak(f"{table}.{column} contains a raw identifier")
        # Columns of made-up IDs are skipped here: they hold no phrases, and there are too many to search.
        if not column.endswith("_id") and con.execute(
            "SELECT count(*) FROM shown JOIN secret_phrases ON contains(words(value), phrase)"
        ).fetchone()[0]:
            raise PrivacyLeak(f"{table}.{column} mentions a patient")
        for name, pattern in ID_PATTERNS.items():
            if con.execute("SELECT count(*) FROM shown WHERE regexp_matches(value, ?)", [pattern]).fetchone()[0]:
                raise PrivacyLeak(f"{table}.{column} contains something shaped like a {name}")
    return checked
