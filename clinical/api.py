"""The query API. It only ever returns counts, and every count goes through one shared gate."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from threading import Lock
from typing import Any, Literal

import duckdb
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse

from .database import open_dataset, single_value
from .errors import InvalidQuestion
from .query import Gate, Question, ask, catalog, check_filter_names
from .rules import LAYOUT, MIN_COUNT

log = logging.getLogger(__name__)
PAGE = Path(__file__).with_name("page.html")


def create_app(database: Path) -> FastAPI:
    con = open_dataset(database)
    gate, one_at_a_time = Gate(), Lock()  # shared by all users, so two people cannot split an attack

    @asynccontextmanager
    async def close_when_done(_: FastAPI) -> AsyncIterator[None]:
        yield
        con.close()

    app = FastAPI(title="Mini Clinical Data Platform", lifespan=close_when_done)

    # Error replies name the filter that is wrong, and never repeat what was typed or what the database said.
    @app.exception_handler(InvalidQuestion)
    def invalid_question(_: Request, error: InvalidQuestion) -> JSONResponse:
        return JSONResponse({"detail": str(error)}, 422)

    @app.exception_handler(RequestValidationError)
    def wrong_type(_: Request, error: RequestValidationError) -> JSONResponse:
        return JSONResponse({"detail": "; ".join(f"{e['loc'][-1]}: {e['msg']}" for e in error.errors())}, 422)

    @app.exception_handler(duckdb.Error)
    def database_problem(_: Request, error: duckdb.Error) -> JSONResponse:
        log.error("query failed=%s", type(error).__name__)
        return JSONResponse({"detail": "The dataset could not be read."}, 500)

    @app.get("/", include_in_schema=False)
    def page() -> FileResponse:
        return FileResponse(PAGE)

    @app.get("/count")
    def count(
        request: Request,
        diagnosis: str | None = None,
        drug: str | None = None,
        gender: Literal["M", "F"] | None = None,
        min_age_at_first_drug: int | None = None,
        max_age_at_first_drug: int | None = None,
        lab: str | None = None,
        above: float | None = None,
        at_least: float | None = None,
        below: float | None = None,
        at_most: float | None = None,
        lab_timing: Literal["any", "after_first_drug", "before_first_drug"] = "any",
    ) -> dict[str, Any]:
        """How many patients pass every filter that is set."""
        check_filter_names([name for name, _ in request.query_params.multi_items()])
        question = Question(
            diagnosis=diagnosis,
            drug=drug,
            gender=gender,
            min_age_at_first_drug=min_age_at_first_drug,
            max_age_at_first_drug=max_age_at_first_drug,
            lab=lab,
            above=above,
            at_least=at_least,
            below=below,
            at_most=at_most,
            lab_timing=lab_timing,
        )
        with one_at_a_time:
            return ask(con, question, gate)

    @app.get("/catalog")
    def available() -> dict[str, list[dict[str, str]]]:
        """Diagnoses, drugs and labs that can be asked about."""
        with one_at_a_time:
            return catalog(con)

    @app.get("/quality")
    def quality() -> list[dict[str, Any]]:
        """What each cleaning rule did, in rows. Small numbers are hidden: a few rows may belong to one patient."""
        with one_at_a_time:
            rows = con.execute("SELECT * FROM rule_report ORDER BY source_file, action, rule").fetchall()
        return [
            {"file": file, "rule": rule, "action": action, "rows": _shown(n), "hidden": _shown(n) is None, "why": why}
            for file, rule, action, n, why in rows
        ]

    @app.get("/summary")
    def summary() -> list[dict[str, Any]]:
        """Rows kept and rejected in each file. Small numbers are hidden here too."""
        with one_at_a_time:
            return [
                {
                    "file": table,
                    "kept": _shown(single_value(con, f"SELECT count(*) FROM {table}")),
                    "rejected": _shown(
                        single_value(con, "SELECT count(*) FROM rejected_rows WHERE source_file = ?", [table])
                    ),
                }
                for table in LAYOUT
            ]

    return app


def _shown(rows: int) -> int | None:
    """A row count that may be shown, or None if it is small enough to describe one patient."""
    return None if 0 < rows < MIN_COUNT else rows
