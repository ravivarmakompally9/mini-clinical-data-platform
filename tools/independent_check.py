"""Answer the research question straight from the raw CSVs, sharing no code with the pipeline.

Standard library only: python tools/independent_check.py DATA_FOLDER
It exists to catch mistakes in the pipeline, so it must not import from `clinical`.
It expects readable rows; it is not meant for the bad-input data.
"""

import csv
import sys
from collections.abc import Iterator
from pathlib import Path


def rows(folder: str | Path, name: str) -> Iterator[dict[str, str]]:
    with open(Path(folder) / name, newline="", encoding="utf-8-sig") as f:
        yield from csv.DictReader(f)


def age(birth: str, day: str) -> int:
    by, bm, bd = map(int, birth.split("-"))
    y, m, d = map(int, day.split("-"))
    return y - by - ((m, d) < (bm, bd))


def answer(folder: str | Path) -> int:
    birth = {r["Id"]: r["BIRTHDATE"] for r in rows(folder, "patients.csv")}
    diabetic = {r["PATIENT"] for r in rows(folder, "conditions.csv") if r["CODE"] == "44054006"}
    first: dict[str, str] = {}
    for r in rows(folder, "medications.csv"):
        if "metformin" in r["DESCRIPTION"].lower():
            day = r["START"][:10]
            first[r["PATIENT"]] = min(day, first.get(r["PATIENT"], day))
    eligible = {p for p in diabetic if p in first and age(birth[p], first[p]) >= 18}
    return len(
        {
            r["PATIENT"]
            for r in rows(folder, "observations.csv")
            if r["CODE"] == "4548-4"
            and r["PATIENT"] in eligible
            and r["DATE"][:10] > first[r["PATIENT"]]
            and float(r["VALUE"]) > 5.7
        }
    )


if __name__ == "__main__":
    print(answer(sys.argv[1]))
