# Decisions

## 1. Flask + SQLite instead of a heavier stack

Options considered:

- Flask + SQLite
- Django
- FastAPI + separate frontend

Chosen:

- Flask + SQLite

Why:

- Faster to ship locally
- Easy to inspect during a live code walk-through
- Enough structure for auth, templates, imports, and relational data

## 2. Preserve raw rows instead of mutating source data

Options considered:

- Rewrite bad rows during import
- Keep raw rows and store normalized records separately

Chosen:

- Keep raw rows and normalize into separate tables

Why:

- Better audit trail
- Safer for duplicate and settlement handling
- Matches Meera's request for visibility into changes

## 3. Store both original and base currency amounts

Options considered:

- Convert everything immediately and discard source currency
- Store both source and converted values

Chosen:

- Store both

Why:

- Priya explicitly asked for correct USD handling
- Trace pages stay explainable
- FX policy is visible instead of hidden

## 4. Use resident membership windows during import

Options considered:

- Trust `split_with` literally
- Adjust participants using join/leave windows

Chosen:

- Adjust participants using membership windows

Why:

- Sam's requirement depends on time-aware membership
- It fixes rows like April 2 where Meera is still listed after moving out

## 5. Convert probable paybacks into settlements

Options considered:

- Treat them as one-person expenses
- Skip them
- Convert them into settlements

Chosen:

- Convert them into settlements

Why:

- One-person "expenses" distort balances
- The data and notes clearly describe transfers, not shared consumption

## 6. Normalize broken percentages proportionally

Options considered:

- Reject rows where percentages do not sum to 100
- Dump the mismatch on the payer
- Renormalize proportionally

Chosen:

- Renormalize proportionally

Why:

- Keeps the rows usable
- Preserves intended relative weights
- Makes the policy easy to explain

## 7. Exclude suspicious duplicates from balances, but never delete them

Options considered:

- Delete duplicates
- Keep all duplicates
- Exclude likely duplicates while keeping them visible

Chosen:

- Exclude likely duplicates while keeping them visible

Why:

- Prevents balance inflation
- Retains reviewability
- Gives a defensible answer for the live walkthrough
