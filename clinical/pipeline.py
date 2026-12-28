"""Run every step in order. The dataset is only replaced if all checks pass."""

import logging
import os
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import duckdb

from . import ingest
from .clean import clean
from .database import Connection, quoted, single_value
from .errors import ClinicalError
from .privacy import Pseudonymizer, check_no_identifiers
from .rules import LAYOUT

log = logging.getLogger(__name__)


def run(data_folder: Path, database: Path, key_file: Path) -> dict[str, Any]:
    """Build `database` from the CSVs in `data_folder`. Returns a summary of what happened.

    The new dataset is built in a private folder of its own and then swapped in with one atomic rename.
    So a failed run changes nothing, simultaneous runs cannot mix, and readers see the old or the new file.
    """
    database.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".unfinished-", dir=database.parent) as workspace:
        unfinished = Path(workspace) / "clean.duckdb"
        # Raw data stays in this in-memory database, so no trace of it can be left in the output file.
        with duckdb.connect(":memory:") as con:
            con.execute("SET temp_directory = ''")  # never spill raw rows to disk; running out of memory is an error
            con.execute(f"ATTACH {quoted(unfinished)} AS clean")
            try:
                summary = _build(con, Path(data_folder), key_file)
            except duckdb.OutOfMemoryException:
                raise ClinicalError("Not enough memory for this data folder. The previous dataset is unchanged.") from None
            con.execute("DETACH clean")
        unfinished.chmod(0o600)  # one row per event, so for the data owner only
        with _stage("replace"):
            os.replace(unfinished, database)
    return summary


def _build(con: Connection, data_folder: Path, key_file: Path) -> dict[str, Any]:
    ids = Pseudonymizer.from_file(key_file)
    with _stage("load"):
        rows_in = ingest.load(con, data_folder)
    with _stage("clean"):
        clean(con, ids)
    files = _check_every_row_is_accounted_for(con, rows_in)
    with _stage("privacy_check"):
        checked = check_no_identifiers(con, "clean")
    rules = con.execute("SELECT * FROM clean.rule_report ORDER BY source_file, action, rule").fetchall()
    return {"files": files, "rules": rules, "text_values_checked": checked}


def _check_every_row_is_accounted_for(con: Connection, rows_in: dict[str, int]) -> dict[str, dict[str, int]]:
    """Rows in = rows kept + rows rejected, for each file. Anything else means a silent loss."""
    result = {}
    for table in LAYOUT:
        kept = single_value(con, f"SELECT count(*) FROM clean.{table}")
        rejected = single_value(con, "SELECT count(*) FROM clean.rejected_rows WHERE source_file = ?", [table])
        if rows_in[table] != kept + rejected:
            raise ClinicalError(f"{table}: {rows_in[table]} rows in, but {kept} kept + {rejected} rejected")
        log.info("file=%s rows=%d kept=%d rejected=%d", table, rows_in[table], kept, rejected)
        result[table] = {"in": rows_in[table], "kept": kept, "rejected": rejected}
    return result


@contextmanager
def _stage(name: str) -> Iterator[None]:
    """Log how long a step took, or the kind of error that ended it. Never the error text: it may quote data.

    Failures are not a higher level here, because the command line already reports them once.
    """
    start = time.perf_counter()
    try:
        yield
    except BaseException as error:
        log.info("stage=%s failed=%s seconds=%.2f", name, type(error).__name__, time.perf_counter() - start)
        raise
    log.info("stage=%s seconds=%.2f", name, time.perf_counter() - start)
