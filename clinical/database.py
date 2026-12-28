"""Small DuckDB helpers shared by the pipeline, the command line and the API."""

from pathlib import Path
from typing import Any

import duckdb

from .errors import NoDataset

Connection = duckdb.DuckDBPyConnection

DATASET_TABLES = {"patients", "conditions", "medications", "observations", "rejected_rows", "rule_report"}


def open_dataset(database: Path) -> Connection:
    """Open a finished dataset for reading only, or explain what is wrong with it."""
    if not database.is_file():
        raise NoDataset(f"No dataset at {database}. Build it first: python -m clinical run --data FOLDER")
    try:
        con = duckdb.connect(str(database), read_only=True)
    except duckdb.Error:
        raise NoDataset(f"{database} is not a dataset made by this program, or it cannot be opened.") from None
    tables = {name for (name,) in con.execute("SELECT table_name FROM duckdb_tables()").fetchall()}
    if DATASET_TABLES - tables:
        con.close()
        raise NoDataset(f"{database} is not a dataset made by this program.")
    return con


def single_value(con: Connection, sql: str, params: list[Any] | None = None) -> Any:
    """The one value returned by a query such as SELECT count(*)."""
    row = con.execute(sql, params or []).fetchone()
    return row[0] if row else None


def quoted(value: object) -> str:
    """A SQL string literal, for the few places where DuckDB does not accept a ? parameter."""
    return "'" + str(value).replace("'", "''") + "'"
