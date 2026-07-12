# Scope

## Import anomaly log

The importer preserves every raw row and then applies explicit policies to build normalized expenses and settlements.

### Problems found in the provided workbook

1. Exact duplicate row
Row `6` duplicates row `5` after description normalization. Policy: exclude the later row from balances, keep the raw row in the report.

2. Conflicting duplicate with different amount
Rows `24` and `25` appear to be the same Thalassa dinner. Row `25` includes a note that the earlier entry is wrong. Policy: keep row `25`, exclude row `24`, and document both in the report.

3. Payer aliases and inconsistent casing
Rows `9`, `11`, and `27` use `priya`, `Priya S`, and `rohan `. Policy: normalize to canonical names so balances do not split across aliases.

4. Amount with too much precision
Row `10` uses `899.995`. Policy: round to two decimals using standard currency precision, resulting in `900.00`.

5. Missing payer
Row `13` has no `paid_by` value. Policy: skip it from balances and keep it in the anomaly report.

6. Settlement disguised as expense
Rows `14` and `38` are payments between people, not shared expenses. Policy: convert them into settlement records.

7. Percentages do not add up to 100
Rows `15` and `32` total `110%`. Policy: normalize the percentages proportionally and log the adjustment.

8. Negative amount
Row `26` is a refund. Policy: keep it as a negative expense so the earlier shared cost is reduced fairly.

9. Wrong year
Row `27` uses year `2014` even though the dataset is otherwise in `2026`. Policy: correct the year to `2026` and report the fix.

10. Missing currency
Row `28` omits currency. Policy: infer `INR` from context, import it, and log the inference.

11. Zero amount scratch row
Row `31` has amount `0`. Policy: skip it from balances and retain it in the report.

12. Ambiguous date note
Row `34` includes a note that the date format is messy. Policy: trust Excel's parsed date value (`2026-05-04`) and surface the ambiguity.

13. Participant outside membership window
Row `36` still includes Meera after her March move-out. Policy: remove her from the split and recompute the shares using active residents only.

14. Conflicting split metadata
Row `42` says `equal` but also includes share details. Policy: use the declared `equal` split because the provided shares are all `1` anyway.

15. Guest participants
Rows involving `Dev` and `Dev's friend Kabir` create non-resident participants. Policy: keep them in balances as guests without giving them resident membership windows.

16. USD expenses
Rows `20`, `21`, `23`, and `26` are in USD. Policy: preserve original currency and also store INR-converted base amounts using the configured FX rate.

## Database schema

The app uses SQLite with the following tables:

- `users`: login records
- `groups`: expense groups
- `people`: canonical people, including guests
- `group_memberships`: resident membership windows over time
- `import_runs`: one row per spreadsheet import
- `import_rows`: raw-to-normalized outcome for every source row
- `import_issues`: anomaly log entries linked to import rows
- `expenses`: normalized shared expenses
- `expense_shares`: per-person share allocations for each expense
- `settlements`: direct payments between people

## Out of scope in this version

- Production auth hardening
- Background jobs
- File storage persistence beyond local uploads
- Deployment from this environment
