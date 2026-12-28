"""Every data decision that is a judgement call lives here, so it can be reviewed in one place."""

# The layout of the input folder. Column order does not matter; missing columns stop the run.
LAYOUT = {
    "patients": [
        "Id",
        "BIRTHDATE",
        "DEATHDATE",
        "SSN",
        "DRIVERS",
        "PASSPORT",
        "PREFIX",
        "FIRST",
        "LAST",
        "SUFFIX",
        "MAIDEN",
        "MARITAL",
        "RACE",
        "ETHNICITY",
        "GENDER",
        "BIRTHPLACE",
        "ADDRESS",
        "CITY",
        "STATE",
        "COUNTY",
        "ZIP",
        "LAT",
        "LON",
        "HEALTHCARE_EXPENSES",
        "HEALTHCARE_COVERAGE",
    ],
    "conditions": ["START", "STOP", "PATIENT", "ENCOUNTER", "CODE", "DESCRIPTION"],
    "medications": [
        "START",
        "STOP",
        "PATIENT",
        "PAYER",
        "ENCOUNTER",
        "CODE",
        "DESCRIPTION",
        "BASE_COST",
        "PAYER_COVERAGE",
        "DISPENSES",
        "TOTALCOST",
        "REASONCODE",
        "REASONDESCRIPTION",
    ],
    "observations": ["DATE", "PATIENT", "ENCOUNTER", "CODE", "DESCRIPTION", "VALUE", "UNITS", "TYPE"],
}

# Different spellings of the same unit, in any mix of capitals. The number does not change.
UNIT_SYNONYMS = {"percent": "%", "[iU]/L": "U/L", "K/uL": "10*3/uL", "ng/dl": "ng/dL", "null": None}

# Labels that are wrong in this data source. The value decides, row by row: a label is only replaced when
# the number makes sense in the real unit and cannot be right in the labelled one. Correct rows of the same
# test are left alone (about 1,800 total protein rows really are in g/dL).
# (LOINC code, label in file, real unit, lowest value, highest value)
UNIT_LABEL_FIXES = [
    # 2.0-3.5 is a normal globulin in g/dL; in g/L it would be about ten times too low to be alive.
    ("10834-0", "g/L", "g/dL", 0, 10),
    # 60-80 is a normal total protein in g/L; 60-80 g/dL is physically impossible.
    ("2885-2", "g/dL", "g/L", 20, 200),
    # LOINC 33914-3 is defined per 1.73 m2 of body surface, so the short label is incomplete.
    ("33914-3", "mL/min", "mL/min/{1.73_m2}", 0, 1000),
]

# (LOINC code, from unit, to unit, multiply by, then add)
UNIT_CONVERSIONS = [
    ("4548-4", "mmol/mol", "%", 0.09148, 2.152),  # HbA1c, IFCC to NGSP master equation
    ("10834-0", "g/L", "g/dL", 0.1, 0),
    ("2885-2", "g/L", "g/dL", 0.1, 0),
    ("2339-0", "mmol/L", "mg/dL", 18.0182, 0),  # glucose, blood
    ("2345-7", "mmol/L", "mg/dL", 18.0182, 0),  # glucose, serum
    ("2160-0", "umol/L", "mg/dL", 0.011312, 0),  # creatinine, serum
    ("38483-4", "umol/L", "mg/dL", 0.011312, 0),  # creatinine, blood
]

# Values outside these limits cannot be real, whatever the patient's health. Deliberately wide:
# unusual results must survive, only impossible ones are rejected.
LAB_LIMITS = {
    "4548-4": (2, 25),  # HbA1c, %
    "8480-6": (20, 350),  # systolic blood pressure, mm[Hg]
    "8462-4": (10, 250),  # diastolic blood pressure, mm[Hg]
    "8302-2": (20, 280),  # height, cm
    "29463-7": (0.2, 700),  # weight, kg
    "8867-4": (10, 400),  # heart rate, /min
    "8310-5": (20, 46),  # body temperature, Cel
    "10834-0": (0.1, 20),  # globulin, g/dL
    "2885-2": (0.5, 20),  # total protein, g/dL
}

# Longer text (ECG pictures and waveforms) cannot be screened for names, so it is withheld.
MAX_TEXT_LENGTH = 200

# Ages from 90 up are stored as 90: very old patients are few enough to recognise.
MAX_AGE = 90

# Counts below this are refused.
MIN_COUNT = 10

# The API remembers this many different groups, then refuses new ones: forgetting old answers would be unsafe.
MAX_REMEMBERED = 1000

# Every reason a row can be rejected, so that the report also shows the checks that found nothing.
_EVENT_REJECTIONS = [
    "malformed_row",
    "repeated_row",
    "missing_patient_id",
    "unknown_patient",
    "missing_code",
    "bad_date",
    "date_before_birth",
    "date_in_future",
]
REJECTIONS = {
    "patients": ["malformed_row", "repeated_row", "missing_patient_id", "conflicting_patient_id"],
    "conditions": _EVENT_REJECTIONS,
    "medications": _EVENT_REJECTIONS,
    "observations": _EVENT_REJECTIONS
    + ["blank_value", "not_a_number", "missing_unit", "unconvertible_unit", "impossible_value"],
}

# Why each rule exists. The key is the rule name used in the reports.
WHY = {
    "malformed_row": "wrong number of columns, so values cannot be trusted to be in the right place",
    "repeated_row": "every field equals an earlier row, so it is the same record exported twice",
    "missing_patient_id": "the record cannot be tied to anyone",
    "conflicting_patient_id": "ID already used by a patient with other details; the first one is kept",
    "unknown_patient": "PATIENT is not in patients.csv, so age and identity are unknown",
    "missing_code": "without a code the record cannot be queried",
    "bad_date": "blank, wrongly formatted or not on the calendar",
    "date_before_birth": "the event is dated before the patient was born",
    "date_in_future": "the event is dated after the day the pipeline ran",
    "blank_value": "a result without a value says nothing",
    "not_a_number": "a numeric test must hold a finite number",
    "missing_unit": "a number without a unit could be on any scale; we do not guess",
    "unconvertible_unit": "the unit differs from the standard one and no conversion is known",
    "impossible_value": "outside the limits of what a living person can have",
    "timestamp_to_date": "dates kept exactly as written, time of day dropped, no time zone shift",
    "bad_birth_date_blanked": "patient kept, but age is unknown so age filters exclude them",
    "bad_death_date_blanked": "patient kept, unusable or before-birth death date removed",
    "bad_stop_blanked": "STOP is unusable or earlier than START; START is still good, so the row stays",
    "unit_spelling": "same unit written differently; the number is unchanged",
    "unit_label_fixed": "the value shows the label is wrong, or the label is incomplete (eGFR); see rules.py",
    "unit_converted": "number converted to the standard unit of that test",
    "one_description_per_code": "the most common wording is used for every row with that code; the code decides",
    "generic_drug_name": "brand, strength and form removed; the RxNorm code still identifies the product",
    "text_withheld": f"text over {MAX_TEXT_LENGTH} characters cannot be screened for names",
    "name_in_text_withheld": "the text mentions a patient's name, address or ID number; the event stays, the text goes",
    "date_in_text_withheld": "the text holds a calendar date, which would undo date shifting; only the text is removed",
    "blank_stop_kept": "still ongoing, or the end was not recorded; a blank is more honest than a guess",
    "blank_unit_kept": "a text result has no unit",
    "blank_drug_name_kept": "the code and dates are still good, but searches by drug cannot find the row",
    "blank_encounter_kept": "a yearly summary score has no visit; nothing is missing",
    "same_time_other_value_kept": "same patient, test and time but another value; no way to tell which is right",
    "after_death_kept": "death certificates and late results are real, so the row stays",
}
