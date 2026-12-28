"""Count patients. Nothing in this file can return an individual record."""

import json
import math
from collections.abc import Collection
from dataclasses import dataclass, fields
from datetime import date
from pathlib import Path
from typing import Any

from .database import Connection
from .errors import InvalidQuestion
from .rules import MAX_AGE, MAX_REMEMBERED, MIN_COUNT

TIMINGS = ("any", "after_first_drug", "before_first_drug")
GENDERS = ("M", "F")

# For each patient, the first day of the drug and their age on that day (None if the birth date is unknown).
FirstDrug = dict[str, tuple[date, int | None]]


@dataclass(frozen=True)
class Question:
    """Every filter is optional. A patient must pass all the filters that are set.

    The checks below run for JSON files and for the API alike, so both refuse the same questions.
    Their messages name the filter but never repeat the value that was typed.
    """

    diagnosis: str | None = None  # SNOMED code, from any date
    drug: str | None = None  # generic ingredient; combination products count too
    gender: str | None = None  # M or F
    min_age_at_first_drug: int | None = None
    max_age_at_first_drug: int | None = None
    lab: str | None = None  # LOINC code
    above: float | None = None  # strictly more than
    at_least: float | None = None
    below: float | None = None  # strictly less than
    at_most: float | None = None
    lab_timing: str = "any"  # "after" and "before" mean on a different calendar day

    def __post_init__(self) -> None:
        self._check_values()
        self._check_ranges()
        self._check_dependencies()

    def _check_values(self) -> None:
        for name in ("diagnosis", "drug", "lab"):
            value = getattr(self, name)
            # A blank would otherwise mean "no filter" and silently count everyone.
            if value is not None and (not isinstance(value, str) or not value.strip()):
                raise InvalidQuestion(f"{name} must be text and cannot be blank; leave it out to skip this filter")
        if self.gender is not None and self.gender not in GENDERS:
            raise InvalidQuestion(f"gender must be one of: {', '.join(GENDERS)}")
        if self.lab_timing not in TIMINGS:
            raise InvalidQuestion(f"lab_timing must be one of: {', '.join(TIMINGS)}")
        for name in ("min_age_at_first_drug", "max_age_at_first_drug"):
            value = getattr(self, name)
            # In Python True is also the number 1, so it has to be excluded by name.
            if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value < 0):
                raise InvalidQuestion(f"{name} must be a whole number, 0 or more")
        for name in ("above", "at_least", "below", "at_most"):
            value = getattr(self, name)
            if value is not None and not _is_finite_number(value):
                raise InvalidQuestion(f"{name} must be a finite number")

    def _check_ranges(self) -> None:
        youngest, oldest = self.min_age_at_first_drug, self.max_age_at_first_drug
        if (youngest or 0) > MAX_AGE or (oldest or 0) >= MAX_AGE:
            raise InvalidQuestion(f"ages from {MAX_AGE} up are stored as {MAX_AGE}, so older limits cannot be used")
        if youngest is not None and oldest is not None and youngest > oldest:
            raise InvalidQuestion("min_age_at_first_drug is higher than max_age_at_first_drug, so nobody could match")
        # "at least 5 and at most 5" is a valid way to ask for exactly 5; with "above" or "below" it is empty.
        for low, excludes_low in ((self.above, True), (self.at_least, False)):
            for high, excludes_high in ((self.below, True), (self.at_most, False)):
                if low is None or high is None:
                    continue
                if low > high or (low == high and (excludes_low or excludes_high)):
                    raise InvalidQuestion("the lab limits contradict each other, so no value could match")

    def _check_dependencies(self) -> None:
        uses_age = self.min_age_at_first_drug is not None or self.max_age_at_first_drug is not None
        if (uses_age or self.lab_timing != "any") and not self.drug:
            raise InvalidQuestion("age and lab timing are measured from the first drug date, so a drug is needed")
        has_limit = any(v is not None for v in (self.above, self.at_least, self.below, self.at_most))
        if (has_limit or self.lab_timing != "any") and not self.lab:
            raise InvalidQuestion("a value limit or lab timing needs a lab code")

    @classmethod
    def from_file(cls, path: Path) -> "Question":
        return read_question(path)[1]


FILTERS = tuple(f.name for f in fields(Question))


def check_filter_names(names: Collection[str]) -> None:
    """Refuse misspelled and repeated filters. Ignoring them would answer a different question."""
    if set(names) - set(FILTERS):
        raise InvalidQuestion(f"unknown filter; the filters are: {', '.join(FILTERS)}")
    if len(set(names)) < len(names):
        raise InvalidQuestion("each filter can be given only once")


def read_question(path: Path) -> tuple[str, Question]:
    """Read a JSON question file. Returns the wording, for people, and the filters."""
    path = Path(path)
    if not path.is_file():
        raise InvalidQuestion(f"question file {path} not found")
    try:
        # An object becomes a tuple of pairs: a dict would silently keep only the last of two equal names.
        pairs = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=tuple)
    except (ValueError, RecursionError):
        raise InvalidQuestion(f"{path.name} is not valid JSON") from None
    if not isinstance(pairs, tuple):
        raise InvalidQuestion(f"{path.name} must hold one JSON object with filters")
    check_filter_names([name for name, _ in pairs if name != "question"])
    values: dict[str, Any] = dict(pairs)
    wording = values.pop("question", path.name)
    return str(wording), Question(**values)


def matching_steps(con: Connection, q: Question) -> list[tuple[str, frozenset[str]]]:
    """Apply the filters one by one. Returns (description, patients still in) after each step.

    Internal: these are sets of made-up IDs. Only `Gate` may turn them into numbers for a user.
    """
    steps = [("All patients", _patients(con, "SELECT patient_id FROM patients"))]

    def keep(label: str, patients: Collection[str]) -> None:
        steps.append((label, steps[-1][1].intersection(patients)))

    if q.gender:
        keep(f"Gender {q.gender}", _patients(con, "SELECT patient_id FROM patients WHERE gender = ?", q.gender))
    if q.diagnosis:
        keep(f"Diagnosis {q.diagnosis}", _patients(con, "SELECT patient_id FROM conditions WHERE code = ?", q.diagnosis))
    first_drug: FirstDrug = {}
    if q.drug:
        drug = q.drug.lower()
        first_drug = _first_drug_dates(con, drug)
        ages = {patient: age for patient, (_, age) in first_drug.items() if age is not None}
        keep(f"Ever started {drug}", first_drug)
        if (youngest := q.min_age_at_first_drug) is not None:
            keep(f"Aged {youngest} or over at first {drug}", {p for p, age in ages.items() if age >= youngest})
        if (oldest := q.max_age_at_first_drug) is not None:
            keep(f"Aged {oldest} or under at first {drug}", {p for p, age in ages.items() if age <= oldest})
    if q.lab:
        keep(_lab_label(q), _lab_patients(con, q, first_drug))
    return steps


class Gate:
    """Decides whether a count may be shown.

    Rule 1: refuse any count below MIN_COUNT, without saying what it was (zero included).
    Rule 2: refuse a count that differs from an earlier answer by fewer than MIN_COUNT patients, because
    subtracting the two would describe that small group. See ONE_PAGER.md for what this does not catch.
    Rule 3: after MAX_REMEMBERED different groups, refuse new ones. Forgetting old answers would break rule 2.
    """

    def __init__(self) -> None:
        self._answered: set[frozenset[str]] = set()

    def release(self, patients: frozenset[str]) -> dict[str, Any]:
        if len(patients) < MIN_COUNT:
            return {"status": "refused", "reason": f"Fewer than {MIN_COUNT} patients match."}
        for earlier in self._answered:
            small_gap = 0 < abs(len(earlier) - len(patients)) < MIN_COUNT
            if small_gap and (earlier < patients or patients < earlier):
                return {
                    "status": "refused",
                    "reason": "Too close to an earlier answer: comparing the two would "
                    f"describe a group of fewer than {MIN_COUNT} patients.",
                }
        if patients not in self._answered and len(self._answered) >= MAX_REMEMBERED:
            return {"status": "refused", "reason": "Too many different questions since the server started."}
        self._answered.add(patients)
        return {"status": "answered", "count": len(patients)}


def ask(con: Connection, q: Question, gate: Gate) -> dict[str, Any]:
    """The final count, plus how each filter narrowed the group. Every number passes through the gate."""
    steps = matching_steps(con, q)
    gate.release(steps[0][1])  # the total is public, so it counts as already answered
    result = gate.release(steps[-1][1])
    if result["status"] == "answered":
        # Steps come second, so a hidden step can never cost the user the actual answer.
        result["steps"] = [{"filter": label, **gate.release(patients)} for label, patients in steps]
    return result


def catalog(con: Connection) -> dict[str, list[dict[str, str]]]:
    """What can be asked about. Only items held by MIN_COUNT patients or more, and no counts."""
    sources = {
        "diagnoses": "SELECT code, min(description), count(DISTINCT patient_id) AS n FROM conditions GROUP BY code",
        "drugs": """SELECT i, i, count(DISTINCT patient_id) AS n
            FROM (SELECT patient_id, unnest(string_split(generic_name, ' / ')) AS i FROM medications) GROUP BY i""",
        "labs": """SELECT code, min(description || ' (' || unit || ')'), count(DISTINCT patient_id) AS n
            FROM observations WHERE value_number IS NOT NULL GROUP BY code""",
    }
    return {
        kind: [
            {"code": code, "name": name}
            for code, name, _ in con.execute(f"SELECT * FROM ({sql}) WHERE n >= {MIN_COUNT} ORDER BY 2, 1").fetchall()
        ]
        for kind, sql in sources.items()
    }


def _patients(con: Connection, sql: str, *params: str) -> frozenset[str]:
    return frozenset(row[0] for row in con.execute(sql, list(params)).fetchall())


def _first_drug_dates(con: Connection, drug: str) -> FirstDrug:
    """For each patient, the earliest START date of the drug and their age on that day."""
    rows = con.execute(
        """SELECT patient_id, min(start_date), min(age_at_start) FROM medications
           WHERE list_contains(string_split(generic_name, ' / '), ?) GROUP BY patient_id""",
        [drug],
    ).fetchall()
    return {patient: (first, age) for patient, first, age in rows}


def _lab_patients(con: Connection, q: Question, first_drug: FirstDrug) -> set[str]:
    limits = [
        ("value_number > ?", q.above),
        ("value_number >= ?", q.at_least),
        ("value_number < ?", q.below),
        ("value_number <= ?", q.at_most),
    ]
    used = [(sql, value) for sql, value in limits if value is not None]
    where = "".join(f" AND {sql}" for sql, _ in used)
    # The earliest and latest matching day are enough to know if any fell before or after the first drug day.
    rows = con.execute(
        f"SELECT patient_id, min(date), max(date) FROM observations WHERE code = ?{where} GROUP BY patient_id",
        [q.lab, *(value for _, value in used)],
    ).fetchall()
    if q.lab_timing == "after_first_drug":
        return {p for p, _, latest in rows if p in first_drug and latest > first_drug[p][0]}
    if q.lab_timing == "before_first_drug":
        return {p for p, earliest, _ in rows if p in first_drug and earliest < first_drug[p][0]}
    return {p for p, _, _ in rows}


def _lab_label(q: Question) -> str:
    limits = [("above", q.above), ("at least", q.at_least), ("below", q.below), ("at most", q.at_most)]
    parts = [f"{word} {value:g}" for word, value in limits if value is not None]
    timing = {"any": "", "after_first_drug": ", after first drug day", "before_first_drug": ", before first drug day"}
    return f"Lab {q.lab} {' and '.join(parts) or 'measured'}{timing[q.lab_timing]}"


def _is_finite_number(value: object) -> bool:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:  # a whole number too large for a float
        return False
