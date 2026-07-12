# Shared Expenses App

This is a local Flask + SQLite implementation of the shared-expenses assignment from `Internship Assignment-V1.pdf`.

It focuses on the hard part of the prompt first: importing messy source data without editing the file by hand, surfacing anomalies, applying explicit policies, and then producing balances plus a simple "who pays whom" summary.

## What it includes

- Login flow with a seeded demo account
- Group creation and membership windows
- SQLite relational schema
- Spreadsheet import for `.xlsx` and `.csv`
- Anomaly-aware importer with an import report
- Expense trace pages showing raw row -> normalized row -> final shares
- Group balance summary and suggested settlements

## Quick start

1. Install dependencies:

```bash
python -m pip install -r requirements.txt
```

2. Reset the local database, import the provided workbook, and stop:

```bash
python run.py --reset-db --import-file "C:\Users\bhawna.raheja\Downloads\expenses_export assigbment annex.xlsx" --no-server
```

3. Start the app:

```bash
python run.py
```

4. Open `http://127.0.0.1:5000`

Demo login:

- Username: `admin`
- Password: `admin123`

## Import result from the provided workbook

Latest successful local run:

- Rows seen: `42`
- Imported expenses: `37`
- Imported settlements: `2`
- Skipped rows: `2`
- Excluded rows: `2`

The importer accepts the provided workbook directly. The assignment PDF mentions CSV import, so the app also supports `.csv` with the same column shape.

## Notes

- USD rows are converted into INR using a configurable demo FX rate. The current default is `83.00`.
- The app keeps raw import rows for audit instead of deleting suspicious records outright.
- This repo is ready to run locally. It is not deployed from this environment.
