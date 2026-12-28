"""Load the four CSV files, as text, into in-memory tables called raw_<file>."""

import csv
from pathlib import Path

import duckdb

from .database import Connection, single_value
from .errors import BadInputFolder
from .rules import LAYOUT


def load(con: Connection, folder: Path) -> dict[str, int]:
    """Fill raw_* tables and malformed_rows. Returns the number of data rows found per file.

    Everything is read as text on purpose: letting the reader guess types would hide bad values.
    """
    headers = {table: _read_header(folder / f"{table}.csv", expected) for table, expected in LAYOUT.items()}
    con.execute("CREATE TEMP TABLE malformed_rows (source_file VARCHAR, line_number BIGINT)")
    rows_in = {table: _load_file(con, folder / f"{table}.csv", table, header) for table, header in headers.items()}
    if not single_value(con, "SELECT count(*) FROM raw_patients"):
        raise BadInputFolder("patients.csv has no readable patients.")
    return rows_in


def _load_file(con: Connection, path: Path, table: str, header: list[str]) -> int:
    # Blank and whitespace-only fields become NULL.
    columns = ", ".join(f'nullif(trim("{c}"), \'\') AS "{c}"' for c in LAYOUT[table])
    con.execute("DROP TABLE IF EXISTS reject_errors; DROP TABLE IF EXISTS reject_scans")
    try:
        con.execute(
            f"CREATE TEMP TABLE raw_{table} AS SELECT {columns} FROM read_csv(?, header=true, auto_detect=false, "
            "delim=',', quote='\"', escape='\"', columns=?, store_rejects=true, rejects_limit=0)",
            [str(path), dict.fromkeys(header, "VARCHAR")],
        )
    except duckdb.OutOfMemoryException:
        raise
    except duckdb.Error:
        # DuckDB's own message quotes the broken line, which may hold patient data.
        raise BadInputFolder(
            f"{path.name} could not be read. It must be comma-separated UTF-8 with the same line ending on every line."
        ) from None
    # After a broken quotation mark the reader cannot tell where rows end, and may skip thousands of good ones
    # while reporting a single error. Stopping is the only way not to lose them silently.
    broken_quote = single_value(con, "SELECT min(line) FROM reject_errors WHERE error_type = 'UNQUOTED VALUE'")
    if broken_quote:
        raise BadInputFolder(f"{path.name} has a broken quotation mark at or near line {broken_quote}. Fix it first.")
    con.execute("INSERT INTO malformed_rows SELECT DISTINCT ?, line FROM reject_errors", [table])
    readable = single_value(con, f"SELECT count(*) FROM raw_{table}")
    malformed = single_value(con, "SELECT count(*) FROM malformed_rows WHERE source_file = ?", [table])
    return int(readable + malformed)


def _read_header(path: Path, expected: list[str]) -> list[str]:
    if not path.is_file():
        raise BadInputFolder(f"{path} not found. The data folder must hold {', '.join(f'{t}.csv' for t in LAYOUT)}.")
    try:
        # Python decodes in blocks, so a bad byte in a later row would fail here. That row is DuckDB's to reject.
        with open(path, newline="", encoding="utf-8-sig", errors="replace") as f:
            header = next(csv.reader(f), [])
    except csv.Error:
        raise BadInputFolder(f"{path.name} could not be read. It must be comma-separated UTF-8 text.") from None
    if not header:
        raise BadInputFolder(f"{path.name} is empty.")
    if missing := [c for c in expected if c not in header]:
        raise BadInputFolder(f"{path.name} is missing column(s): {', '.join(missing)}")
    # Only expected names are shown: in a file without a header, the first line would be patient data.
    if repeated := [c for c in expected if header.count(c) > 1]:
        raise BadInputFolder(f"{path.name} has the column {', '.join(repeated)} more than once.")
    if len(set(header)) < len(header):
        raise BadInputFolder(f"{path.name} has an extra column more than once.")
    return header
