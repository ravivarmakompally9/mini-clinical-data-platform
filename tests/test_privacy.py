import pytest
from fastapi.testclient import TestClient

from clinical.api import create_app
from clinical.privacy import PrivacyLeak
from clinical.query import Gate


def dump(con):
    tables = [t for (t,) in con.execute("SELECT table_name FROM duckdb_tables()").fetchall()]
    return "\n".join(str(con.execute(f"SELECT * FROM {t}").fetchall()) for t in tables)


def test_no_raw_identifier_in_any_table_including_the_rejects(data, build):
    data.matching_patient("patient-one")
    data.lab("patient-one", "not a number, call Firstpatient-one")
    data.lab("ghost-patient")
    text = dump(build(data)[1])
    for secret in ("patient-one", "ghost-patient", "999-00-", "Main Street", "1960"):
        assert secret not in text


def test_pipeline_stops_and_writes_nothing_if_an_identifier_gets_through(data, build, tmp_path):
    data.patient("a")
    data.condition("a", DESCRIPTION="Diabetes of Firsta Lasta")  # a column that should never hold a name
    with pytest.raises(PrivacyLeak):
        build(data)
    assert not list(tmp_path.glob("clean*"))


@pytest.mark.parametrize("text", ["Seen by Firsta Lasta", "call FIRSTA.", "lives at a Main Street", "ssn 999-00-0000"])
def test_text_naming_a_patient_is_withheld_but_the_event_stays(data, build, text):
    data.patient("a")
    data.lab("a", text, TYPE="text", unit="")
    data.lab("a", "Never smoker", TYPE="text", unit="")
    _, con = build(data)
    assert sorted(con.execute("SELECT coalesce(value_text, '') FROM observations").fetchall()) == [("",), ("Never smoker",)]


def test_ids_are_stable_with_one_key_and_different_with_another(data, build):
    data.matching_patient("a")
    ids = [build(data, key)[1].execute("SELECT patient_id FROM patients").fetchone()[0] for key in ("k1", "k1", "k2")]
    assert ids[0] == ids[1] != ids[2]


def test_all_dates_of_a_patient_move_by_the_same_amount(data, build):
    data.patient("a", DEATHDATE="2015-01-01")
    data.condition("a", start="2000-01-01")
    data.drug("a", "2010-06-15T10:00:00Z")
    data.lab("a", date="2011-01-01T10:00:00Z")
    moved = build(data)[1].execute("""
        SELECT death_date - DATE '2015-01-01', c.start_date - DATE '2000-01-01',
            m.start_date - DATE '2010-06-15', o.date - DATE '2011-01-01'
        FROM patients JOIN conditions c USING (patient_id) JOIN medications m USING (patient_id) JOIN observations o USING (patient_id)
    """).fetchone()
    assert len(set(moved)) == 1 and 0 < abs(moved[0]) <= 365


def group(n):
    return frozenset(range(n))


def test_gate_refuses_small_groups_without_giving_the_number():
    for n in (0, 1, 9):
        result = Gate().release(group(n))
        assert result == {"status": "refused", "reason": "Fewer than 10 patients match."}
    assert Gate().release(group(10)) == {"status": "answered", "count": 10}


def test_gate_refuses_two_counts_that_differ_by_a_few_patients():
    gate = Gate()
    assert gate.release(group(50))["status"] == "answered"
    assert gate.release(group(50))["status"] == "answered"  # asking again reveals nothing new
    assert gate.release(group(52))["status"] == "refused"
    assert gate.release(group(41))["status"] == "refused"
    assert gate.release(group(60))["status"] == "answered"


def test_api_returns_counts_and_rejects_nonsense(data, build, tmp_path):
    for n in range(12):
        data.matching_patient(f"p{n}")
    data.condition("p1", code="rare", DESCRIPTION="Rare disease")
    build(data)
    api = TestClient(create_app(tmp_path / "clean0.duckdb"))
    assert api.get("/count", params={"drug": "metformin"}).json()["count"] == 12
    assert "count" not in api.get("/count", params={"diagnosis": "rare"}).json()
    assert "Rare disease" not in api.get("/catalog").text
    assert "PAT-" not in api.get("/count", params={"drug": "metformin"}).text
    assert api.get("/count", params={"lab_timing": "after_first_drug", "lab": "4548-4"}).status_code == 422
    assert api.get("/count", params={"drug": "metformin", "min_age_at_first_drug": 95}).status_code == 422
    assert api.get("/count", params={"above": "lots"}).status_code == 422
