"""A damaged key must stop the run. Using it, or quietly making a new one, would break every made-up ID."""

import os
import stat
import threading

import pytest

from clinical.privacy import Pseudonymizer

GOOD = "ab" * 32


@pytest.mark.parametrize(
    "content",
    [
        "",
        "\n",
        "ab" * 16,
        "ab" * 31 + "a",
        "ab" * 33,
        "zz" * 32,
        "ab " * 32,
        GOOD + "\n" + GOOD,
    ],
    ids=["empty", "blank line", "half", "one digit short", "too long", "not hex", "spaces inside", "two keys"],
)
def test_damaged_key_is_refused_and_left_alone(tmp_path, content):
    path = tmp_path / "pseudonym.key"
    path.write_text(content)
    with pytest.raises(ValueError) as error:
        Pseudonymizer.from_file(path)
    assert path.read_text() == content
    assert not content.strip() or content.strip() not in str(error.value)


def test_binary_key_file_is_refused(tmp_path):
    path = tmp_path / "pseudonym.key"
    path.write_bytes(b"\xff\xfe\x00" * 20)
    with pytest.raises(ValueError):
        Pseudonymizer.from_file(path)


@pytest.mark.parametrize("content", [GOOD, GOOD + "\n", GOOD.upper()])
def test_valid_key_is_accepted(tmp_path, content):
    path = tmp_path / "pseudonym.key"
    path.write_text(content)
    assert Pseudonymizer.from_file(path).token("PAT", "x") == Pseudonymizer(bytes.fromhex(GOOD)).token("PAT", "x")


@pytest.mark.parametrize("key", [b"", b"short", b"x" * 33])
def test_a_weak_key_cannot_be_used_directly(key):
    with pytest.raises(ValueError):
        Pseudonymizer(key)


@pytest.mark.skipif(os.name != "posix", reason="file permissions work differently on Windows")
def test_new_key_is_private(tmp_path):
    path = tmp_path / "secrets" / "pseudonym.key"
    Pseudonymizer.from_file(path)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700


def test_first_runs_at_the_same_moment_share_one_key(tmp_path):
    path, start, tokens, errors = tmp_path / "pseudonym.key", threading.Barrier(8), [], []

    def first_run():
        start.wait()
        try:
            tokens.append(Pseudonymizer.from_file(path).token("PAT", "x"))
        except Exception as error:
            errors.append(error)

    threads = [threading.Thread(target=first_run) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not errors and len(tokens) == 8 and len(set(tokens)) == 1
    assert [p.name for p in tmp_path.iterdir()] == ["pseudonym.key"]
