"""The boundaries in the wording of the question, and agreement with a separate implementation."""

import random

import pytest

from clinical.cli import RESEARCH_QUESTION
from clinical.query import Question, matching_steps
from tools.independent_check import answer

QUESTION = Question.from_file(RESEARCH_QUESTION)


def count(con):
    return len(matching_steps(con, QUESTION)[-1][1])


@pytest.mark.parametrize("value, date, expected", [
    ("5.8", "2010-06-16T00:00:00Z", 1),  # the next day, just above
    ("5.7", "2011-01-01T10:00:00Z", 0),  # exactly 5.7 is not above 5.7
    ("9.0", "2010-06-15T23:59:59Z", 0),  # later the same day does not count
    ("9.0", "2010-06-14T10:00:00Z", 0),  # before metformin
    ("9.0", "2010-06-16T00:30:00+05:30", 1),  # the date as written, even if it is the 15th in UTC
])
def test_lab_boundaries(data, build, value, date, expected):
    data.patient("a")
    data.condition("a")
    data.drug("a")
    data.lab("a", value, date)
    assert count(build(data)[1]) == expected


@pytest.mark.parametrize("birth, expected", [
    ("1992-06-15", 1),  # 18th birthday on the day metformin started
    ("1992-06-16", 0),  # 18th birthday is tomorrow
])
def test_age_boundary(data, build, birth, expected):
    data.matching_patient("a", birth)
    assert count(build(data)[1]) == expected


def test_leap_day_birthday_is_counted_from_1_march(data, build):
    data.patient("a", "1992-02-29")
    data.condition("a")
    data.drug("a", "2010-02-28T10:00:00Z")
    data.lab("a")
    assert count(build(data)[1]) == 0


def test_earliest_metformin_row_is_used_and_combinations_count(data, build):
    data.matching_patient("a")
    data.drug("a", "2009-01-01T10:00:00Z", "Glipizide 5 MG / Metformin hydrochloride 500 MG Oral Tablet")
    data.rows["observations"][0]["DATE"] = "2009-01-02T10:00:00Z"  # after the first row only
    assert count(build(data)[1]) == 1


def test_diagnosis_may_come_later_but_prediabetes_does_not_count(data, build):
    data.matching_patient("later")
    data.rows["conditions"][0]["START"] = "2020-01-01"
    data.matching_patient("prediabetes")
    data.rows["conditions"][1]["CODE"] = "15777000"
    assert count(build(data)[1]) == 1


@pytest.mark.parametrize("seed", range(5))
def test_agrees_with_independent_check_on_random_patients(data, build, seed):
    rng = random.Random(seed)
    day = lambda first, last: f"{rng.randint(first, last)}-{rng.randint(1, 12):02}-{rng.randint(1, 28):02}"
    for n in range(300):
        patient = f"s{seed}-{n}"
        data.patient(patient, day(1985, 1995))
        if rng.random() < 0.8:
            data.condition(patient, rng.choice(["44054006", "44054006", "15777000"]))
        for _ in range(rng.randint(0, 3)):
            data.drug(patient, day(2005, 2012) + "T10:00:00Z")
        for _ in range(rng.randint(0, 4)):
            data.lab(patient, str(round(rng.uniform(5.4, 6.0), 1)), day(2005, 2013) + "T12:00:00Z")
    _, con = build(data)
    assert count(con) == answer(data.path) > 0
