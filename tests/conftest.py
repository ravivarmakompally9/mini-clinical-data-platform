"""A tiny made-up data folder that each test can fill with exactly the rows it needs."""

import csv

import duckdb
import pytest

from clinical import pipeline
from clinical.rules import LAYOUT


class DataFolder:
    def __init__(self, path):
        self.path = path
        self.rows = {table: [] for table in LAYOUT}

    def patient(self, id, birth="1960-05-20", **more):
        self.rows["patients"].append({
            "Id": id, "BIRTHDATE": birth, "SSN": f"999-00-{len(self.rows['patients']):04}", "FIRST": f"First{id}",
            "LAST": f"Last{id}", "ADDRESS": f"{id} Main Street", "GENDER": "F", **more})

    def condition(self, patient, code="44054006", start="2000-01-01", **more):
        self.rows["conditions"].append({"PATIENT": patient, "CODE": code, "START": start, "DESCRIPTION": "Diabetes", **more})

    def drug(self, patient, start="2010-06-15T10:00:00Z", name="24 HR Metformin hydrochloride 500 MG Oral Tablet", **more):
        self.rows["medications"].append({"PATIENT": patient, "START": start, "CODE": "860975", "DESCRIPTION": name, **more})

    def lab(self, patient, value="6.5", date="2011-01-01T10:00:00Z", code="4548-4", unit="%", **more):
        self.rows["observations"].append({
            "PATIENT": patient, "VALUE": value, "DATE": date, "CODE": code, "UNITS": unit, "TYPE": "numeric",
            "DESCRIPTION": "Some lab", **more})

    def matching_patient(self, id, birth="1960-05-20"):
        """Someone the research question should count."""
        self.patient(id, birth)
        self.condition(id)
        self.drug(id)
        self.lab(id)

    def write(self):
        self.path.mkdir(exist_ok=True)
        for table, columns in LAYOUT.items():
            with open(self.path / f"{table}.csv", "w", newline="") as f:
                writer = csv.DictWriter(f, columns, restval="")
                writer.writeheader()
                writer.writerows(self.rows[table])
        return self.path


@pytest.fixture
def data(tmp_path):
    return DataFolder(tmp_path / "data")


@pytest.fixture
def build(tmp_path):
    """Run the pipeline on a DataFolder. Returns (summary, connection to the clean dataset)."""
    connections = []

    def run(folder, key="test.key"):
        database = tmp_path / f"clean{len(connections)}.duckdb"
        summary = pipeline.run(folder.write(), database, tmp_path / key)
        connections.append(duckdb.connect(str(database), read_only=True))
        return summary, connections[-1]

    yield run
    for con in connections:
        con.close()
