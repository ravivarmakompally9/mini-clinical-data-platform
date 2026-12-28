# Mini Clinical Data Platform: design, limits and AI log

**Answer: 66 patients.** 382 have type 2 diabetes; 215 of them started metformin, all aged 18 or over; 66 had an HbA1c above 5.7% on a later day. A separate script that shares no code with the pipeline also gives 66. All 143 automated tests pass. The wording matters: including exactly 5.7% gives 68, and including tests on the first metformin day gives 70.

## Design

Raw files are read as text into memory, checked, cleaned and de-identified, and only then written to one DuckDB file. Rows in must equal rows kept plus rows rejected, or the run fails, and a failed run leaves the last good file in place.

- **Rejected rows** are listed by file, row number and rule, never with the raw value, because that list is an output too. Here: 1,249 exact repeats.
- **Units.** Globulin is labelled g/L with values of 2.0 to 3.5, which are normal in g/dL. Most total protein rows have the reverse problem. Trusting the label would be wrong by ten times, so the value decides, row by row, for these two tests only. eGFR's shortened label is completed. A unit we cannot convert is rejected.
- **Kept and reported:** blank stop dates, 70 prescriptions that stop before they start (stop date blanked), 2,081 results dated after death, mostly death certificates, and 15,774 results that share a patient, test and time but differ in value.
- **Privacy.** Names, addresses and all ID numbers become keyed hashes. Each patient's dates move together by up to a year. Ages are worked out first and birth dates are left out, so shifting cannot change an answer. Text that mentions a patient or a full date, and ECG data we cannot screen, is withheld. The run stops if its final check finds a raw identifier.

## Several queries that together reveal one person

Ask for HbA1c above 5.7, then at least 5.7, and subtract: you have learned about 2 people. The brief asks for this in writing only, but our own boundary checks (66, 68) turned out to be this attack, so **our own feature** is to block it. The API remembers the groups it has answered for, and refuses a new one that contains, or sits inside, an earlier group with a gap of 1 to 9 patients. It does not catch combinations of three or more queries, and a refusal itself hints that two groups are close. For real use we would add logins, a query budget per person, a saved history, and small random noise on counts.

## Limits and what we left out

- The API forgets earlier answers when it restarts. The command line starts fresh each time, so it is for the data owner only. So is `clean.duckdb`, which has one row per event.
- The text check knows only the names in `patients.csv`, not misspellings or relatives, and misses partial dates such as "May 1960".
- A drug brand missing from our list (such as Janumet) keeps its brand name, so a search by ingredient misses it without a warning.
- For lab tests without a listed conversion, the most common unit in the folder becomes the standard.
- If a folder uses plain numbers as patient IDs, one misplaced in a code column would not be noticed: it looks like a real code.
- One source code, 5767-9, is used for both the look and the smell of urine (4,733 rows each). We keep one description per code, so both read "Appearance of Urine". The results themselves are unchanged.
- Left out: costs, marital status and city (not needed, and they help identify people), logins and hosting. We put the time into correctness.

## AI log

We used Claude Code to compare the three problems, profile the data, and write the code, tests and first draft of this page. We used Codex as a separate reviewer: it checked the answer and tests, wrote five failing tests that led to fixes, and briefed a final audit that Claude Code carried out. Claude Code also made the demo video and its script, with an ElevenLabs AI voice; the code, output and product pages shown are real, but the editor and terminal windows are drawn.

| What AI got wrong | How it was found | What changed |
|---|---|---|
| Split "MG/ML" at the slash, inventing a drug called "ml" | Reading all the drug names it produced | Strengths are removed first |
| Made patients with no birth date 90 years old, so adults | A test for blank birth dates | Unknown age stays unknown |
| Missed a name typed inside a longer comment | A second AI review of the finished code | Such text is withheld |
| Said here that unit labels were fixed for a whole test | The same review compared it with the row counts | The claim above was corrected |
| Missed "Metformin HCl", "500MG" and the unit "percent", so patients could drop out on other data | Failing tests from Codex | Handled for any drug or lab test |
| Let a birth date in a comment through, and stopped the run when a numeric ID equalled a medical code | Failing tests from Codex | Dates in text are withheld; only that ID case is excused |
| Ignored a misspelled filter such as `diagnossis` and counted all 3,539; accepted negative ages, NaN and an empty key file | Codex named these; failing tests confirmed them | All are refused with a clear message |
| Could lose many good rows after an unclosed quote, yet report one bad row | A test written during the audit | The run stops and names the line |

**Considered and rejected:** converting globulin by its label (gives impossible values); shifting birth dates and computing age afterwards (leap days can move an 18th birthday); writing raw data to the output file first (deleted rows can stay inside it).
