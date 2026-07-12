# AI Usage

## Tools used

- Codex/GPT-5 for repository scaffolding, code generation, review, and iteration
- `pypdf` to extract the assignment PDF text locally

## Representative prompts / requests

- `read the pdf and make project and try to run this project with this excel file`
- Requests to inspect the workbook schema and row-level anomalies
- Requests to build a local app around importer, balances, settlements, and membership windows

## Cases where AI was wrong and how it was corrected

1. PDF extraction approach
Initial AI direction: try a crude PDF stream decode because a parser package was missing.
What was wrong: the extracted text was garbled and not reliable enough to build against.
How it was caught: the output was visibly unreadable.
What changed: installed `pypdf`, re-read the file, and used the actual assignment text.

2. Duplicate handling policy
Initial AI tendency: treat duplicate rows as simple deletions.
What was wrong: that conflicts with the requirement to keep changes reviewable.
How it was caught: re-reading Meera's request in the PDF made the policy too destructive.
What changed: raw rows are now preserved, suspicious duplicates are excluded from balances, and the import report explains why.

3. Conflict-reporting bug in the app
Initial AI implementation: the Thalassa conflict math was right, but the report trail was incomplete and the superseded-row message used the wrong identifier.
What was wrong: the UI did not clearly show why row `25` replaced row `24`.
How it was caught: local test-client checks and a direct database query after import.
What changed: added explicit conflict-resolution issues and corrected the superseded-row messaging.

## Human verification steps applied

- Read the PDF after extraction instead of trusting a partial parse
- Inspected the workbook row by row before finalizing import policies
- Re-ran the importer after fixes
- Hit the main routes with Flask's test client to verify the pages return `200`
