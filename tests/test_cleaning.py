import pytest

from clinical import ingest
from clinical.drugs import generic_name


def rules(summary):
    return {(file, rule): rows for file, rule, _, rows, _ in summary["rules"] if rows}


def test_units_end_up_the_same(data, build):
    data.patient("a")
    data.lab("a", "48", unit="mmol/mol")
    data.lab("a", "6.5")
    data.lab("a", "2.7", code="10834-0", unit="g/L")  # label is wrong, number is right
    data.lab("a", "28", code="10834-0", unit="g/L")  # really g/L
    data.lab("a", "68", code="2885-2", unit="g/dL")  # label is wrong, needs converting
    data.lab("a", "30", code="1742-6", unit="[iU]/L")
    _, con = build(data)
    values = con.execute("SELECT code, unit, list_sort(list(round(value_number, 1))) FROM observations GROUP BY ALL ORDER BY code").fetchall()
    assert values == [("10834-0", "g/dL", [2.7, 2.8]), ("1742-6", "U/L", [30]), ("2885-2", "g/dL", [6.8]), ("4548-4", "%", [6.5, 6.5])]


def test_only_identical_rows_are_repeats(data, build):
    data.patient("a")
    data.lab("a", "6.5")
    data.lab("a", "6.5")
    data.lab("a", "6.6")
    summary, con = build(data)
    assert con.execute("SELECT count(*) FROM observations").fetchone()[0] == 2
    assert rules(summary)["observations", "repeated_row"] == 1


def test_unusable_stop_keeps_the_row(data, build):
    data.patient("a")
    data.drug("a", "2010-01-02T10:00:00Z", STOP="2010-01-01T10:00:00Z")
    summary, con = build(data)
    assert con.execute("SELECT stop_date FROM medications").fetchall() == [(None,)]
    assert rules(summary)["medications", "bad_stop_blanked"] == 1


def test_patient_without_a_birth_date_is_kept_with_unknown_age(data, build):
    data.patient("a", birth="")
    data.drug("a")
    _, con = build(data)
    assert con.execute("SELECT age_at_start FROM medications").fetchall() == [(None,)]


def test_missing_file_and_missing_column_are_explained(data, build, tmp_path):
    with pytest.raises(ingest.BadInputFolder, match="patients.csv not found"):
        ingest._read_header(tmp_path / "patients.csv", ["Id"])
    (tmp_path / "patients.csv").write_text("Name\nx\n")
    with pytest.raises(ingest.BadInputFolder, match="missing column.*Id"):
        ingest._read_header(tmp_path / "patients.csv", ["Id"])


@pytest.mark.parametrize("description, expected", [
    ("24 HR Metformin hydrochloride 500 MG Extended Release Oral Tablet", "metformin"),
    ("10 ML Furosemide 10 MG/ML Injection", "furosemide"),
    ("Vitamin B 12 5 MG/ML Injectable Solution", "vitamin b 12"),
    ("Acetaminophen 325 MG / oxyCODONE Hydrochloride 5 MG Oral Tablet", "acetaminophen / oxycodone"),
    ("Yaz 28 Day Pack", "drospirenone / ethinyl estradiol"),
    ("Insulin Lispro 100 UNT/ML Injectable Solution [Humalog]", "insulin lispro"),
])
def test_generic_names(description, expected):
    assert generic_name(description) == expected
