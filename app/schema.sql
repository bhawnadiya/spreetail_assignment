DROP TABLE IF EXISTS expense_shares;
DROP TABLE IF EXISTS settlements;
DROP TABLE IF EXISTS expenses;
DROP TABLE IF EXISTS import_issues;
DROP TABLE IF EXISTS import_rows;
DROP TABLE IF EXISTS import_runs;
DROP TABLE IF EXISTS group_memberships;
DROP TABLE IF EXISTS people;
DROP TABLE IF EXISTS groups;
DROP TABLE IF EXISTS users;

CREATE TABLE users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE,
    display_name TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE groups (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    base_currency TEXT NOT NULL DEFAULT 'INR',
    created_by INTEGER NOT NULL REFERENCES users (id),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE people (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    canonical_name TEXT NOT NULL UNIQUE,
    display_name TEXT NOT NULL,
    is_guest INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE group_memberships (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    group_id INTEGER NOT NULL REFERENCES groups (id),
    person_id INTEGER NOT NULL REFERENCES people (id),
    role TEXT NOT NULL DEFAULT 'member',
    starts_on TEXT NOT NULL,
    ends_on TEXT,
    source TEXT NOT NULL DEFAULT 'manual',
    UNIQUE(group_id, person_id, starts_on)
);

CREATE TABLE import_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    group_id INTEGER NOT NULL REFERENCES groups (id),
    imported_by INTEGER NOT NULL REFERENCES users (id),
    source_name TEXT NOT NULL,
    source_type TEXT NOT NULL,
    base_currency TEXT NOT NULL,
    fx_usd_to_inr TEXT NOT NULL,
    status TEXT NOT NULL,
    summary_json TEXT,
    imported_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE import_rows (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    import_run_id INTEGER NOT NULL REFERENCES import_runs (id),
    row_number INTEGER NOT NULL,
    record_type TEXT NOT NULL,
    status TEXT NOT NULL,
    action_taken TEXT NOT NULL,
    primary_issue_code TEXT,
    raw_json TEXT NOT NULL,
    normalized_json TEXT,
    linked_expense_id INTEGER REFERENCES expenses (id),
    linked_settlement_id INTEGER REFERENCES settlements (id)
);

CREATE TABLE import_issues (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    import_run_id INTEGER NOT NULL REFERENCES import_runs (id),
    import_row_id INTEGER NOT NULL REFERENCES import_rows (id),
    code TEXT NOT NULL,
    severity TEXT NOT NULL,
    message TEXT NOT NULL,
    proposed_action TEXT NOT NULL,
    details_json TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE expenses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    group_id INTEGER NOT NULL REFERENCES groups (id),
    import_row_id INTEGER NOT NULL REFERENCES import_rows (id),
    occurred_on TEXT NOT NULL,
    description TEXT NOT NULL,
    payer_person_id INTEGER NOT NULL REFERENCES people (id),
    original_amount TEXT NOT NULL,
    original_currency TEXT NOT NULL,
    base_amount TEXT NOT NULL,
    base_currency TEXT NOT NULL,
    split_type TEXT NOT NULL,
    notes TEXT,
    status TEXT NOT NULL DEFAULT 'active'
);

CREATE TABLE expense_shares (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    expense_id INTEGER NOT NULL REFERENCES expenses (id),
    person_id INTEGER NOT NULL REFERENCES people (id),
    share_label TEXT NOT NULL,
    share_input TEXT NOT NULL,
    share_amount TEXT NOT NULL
);

CREATE TABLE settlements (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    group_id INTEGER NOT NULL REFERENCES groups (id),
    import_row_id INTEGER NOT NULL REFERENCES import_rows (id),
    occurred_on TEXT NOT NULL,
    from_person_id INTEGER NOT NULL REFERENCES people (id),
    to_person_id INTEGER NOT NULL REFERENCES people (id),
    original_amount TEXT NOT NULL,
    original_currency TEXT NOT NULL,
    base_amount TEXT NOT NULL,
    base_currency TEXT NOT NULL,
    notes TEXT,
    status TEXT NOT NULL DEFAULT 'active'
);

CREATE INDEX idx_group_memberships_group ON group_memberships (group_id, starts_on, ends_on);
CREATE INDEX idx_import_rows_run ON import_rows (import_run_id, row_number);
CREATE INDEX idx_import_issues_run ON import_issues (import_run_id);
CREATE INDEX idx_expenses_group_date ON expenses (group_id, occurred_on);
CREATE INDEX idx_settlements_group_date ON settlements (group_id, occurred_on);
