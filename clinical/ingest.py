"""Load the four CSV files, as text, into in-memory tables called raw_<file>."""

import csv
from pathlib import Path

from .rules import LAYOUT


class BadInputFolder(Exception):
    pass


def load(con, folder: Path) -> dict[str, int]:
    """Fill raw_* tables and malformed_rows. Returns the number of data rows found per file.

    Everything is read as text on purpose: letting the reader guess types would hide bad values.
    """
    con.execute("CREATE TEMP TABLE malformed_rows (source_file VARCHAR, line_number BIGINT)")
    rows_in = {}
    for table, expected in LAYOUT.items():
        path = folder / f"{table}.csv"
        header = _read_header(path, expected)
        con.execute("DROP TABLE IF EXISTS reject_errors; DROP TABLE IF EXISTS reject_scans")
        # Blank and whitespace-only fields become NULL.
        cleaned = ", ".join(f'nullif(trim("{c}"), \'\') AS "{c}"' for c in expected)
        con.execute(
            f"CREATE TEMP TABLE raw_{table} AS SELECT {cleaned} FROM read_csv(?, header=true, auto_detect=false, "
            "delim=',', quote='\"', escape='\"', columns=?, store_rejects=true, rejects_limit=0)",
            [str(path), {c: "VARCHAR" for c in header}],
        )
        con.execute(f"INSERT INTO malformed_rows SELECT DISTINCT '{table}', line FROM reject_errors")
        rows_in[table] = con.execute(
            f"SELECT (SELECT count(*) FROM raw_{table}) + (SELECT count(*) FROM malformed_rows WHERE source_file = '{table}')"
        ).fetchone()[0]
    return rows_in


def _read_header(path: Path, expected: list[str]) -> list[str]:
    if not path.is_file():
        raise BadInputFolder(f"{path} not found. The data folder must hold {', '.join(f'{t}.csv' for t in LAYOUT)}.")
    with open(path, newline="", encoding="utf-8-sig") as f:
        header = next(csv.reader(f), [])
    missing = [c for c in expected if c not in header]
    if missing:
        raise BadInputFolder(f"{path.name} is missing column(s): {', '.join(missing)}")
    return header
