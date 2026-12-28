"""The query API. It only ever returns counts, and every count goes through one shared gate."""

from pathlib import Path
from threading import Lock
from typing import Literal

import duckdb
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse

from .query import Gate, Question, ask, catalog

PAGE = Path(__file__).with_name("page.html")


def create_app(database: Path) -> FastAPI:
    con = duckdb.connect(str(database), read_only=True)
    gate, one_at_a_time = Gate(), Lock()  # shared by all users, so two people cannot split an attack
    app = FastAPI(title="Mini Clinical Data Platform")

    @app.get("/", include_in_schema=False)
    def page():
        return FileResponse(PAGE)

    @app.get("/count")
    def count(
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
    ) -> dict:
        """How many patients pass every filter that is set."""
        try:
            question = Question(
                diagnosis=diagnosis, drug=drug, gender=gender, min_age_at_first_drug=min_age_at_first_drug,
                max_age_at_first_drug=max_age_at_first_drug, lab=lab, above=above, at_least=at_least,
                below=below, at_most=at_most, lab_timing=lab_timing,
            )
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        with one_at_a_time:
            return ask(con, question, gate)

    @app.get("/catalog")
    def available() -> dict:
        """Diagnoses, drugs and labs that can be asked about."""
        with one_at_a_time:
            return catalog(con)

    @app.get("/quality")
    def quality() -> list[dict]:
        """What each cleaning rule did, in rows."""
        with one_at_a_time:
            rows = con.execute("SELECT * FROM rule_report ORDER BY source_file, action, rule").fetchall()
        return [dict(zip(("file", "rule", "action", "rows", "why"), row)) for row in rows]

    return app
