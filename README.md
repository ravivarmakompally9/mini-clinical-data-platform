# Mini Clinical Data Platform

Turns four raw patient CSV files into one clean, private dataset, and answers counting questions about it without showing any patient.

**Research answer on the supplied data: 66 patients.** [ONE_PAGER.md](ONE_PAGER.md) explains the design.

## Set up

Needs Python 3.12 or newer.

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
```

## Run

Give it any folder holding `patients.csv`, `conditions.csv`, `medications.csv` and `observations.csv`. The supplied data takes about 5 seconds.

```bash
.venv/bin/python -m clinical run --data /path/to/coherent-clinical-data-csv
```

This prints what each cleaning rule did, checks that no identifier got out, and answers the research question. The dataset is written to `output/clean.duckdb`.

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

## Demo

1. `clinical run`: the row counts, the rules, the privacy check, and the answer.
2. `clinical bad-inputs`: every bad row caught, and the answer unchanged.
3. `clinical serve`: fill in the research question and count. Then clear "Result above", put 5.7 in "Result at least", and count again: it is refused.

Restart the server before a demo. It remembers earlier answers, so asking "at least 5.7" first would make it refuse the research question itself.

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

The secret behind the made-up IDs is created on first run in `.secrets/`. Keep it private and out of git; delete it and all IDs change.

Data: [Coherent Data Set](https://registry.opendata.aws/synthea-coherent-data/), MITRE, CC BY 4.0. It is synthetic and not included here.
