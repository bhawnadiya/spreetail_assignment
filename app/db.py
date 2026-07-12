from __future__ import annotations

import sqlite3
from pathlib import Path

from flask import current_app, g
from werkzeug.security import generate_password_hash


def get_db() -> sqlite3.Connection:
    if "db" not in g:
        db = sqlite3.connect(current_app.config["DATABASE"])
        db.row_factory = sqlite3.Row
        g.db = db
    return g.db


def close_db(_: object | None = None) -> None:
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db() -> None:
    db = get_db()
    schema_path = Path(current_app.root_path) / "schema.sql"
    db.executescript(schema_path.read_text(encoding="utf-8"))
    db.commit()


def ensure_demo_data() -> None:
    db = get_db()
    existing_user = db.execute("SELECT id FROM users WHERE username = ?", ("admin",)).fetchone()
    if existing_user is None:
        db.execute(
            """
            INSERT INTO users (username, display_name, password_hash)
            VALUES (?, ?, ?)
            """,
            ("admin", "Demo Admin", generate_password_hash("admin123")),
        )
        db.commit()

    admin_id = db.execute("SELECT id FROM users WHERE username = ?", ("admin",)).fetchone()["id"]
    existing_group = db.execute("SELECT id FROM groups WHERE name = ?", ("Spreetail Flat",)).fetchone()
    if existing_group is None:
        db.execute(
            """
            INSERT INTO groups (name, base_currency, created_by)
            VALUES (?, ?, ?)
            """,
            ("Spreetail Flat", "INR", admin_id),
        )
        db.commit()


def reset_database() -> None:
    init_db()
    ensure_demo_data()


def init_app(app) -> None:
    app.teardown_appcontext(close_db)

