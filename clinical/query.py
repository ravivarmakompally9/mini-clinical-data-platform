"""Count patients. Nothing in this file can return an individual record."""

import json
from dataclasses import dataclass, fields
from datetime import date
from pathlib import Path

from .rules import MAX_AGE, MIN_COUNT

TIMINGS = ("any", "after_first_drug", "before_first_drug")


@dataclass(frozen=True)
class Question:
    """Every filter is optional. A patient must pass all the filters that are set."""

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

    def __post_init__(self):
        if self.lab_timing not in TIMINGS:
            raise ValueError(f"lab_timing must be one of: {', '.join(TIMINGS)}")
        needs_drug = self.lab_timing != "any" or self.min_age_at_first_drug is not None or self.max_age_at_first_drug is not None
        if needs_drug and not self.drug:
            raise ValueError("age and lab timing are measured from the first drug date, so a drug is needed")
        if (self.min_age_at_first_drug or 0) > MAX_AGE or (self.max_age_at_first_drug or 0) >= MAX_AGE:
            raise ValueError(f"ages from {MAX_AGE} up are stored as {MAX_AGE}, so older limits cannot be used")
        if not self.lab and (self.lab_timing != "any" or any(v is not None for v in (self.above, self.at_least, self.below, self.at_most))):
            raise ValueError("a value limit or lab timing needs a lab code")

    @classmethod
    def from_file(cls, path: Path) -> "Question":
        data = json.loads(Path(path).read_text())
        data.pop("question", None)  # the wording, for people
        unknown = set(data) - {f.name for f in fields(cls)}
        if unknown:
            raise ValueError(f"unknown filter(s): {', '.join(sorted(unknown))}")
        return cls(**data)


def matching_steps(con, q: Question) -> list[tuple[str, frozenset[str]]]:
    """Apply the filters one by one. Returns (description, patients still in) after each step.

    Internal: these are sets of made-up IDs. Only `Gate` may turn them into numbers for a user.
    """
    steps = [("All patients", _patients(con, "SELECT patient_id FROM patients"))]

    def keep(label: str, sql: str, *params) -> None:
        steps.append((label, steps[-1][1] & _patients(con, sql, *params)))

    if q.gender:
        keep(f"Gender {q.gender}", "SELECT patient_id FROM patients WHERE gender = ?", q.gender.upper())
    if q.diagnosis:
        keep(f"Diagnosis {q.diagnosis}", "SELECT patient_id FROM conditions WHERE code = ?", q.diagnosis)
    first_drug = _first_drug_dates(con, q.drug) if q.drug else {}
    if q.drug:
        steps.append((f"Ever started {q.drug.lower()}", steps[-1][1].intersection(first_drug)))
    if q.min_age_at_first_drug is not None:
        old_enough = {p for p, (_, age) in first_drug.items() if age is not None and age >= q.min_age_at_first_drug}
        steps.append((f"Aged {q.min_age_at_first_drug} or over at first {q.drug.lower()}", steps[-1][1] & old_enough))
    if q.max_age_at_first_drug is not None:
        young_enough = {p for p, (_, age) in first_drug.items() if age is not None and age <= q.max_age_at_first_drug}
        steps.append((f"Aged {q.max_age_at_first_drug} or under at first {q.drug.lower()}", steps[-1][1] & young_enough))
    if q.lab:
        steps.append((_lab_label(q), steps[-1][1] & _lab_patients(con, q, first_drug)))
    return steps


class Gate:
    """Decides whether a count may be shown.

    Rule 1: refuse any count below MIN_COUNT, without saying what it was (zero included).
    Rule 2: refuse a count that differs from an earlier answer by fewer than MIN_COUNT patients, because
    subtracting the two would describe that small group. See ONE_PAGER.md for what this does not catch.
    """

    def __init__(self):
        self._answered: set[frozenset[str]] = set()

    def release(self, patients: frozenset[str]) -> dict:
        if len(patients) < MIN_COUNT:
            return {"status": "refused", "reason": f"Fewer than {MIN_COUNT} patients match."}
        for earlier in self._answered:
            small_gap = 0 < abs(len(earlier) - len(patients)) < MIN_COUNT
            if small_gap and (earlier < patients or patients < earlier):
                return {"status": "refused", "reason": "Too close to an earlier answer: comparing the two would "
                        f"describe a group of fewer than {MIN_COUNT} patients."}
        self._answered.add(patients)
        return {"status": "answered", "count": len(patients)}


def ask(con, q: Question, gate: Gate) -> dict:
    """The final count, plus how each filter narrowed the group. Every number passes through the gate."""
    steps = matching_steps(con, q)
    gate.release(steps[0][1])  # the total is public, so it counts as already answered
    result = gate.release(steps[-1][1])
    if result["status"] == "answered":
        # Steps come second, so a hidden step can never cost the user the actual answer.
        result["steps"] = [{"filter": label, **gate.release(patients)} for label, patients in steps]
    return result


def catalog(con) -> dict[str, list[dict]]:
    """What can be asked about. Only items held by MIN_COUNT patients or more, and no counts."""
    sources = {
        "diagnoses": "SELECT code, any_value(description), count(DISTINCT patient_id) n FROM conditions GROUP BY code",
        "drugs": "SELECT i, i, count(DISTINCT patient_id) n FROM (SELECT patient_id, unnest(string_split(generic_name, ' / ')) i FROM medications) GROUP BY i",
        "labs": "SELECT code, any_value(description || ' (' || unit || ')'), count(DISTINCT patient_id) n FROM observations WHERE value_number IS NOT NULL GROUP BY code",
    }
    return {
        name: [{"code": c, "name": n} for c, n, _ in con.execute(f"SELECT * FROM ({sql}) WHERE n >= {MIN_COUNT} ORDER BY 2").fetchall()]
        for name, sql in sources.items()
    }


def _patients(con, sql: str, *params) -> frozenset[str]:
    return frozenset(row[0] for row in con.execute(sql, list(params)).fetchall())


def _first_drug_dates(con, drug: str) -> dict[str, tuple[date, int | None]]:
    """For each patient, the earliest START date of the drug and their age on that day."""
    rows = con.execute(
        """SELECT patient_id, min(start_date), min(age_at_start) FROM medications
           WHERE list_contains(string_split(generic_name, ' / '), ?) GROUP BY patient_id""", [drug.lower()]
    ).fetchall()
    return {patient: (first, age) for patient, first, age in rows}


def _lab_patients(con, q: Question, first_drug: dict) -> set[str]:
    limits = [("value_number > ?", q.above), ("value_number >= ?", q.at_least),
              ("value_number < ?", q.below), ("value_number <= ?", q.at_most)]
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
