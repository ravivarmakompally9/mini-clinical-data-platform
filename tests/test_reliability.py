"""Bad folders, interrupted and simultaneous runs, and errors that must not show raw data."""

import os
import re
import signal
import stat
import sys
import threading

import duckdb
import pytest
from fastapi.testclient import TestClient

from clinical import cli, pipeline
from clinical.api import create_app
from clinical.cli import RESEARCH_QUESTION
from clinical.errors import ClinicalError
from clinical.ingest import BadInputFolder
from clinical.query import Gate, Question, matching_steps


def cohort(database):
    with duckdb.connect(str(database), read_only=True) as con:
        return len(matching_steps(con, Question.from_file(RESEARCH_QUESTION))[-1][1])


def command(monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["clinical", *map(str, args)])
    return cli.main()


@pytest.fixture
def folder(data):
    data.matching_patient("a")
    return data.write()


@pytest.fixture
def paths(tmp_path):
    return tmp_path / "out" / "clean.duckdb", tmp_path / "test.key"


# --- input files ---


def test_empty_file_is_named(folder, paths):
    (folder / "conditions.csv").write_text("")
    with pytest.raises(BadInputFolder, match="conditions.csv is empty"):
        pipeline.run(folder, *paths)


def test_repeated_column_is_refused(folder, paths):
    path = folder / "conditions.csv"
    lines = path.read_text().splitlines()
    path.write_text("\n".join([lines[0] + ",CODE", lines[1] + ",x"]) + "\n")
    with pytest.raises(BadInputFolder, match="conditions.csv has the column CODE more than once"):
        pipeline.run(folder, *paths)


def test_folder_without_patients_is_refused(data, paths):
    with pytest.raises(BadInputFolder, match="patients.csv has no readable patients"):
        pipeline.run(data.write(), *paths)


def test_byte_order_mark_and_extra_columns_are_fine(folder, paths):
    path = folder / "conditions.csv"
    lines = path.read_text().splitlines()
    path.write_text("\ufeff" + "\n".join(["EXTRA," + lines[0], "x," + lines[1]]) + "\n", encoding="utf-8")
    pipeline.run(folder, *paths)
    assert cohort(paths[0]) == 1


def run_and_read_messages(folder, paths, monkeypatch, capsys):
    code = command(monkeypatch, "run", "--data", folder, "--database", paths[0], "--key-file", paths[1])
    shown = capsys.readouterr()
    assert "SECRET" not in shown.out + shown.err and "Traceback" not in shown.err
    return code, shown.err


def test_a_row_that_is_not_utf8_is_rejected_and_the_rest_survives(folder, paths, monkeypatch, capsys):
    with open(folder / "conditions.csv", "ab") as f:
        f.write(b"2001-01-01,,a,e,1,caf\xe9 SECRET\r\n")
    assert run_and_read_messages(folder, paths, monkeypatch, capsys)[0] == 0
    assert cohort(paths[0]) == 1
    with duckdb.connect(str(paths[0]), read_only=True) as con:
        assert con.execute("SELECT rule FROM rejected_rows").fetchall() == [("malformed_row",)]


def test_an_unclosed_quote_stops_the_run_instead_of_swallowing_rows(folder, paths, monkeypatch, capsys):
    with open(folder / "conditions.csv", "ab") as f:
        f.write(b'2001-01-01,,a,e,1,"SECRET\r\n' + b"2002-01-01,,a,e,2,A good row\r\n" * 3)
    code, message = run_and_read_messages(folder, paths, monkeypatch, capsys)
    assert code == 1 and "conditions.csv has a broken quotation mark at or near line 3" in message
    assert not paths[0].exists()


def test_mixed_line_endings_are_explained(folder, paths, monkeypatch, capsys):
    with open(folder / "conditions.csv", "ab") as f:
        f.write(b"2001-01-01,,a,e,1,SECRET\n")
    code, message = run_and_read_messages(folder, paths, monkeypatch, capsys)
    assert code == 1 and "conditions.csv could not be read" in message and "line ending" in message


def test_a_line_break_inside_quotes_is_a_normal_value(folder, paths):
    with open(folder / "conditions.csv", "ab") as f:
        f.write(b'2001-01-01,,a,e,1,"Two\r\nlines"\r\n')
    assert pipeline.run(folder, *paths)["files"]["conditions"] == {"in": 2, "kept": 2, "rejected": 0}


# --- cleaning ---


def test_a_tie_between_units_always_gives_the_same_standard(data, build):
    data.patient("a")
    for n in range(40):
        data.lab("a", str(n + 1), code="new-lab", unit=["mg", "ug"][n % 2], date=f"2011-01-{n % 28 + 1:02}")
    units = {build(data)[1].execute("SELECT DISTINCT unit FROM observations").fetchall()[0] for _ in range(5)}
    assert units == {("mg",)}


@pytest.mark.parametrize(
    "start, stop, kept",
    [
        ("2010-01-02T10:00:00Z", "2010-01-02", True),  # same day, no time given: nothing wrong with it
        ("2010-01-02T10:00:00Z", "2010-01-02T09:00:00Z", False),
        ("2010-01-02", "2010-01-03T09:00:00Z", True),
    ],
)
def test_stop_is_compared_fairly_when_only_one_side_has_a_time(data, build, start, stop, kept):
    data.patient("a")
    data.drug("a", start, STOP=stop)
    assert (build(data)[1].execute("SELECT stop_date FROM medications").fetchone()[0] is not None) == kept


def test_same_input_and_key_give_the_same_dataset(data, build):
    for n in range(30):
        data.matching_patient(f"p{n}")
        data.lab(f"p{n}", "7.1")  # same patient, test and time, other value
    first, second = (build(data)[1] for _ in range(2))
    for table in ("patients", "conditions", "medications", "observations", "rejected_rows", "rule_report"):
        assert first.execute(f"SELECT * FROM {table}").fetchall() == second.execute(f"SELECT * FROM {table}").fetchall()


def test_drug_without_a_name_is_reported(data, build):
    data.patient("a")
    data.drug("a", name="")
    summary, _ = build(data)
    assert ("medications", "blank_drug_name_kept", "kept", 1) in [rule[:4] for rule in summary["rules"]]


# --- runs ---


@pytest.mark.parametrize("step", ["clean", "check_no_identifiers"])
def test_a_failed_run_keeps_the_last_good_dataset(folder, paths, monkeypatch, step):
    pipeline.run(folder, *paths)
    before = paths[0].read_bytes()
    monkeypatch.setattr(pipeline, step, lambda *args: (_ for _ in ()).throw(KeyboardInterrupt()))
    with pytest.raises(KeyboardInterrupt):
        pipeline.run(folder, *paths)
    assert paths[0].read_bytes() == before
    assert os.listdir(paths[0].parent) == ["clean.duckdb"]


def test_a_failed_replacement_keeps_the_last_good_dataset(folder, paths, monkeypatch):
    pipeline.run(folder, *paths)
    before = paths[0].read_bytes()
    monkeypatch.setattr(os, "replace", lambda *args: (_ for _ in ()).throw(PermissionError("in use")))
    with pytest.raises(PermissionError):
        pipeline.run(folder, *paths)
    assert paths[0].read_bytes() == before and os.listdir(paths[0].parent) == ["clean.duckdb"]


def test_simultaneous_runs_do_not_damage_each_other(folder, paths):
    start, errors = threading.Barrier(4), []

    def one():
        start.wait()
        try:
            pipeline.run(folder, *paths)
        except Exception as error:
            errors.append(error)

    threads = [threading.Thread(target=one) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not errors
    assert cohort(paths[0]) == 1 and os.listdir(paths[0].parent) == ["clean.duckdb"]


def test_a_running_server_survives_a_new_run(data, paths):
    for n in range(12):
        data.matching_patient(f"p{n}")
    pipeline.run(data.write(), *paths)
    with TestClient(create_app(paths[0])) as api:
        pipeline.run(data.write(), *paths)
        assert api.get("/count").json()["count"] == 12


@pytest.mark.skipif(os.name != "posix", reason="file permissions work differently on Windows")
def test_dataset_is_readable_only_by_its_owner(folder, paths):
    pipeline.run(folder, *paths)
    assert stat.S_IMODE(paths[0].stat().st_mode) == 0o600


# --- API and command line ---


def test_people_asking_at_the_same_time_cannot_split_an_attack(data, paths):
    for n in range(20):
        data.matching_patient(f"p{n}")
    for row in data.rows["observations"][:3]:
        row["VALUE"] = "5.7"
    pipeline.run(data.write(), *paths)
    limits = [{"above": 5.7}, {"at_least": 5.7}] * 10
    results, start = [], threading.Barrier(len(limits))
    with TestClient(create_app(paths[0])) as api:

        def ask(limit):
            start.wait()
            results.append((limit, api.get("/count", params={"lab": "4548-4", **limit}).json()["status"]))

        threads = [threading.Thread(target=ask, args=(limit,)) for limit in limits]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
    answered = {next(iter(limit)) for limit, status in results if status == "answered"}
    assert len(results) == 20 and len(answered) == 1


def test_gate_refuses_new_groups_when_its_memory_is_full(monkeypatch):
    monkeypatch.setattr("clinical.query.MAX_REMEMBERED", 2)
    gate = Gate()
    groups = [frozenset(range(n)) for n in (20, 40, 60)]
    assert [gate.release(g)["status"] for g in groups] == ["answered", "answered", "refused"]
    assert gate.release(groups[0])["status"] == "answered"  # an old answer can still be repeated


def test_quality_hides_small_counts_but_the_owner_sees_them(data, paths):
    for n in range(12):
        data.matching_patient(f"p{n}")
    data.rows["patients"][0]["BIRTHDATE"] = ""
    summary = pipeline.run(data.write(), *paths)
    assert ("patients", "bad_birth_date_blanked", "fixed", 1) in [rule[:4] for rule in summary["rules"]]
    with TestClient(create_app(paths[0])) as api:
        rules = {(r["file"], r["rule"]): r for r in api.get("/quality").json()}
    assert rules["patients", "bad_birth_date_blanked"]["rows"] is None
    assert rules["patients", "bad_birth_date_blanked"]["hidden"] is True
    assert rules["medications", "generic_drug_name"]["rows"] == 12
    assert rules["patients", "repeated_row"]["rows"] == 0


def test_summary_shows_rows_per_file_but_hides_small_numbers(data, paths):
    for n in range(12):
        data.matching_patient(f"p{n}")
    data.rows["conditions"].append(data.rows["conditions"][0])
    data.rows["medications"] = data.rows["medications"][:5]
    pipeline.run(data.write(), *paths)
    with TestClient(create_app(paths[0])) as api:
        files = {row["file"]: (row["kept"], row["rejected"]) for row in api.get("/summary").json()}
    assert files == {"patients": (12, 0), "conditions": (12, None), "medications": (None, 0), "observations": (12, 0)}


def test_demo_page_loads_and_uses_nothing_from_outside(folder, paths):
    pipeline.run(folder, *paths)
    with TestClient(create_app(paths[0])) as api:
        page = api.get("/")
    assert page.status_code == 200 and "Mini Clinical Data Platform" in page.text
    assert not re.search(r"""(src|href|url)\s*[=(]\s*["']?(https?:)?//""", page.text)


@pytest.mark.parametrize(
    "args, message",
    [
        (["ask", "{question}", "--database", "{tmp}/none.duckdb"], "Build it first"),
        (["serve", "--database", "{tmp}/none.duckdb"], "Build it first"),
        (["ask", "{question}", "--database", "{tmp}/text.duckdb"], "not a dataset"),
        (["ask", "{question}", "--database", "{tmp}/other.duckdb"], "not a dataset"),
        (["ask", "{tmp}/none.json", "--database", "{tmp}/other.duckdb"], "none.json"),
        (["run", "--data", "{tmp}/none", "--database", "{tmp}/x.duckdb", "--key-file", "{tmp}/k"], "patients.csv not found"),
    ],
)
def test_mistakes_give_one_clear_line_and_exit_code_1(tmp_path, monkeypatch, capsys, args, message):
    (tmp_path / "text.duckdb").write_text("this is not a database, it is some text" * 200)
    duckdb.connect(str(tmp_path / "other.duckdb")).close()
    args = [a.format(tmp=tmp_path, question=RESEARCH_QUESTION) for a in args]
    assert command(monkeypatch, *args) == 1
    shown = capsys.readouterr().err
    assert shown.startswith("Error: ") and message in shown and shown.count("\n") == 1


def test_an_unexpected_error_does_not_show_its_text(folder, paths, monkeypatch, capsys):
    monkeypatch.setattr(pipeline, "clean", lambda *args: (_ for _ in ()).throw(duckdb.ConversionException("SECRET")))
    assert command(monkeypatch, "run", "--data", folder, "--database", paths[0], "--key-file", paths[1]) == 1
    shown = capsys.readouterr()
    assert "SECRET" not in shown.out + shown.err and "ConversionException" in shown.err


def test_ctrl_c_is_reported_calmly(folder, paths, monkeypatch, capsys):
    monkeypatch.setattr(pipeline, "clean", lambda *args: (_ for _ in ()).throw(KeyboardInterrupt()))
    assert command(monkeypatch, "run", "--data", folder, "--database", paths[0], "--key-file", paths[1]) == 130
    assert "Stopped" in capsys.readouterr().err


def test_log_has_stages_and_totals_but_no_data(folder, paths, monkeypatch, capsys):
    assert command(monkeypatch, "run", "--verbose", "--data", folder, "--database", paths[0], "--key-file", paths[1]) == 0
    log = capsys.readouterr().err
    for expected in ("stage=load", "stage=clean", "stage=privacy_check", "seconds=", "file=observations", "rows=1"):
        assert expected in log
    for secret in ("Firsta", "Lasta", "999-00", "Main Street", "44054006", "4548-4", paths[1].read_text().strip()):
        assert secret not in log


@pytest.mark.parametrize("number", [signal.SIGINT, signal.SIGTERM])
def test_a_stop_during_a_database_step_is_not_reported_as_a_bug(folder, paths, monkeypatch, capsys, number):
    def busy(*args):
        try:
            signal.raise_signal(number)
        except KeyboardInterrupt:
            raise RuntimeError("Query interrupted") from None  # what DuckDB does in the middle of a query

    before = signal.getsignal(number)
    monkeypatch.setattr(pipeline, "clean", busy)
    assert command(monkeypatch, "run", "--data", folder, "--database", paths[0], "--key-file", paths[1]) == 130
    assert "Stopped" in capsys.readouterr().err
    assert os.listdir(paths[0].parent) == [] and signal.getsignal(number) == before


def test_running_out_of_memory_is_explained(folder, paths, monkeypatch):
    monkeypatch.setattr(pipeline, "clean", lambda *args: (_ for _ in ()).throw(duckdb.OutOfMemoryException("SECRET")))
    with pytest.raises(ClinicalError, match="Not enough memory"):
        pipeline.run(folder, *paths)


def test_api_hides_the_text_of_a_database_error(folder, paths, monkeypatch, caplog):
    pipeline.run(folder, *paths)
    monkeypatch.setattr("clinical.api.ask", lambda *args: (_ for _ in ()).throw(duckdb.ConversionException("SECRET")))
    with TestClient(create_app(paths[0])) as api:
        response = api.get("/count")
    assert response.status_code == 500 and "SECRET" not in response.text + caplog.text
