"""The bad-inputs demonstration must pass on good code, and must fail when a protection is taken away."""

import pytest

from clinical.bad_inputs import demonstrate
from clinical.errors import BadInputFolder
from clinical.privacy import PrivacyLeak
from clinical.rules import LAB_LIMITS


@pytest.fixture
def folder(data):
    for n in range(12):
        data.matching_patient(f"p{n}")
    data.patient("target")
    data.condition("target")
    data.drug("target")
    data.lab("target", "5.0")
    data.condition("target", code="rare", DESCRIPTION="Rare disease")
    return data.write()


def test_every_bad_input_is_caught(folder, tmp_path, capsys):
    assert demonstrate(folder, tmp_path / "key")
    shown = capsys.readouterr().out
    assert "NOT CAUGHT" not in shown and shown.count("as expected") == 14
    assert "1 more patient (1 expected)" in shown and "refused" in shown


def test_a_missing_protection_is_noticed(folder, tmp_path, capsys, monkeypatch):
    monkeypatch.setitem(LAB_LIMITS, "4548-4", (0, 1000))
    assert not demonstrate(folder, tmp_path / "key")
    assert "NOT CAUGHT" in capsys.readouterr().out


def test_folder_without_a_rare_diagnosis_is_not_a_failure(data, tmp_path, capsys):
    for n in range(12):
        data.matching_patient(f"p{n}")
    assert demonstrate(data.write(), tmp_path / "key")
    assert "not tried" in capsys.readouterr().out


def test_folder_without_diagnoses_is_explained(data, tmp_path):
    data.patient("a")
    with pytest.raises(BadInputFolder, match="conditions.csv has no rows"):
        demonstrate(data.write(), tmp_path / "key")


@pytest.mark.parametrize(
    "change",
    [
        {"code": "999-00-0000"},  # the SSN of the first patient
        {"DESCRIPTION": "See 0f8fad5b-d9cb-469f-a165-70867728950e"},
        {"DESCRIPTION": "Same as 123-45-6789"},
    ],
)
def test_identifier_in_a_diagnosis_stops_the_run(data, build, change):
    data.patient("a")
    data.condition("a", **change)
    with pytest.raises(PrivacyLeak) as error:
        build(data)
    assert not any(str(value) in str(error.value) for value in change.values())


def test_patient_id_that_is_not_in_the_patients_file_is_still_an_identifier(data, build):
    data.patient("a")
    data.condition("stranger-77")
    data.condition("a", DESCRIPTION="stranger-77")
    with pytest.raises(PrivacyLeak):
        build(data)
