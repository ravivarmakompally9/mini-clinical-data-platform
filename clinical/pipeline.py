"""Run every step in order. The output file only appears if all checks pass."""

import os
from pathlib import Path

import duckdb

from . import ingest
from .clean import clean
from .privacy import Pseudonymizer, check_no_identifiers
from .rules import LAYOUT


def run(data_folder: Path, database: Path, key_file: Path) -> dict:
    """Build `database` from the CSVs in `data_folder`. Returns a summary of what happened."""
    database.parent.mkdir(parents=True, exist_ok=True)
    unfinished = database.with_suffix(".unfinished")
    unfinished.unlink(missing_ok=True)

    # Raw data stays in this in-memory database, so no trace of it can be left in the output file.
    con = duckdb.connect(":memory:")
    try:
        con.execute(f"ATTACH '{str(unfinished).replace(chr(39), chr(39) * 2)}' AS clean")
        rows_in = ingest.load(con, Path(data_folder))
        clean(con, Pseudonymizer.from_file(key_file))
        summary = {
            "files": _check_every_row_is_accounted_for(con, rows_in),
            "rules": con.execute("SELECT * FROM clean.rule_report ORDER BY source_file, action, rule").fetchall(),
            "text_values_checked": check_no_identifiers(con, "clean"),
        }
        con.execute("DETACH clean")
        os.replace(unfinished, database)
        return summary
    finally:
        con.close()
        unfinished.unlink(missing_ok=True)


def _check_every_row_is_accounted_for(con, rows_in: dict[str, int]) -> dict:
    """Rows in = rows kept + rows rejected, for each file. Anything else means a silent loss."""
    result = {}
    for table in LAYOUT:
        kept = con.execute(f"SELECT count(*) FROM clean.{table}").fetchone()[0]
        rejected = con.execute("SELECT count(*) FROM clean.rejected_rows WHERE source_file = ?", [table]).fetchone()[0]
        if rows_in[table] != kept + rejected:
            raise RuntimeError(f"{table}: {rows_in[table]} rows in, but {kept} kept + {rejected} rejected")
        result[table] = {"in": rows_in[table], "kept": kept, "rejected": rejected}
    return result
