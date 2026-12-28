"""A question that makes no sense must be refused with a reason, the same way in a JSON file and in the API."""

import json

import pytest
from fastapi.testclient import TestClient

from clinical.api import create_app
from clinical.query import Question

DRUG = {"drug": "metformin"}
LAB = {"lab": "4548-4"}

NONSENSE = {
    "negative minimum age": {**DRUG, "min_age_at_first_drug": -1},
    "negative maximum age": {**DRUG, "max_age_at_first_drug": -5},
    "minimum age over maximum": {**DRUG, "min_age_at_first_drug": 60, "max_age_at_first_drug": 40},
    "above NaN": {**LAB, "above": float("nan")},
    "below NaN": {**LAB, "below": float("nan")},
    "at most infinity": {**LAB, "at_most": float("inf")},
    "at least minus infinity": {**LAB, "at_least": float("-inf")},
    "above 7 and below 5": {**LAB, "above": 7, "below": 5},
    "above 5 and below 5": {**LAB, "above": 5, "below": 5},
    "above 5 and at most 5": {**LAB, "above": 5, "at_most": 5},
    "at least 5 and below 5": {**LAB, "at_least": 5, "below": 5},
    "at least 6 and at most 5": {**LAB, "at_least": 6, "at_most": 5},
    "misspelled filter": {"diagnossis": "44054006"},
    "blank diagnosis": {"diagnosis": ""},
    "blank drug": {"drug": "  "},
    "unknown gender": {"gender": "X"},
    "unknown timing": {**DRUG, **LAB, "lab_timing": "sometime"},
    "age without a drug": {"min_age_at_first_drug": 18},
    "limit without a lab": {"above": 5.7},
}

SENSIBLE = {
    "no filters": {},
    "exactly 5": {**LAB, "at_least": 5, "at_most": 5},
    "one age": {**DRUG, "min_age_at_first_drug": 40, "max_age_at_first_drug": 40},
    "age zero": {**DRUG, "min_age_at_first_drug": 0},
    "negative lab limit": {**LAB, "above": -3.5},
}


@pytest.fixture
def api(data, build, tmp_path):
    for n in range(12):
        data.matching_patient(f"p{n}")
    build(data)
    with TestClient(create_app(tmp_path / "clean0.duckdb")) as client:
        yield client


@pytest.fixture
def question_file(tmp_path):
    def write(filters):
        path = tmp_path / "question.json"
        path.write_text(json.dumps(filters))
        return path

    return write


@pytest.mark.parametrize("filters", NONSENSE.values(), ids=NONSENSE.keys())
def test_nonsense_is_refused_everywhere(api, question_file, filters):
    response = api.get("/count", params=filters)
    assert response.status_code == 422
    assert isinstance(response.json()["detail"], str)
    with pytest.raises(ValueError):
        Question.from_file(question_file(filters))


@pytest.mark.parametrize("filters", SENSIBLE.values(), ids=SENSIBLE.keys())
def test_sensible_questions_are_accepted_everywhere(api, question_file, filters):
    assert api.get("/count", params=filters).status_code == 200
    Question.from_file(question_file(filters))


def test_no_filters_counts_everyone(api):
    assert api.get("/count").json()["count"] == 12


@pytest.mark.parametrize(
    "filters",
    [
        {**DRUG, "min_age_at_first_drug": "18"},
        {**DRUG, "min_age_at_first_drug": 18.5},
        {**DRUG, "min_age_at_first_drug": True},
        {**LAB, "above": "5.7"},
        {**LAB, "above": True},
        {"diagnosis": 44054006},
    ],
)
def test_json_values_must_have_the_right_type(question_file, filters):
    with pytest.raises(ValueError):
        Question.from_file(question_file(filters))


@pytest.mark.parametrize("text", ["", "{", "[]", '"drug"', '{"drug": "metformin", "drug": "insulin"}'])
def test_json_file_must_be_one_object_without_repeats(tmp_path, text):
    path = tmp_path / "question.json"
    path.write_text(text)
    with pytest.raises(ValueError):
        Question.from_file(path)


def test_a_filter_given_twice_is_refused_instead_of_using_the_last(api):
    assert api.get("/count?drug=metformin&drug=insulin").status_code == 422


def test_error_messages_do_not_repeat_what_was_typed(api):
    for query in ("above=SECRET&lab=4548-4", "SECRET=1", "gender=SECRET", "min_age_at_first_drug=SECRET&drug=x"):
        response = api.get("/count?" + query)
        assert response.status_code == 422 and "SECRET" not in response.text
