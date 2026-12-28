# Mini Clinical Data Platform

Turns four raw patient CSV files into one clean, private dataset, and answers counting questions about it without showing any patient.

**Research answer on the supplied data: 66 patients.** [ONE_PAGER.md](ONE_PAGER.md) explains the design.

## Set up

Needs Python 3.12 or newer.

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
```

## Run

Give it any folder holding `patients.csv`, `conditions.csv`, `medications.csv` and `observations.csv`. The supplied data takes about 4 seconds and 2 GB of memory (Apple M5).

```bash
.venv/bin/python -m clinical run --data /path/to/coherent-clinical-data-csv
```

This prints what each cleaning rule did, checks that no identifier got out, and answers the research question. The dataset is written to `output/clean.duckdb`. Add `--verbose` to log stages, timings and row totals.

| To do this | Run `.venv/bin/python -m ...` |
|---|---|
| Show 14 bad rows and 2 prying queries being handled | `clinical bad-inputs --data FOLDER` |
| Open the query page at http://localhost:8000 (API docs at `/docs`) | `clinical serve` |
| Answer a new question: copy the JSON file and change the filters | `clinical ask questions/metformin_hba1c.json` |
| Run the tests | `pytest` |

To check the answer with a separate script that shares no code with the pipeline:

```bash
python3 tools/independent_check.py /path/to/coherent-clinical-data-csv
```

## Check the code

```bash
.venv/bin/pip install -r requirements-dev.txt
```

```bash
.venv/bin/ruff format --check . && .venv/bin/ruff check . && .venv/bin/mypy && .venv/bin/python -m pytest --cov
```

GitHub Actions runs the same checks on pushes and pull requests to `main` with Python 3.14. The tests create synthetic records and temporary keys locally. They need no uploaded dataset or repository secrets. Strict type checks cover `clinical` and `tools`. The 42 original tests stay byte-for-byte unchanged, with formatting exclusions and narrow lint exceptions for existing style issues.

## Demo

1. `clinical run`: the row counts, the rules, the privacy check, and the answer.
2. `clinical bad-inputs`: every bad row caught, and the answer unchanged.
3. `clinical serve`: fill in the research question and count. Then clear "Result above", put 5.7 in "Result at least", and count again: it is refused.

Restart the server before a demo. It remembers earlier answers, so asking "at least 5.7" first would make it refuse the research question itself.

## How it works

```
4 CSV files -> ingest (as text) -> clean (reject, fix, de-identify) -> leak check -> clean.duckdb
                         all in memory                                                   |
                          command line or API -> question -> gate -> a count, or a refusal
```

- The new dataset is built in a private temporary folder and swapped in at the end. A failed or stopped run leaves the old one as it was, and two runs at once cannot mix: the last to finish wins.
- A running server keeps answering from the dataset it opened. Restart it to use a new one.
- The API returns HTTP 422 for unknown, repeated, blank or contradictory filters. Invalid JSON questions exit with code 1.
- The application logs stage names and aggregate counts. Validation errors omit rejected values. Keep sensitive information out of file paths and request URLs.
- Exit codes: 0 done, 1 failed, 2 wrong arguments, 3 server could not start, 130 stopped by the user.

## Where things are

| File | Job |
|---|---|
| `clinical/rules.py` | Every judgement call: units, limits, and the reason for each rule |
| `clinical/ingest.py` | Load the CSVs as text; catch malformed rows |
| `clinical/clean.py` | Reject, fix and de-identify rows |
| `clinical/drugs.py` | Drug description to generic name |
| `clinical/privacy.py` | Made-up IDs, date shifting, final leak check |
| `clinical/query.py` | Questions, and the gate that refuses unsafe counts |
| `clinical/api.py`, `page.html` | Query API and demo page |
| `clinical/bad_inputs.py` | The attacks on our own pipeline |
| `clinical/pipeline.py`, `cli.py` | Run the steps safely; commands, messages and logging |
| `clinical/database.py`, `errors.py` | Shared DuckDB helpers; errors that are safe to show |

The secret behind the made-up IDs is created on first run in `.secrets/`. Keep a private backup, out of git: delete it and all IDs change.

## When something goes wrong

| Message | What to do |
|---|---|
| `The key file ... is damaged` | Restore it from your backup. The program never replaces it by itself, because every ID would change |
| `... has a broken quotation mark at or near line N` | Fix that line. Rows after it cannot be told apart, so nothing is imported |
| `... could not be read` | Save the file as comma-separated UTF-8 with one kind of line ending |
| `No dataset at ...` | Use `clinical run` first |
| `Not enough memory` | Close other programs or use a larger computer. `run` never writes raw rows to disk to save memory |
| `Too many different questions since the server started` | Ask the data owner to review the query history limit. Restarting resets the privacy history for everyone |
| `unexpected ... at file.py:123` | A bug. The text is hidden because it could quote a patient's row |

If the computer loses power or the program is force-killed during a run, delete any `.unfinished-*` folder next to the dataset.

[ONE_PAGER.md](ONE_PAGER.md) lists the known limits. This is a hackathon project: it has not been assessed against HIPAA, GDPR or any other standard.

Data: [Coherent Data Set](https://registry.opendata.aws/synthea-coherent-data/), MITRE, CC BY 4.0. It is synthetic and not included here.
