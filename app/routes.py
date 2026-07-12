from __future__ import annotations

import json
import tempfile
from functools import wraps
from pathlib import Path

from flask import (
    Blueprint,
    flash,
    g,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename

from .balances import calculate_group_snapshot, format_money
from .db import get_db
from .importer import import_expense_file


bp = Blueprint("app", __name__)


def normalize_group_name(value: str) -> str:
    return " ".join(value.split()).casefold()


def delete_group_records(db, group_id: int) -> None:
    expense_ids = [row["id"] for row in db.execute("SELECT id FROM expenses WHERE group_id = ?", (group_id,)).fetchall()]
    if expense_ids:
        placeholders = ",".join("?" for _ in expense_ids)
        db.execute(
            f"DELETE FROM expense_shares WHERE expense_id IN ({placeholders})",
            expense_ids,
        )
        db.execute(
            f"DELETE FROM expenses WHERE id IN ({placeholders})",
            expense_ids,
        )

    db.execute("DELETE FROM settlements WHERE group_id = ?", (group_id,))

    import_run_ids = [
        row["id"] for row in db.execute("SELECT id FROM import_runs WHERE group_id = ?", (group_id,)).fetchall()
    ]
    if import_run_ids:
        placeholders = ",".join("?" for _ in import_run_ids)
        db.execute(
            f"""
            UPDATE import_rows
            SET linked_expense_id = NULL, linked_settlement_id = NULL
            WHERE import_run_id IN ({placeholders})
            """,
            import_run_ids,
        )
        db.execute(
            f"DELETE FROM import_issues WHERE import_run_id IN ({placeholders})",
            import_run_ids,
        )
        db.execute(
            f"DELETE FROM import_rows WHERE import_run_id IN ({placeholders})",
            import_run_ids,
        )
        db.execute(
            f"DELETE FROM import_runs WHERE id IN ({placeholders})",
            import_run_ids,
        )

    db.execute("DELETE FROM group_memberships WHERE group_id = ?", (group_id,))
    db.execute("DELETE FROM groups WHERE id = ?", (group_id,))


def login_required(view):
    @wraps(view)
    def wrapped_view(**kwargs):
        if g.user is None:
            return redirect(url_for("app.login"))
        return view(**kwargs)

    return wrapped_view


@bp.before_app_request
def load_logged_in_user() -> None:
    user_id = session.get("user_id")
    if user_id is None:
        g.user = None
    else:
        g.user = get_db().execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()


@bp.app_template_filter("money")
def money_filter(value) -> str:
    return format_money(value)


@bp.route("/register", methods=("GET", "POST"))
def register():
    if request.method == "POST":
        username = request.form["username"].strip()
        display_name = request.form["display_name"].strip()
        password = request.form["password"]
        db = get_db()

        error = None
        if not username:
            error = "Username is required."
        elif not display_name:
            error = "Display name is required."
        elif not password:
            error = "Password is required."
        elif db.execute("SELECT id FROM users WHERE username = ?", (username,)).fetchone() is not None:
            error = "That username is already taken."

        if error is None:
            db.execute(
                "INSERT INTO users (username, display_name, password_hash) VALUES (?, ?, ?)",
                (username, display_name, generate_password_hash(password)),
            )
            db.commit()
            flash("Account created. You can log in now.")
            return redirect(url_for("app.login"))

        flash(error)

    return render_template("register.html")


@bp.route("/login", methods=("GET", "POST"))
def login():
    if request.method == "POST":
        username = request.form["username"].strip()
        password = request.form["password"]
        db = get_db()
        user = db.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()

        error = None
        if user is None or not check_password_hash(user["password_hash"], password):
            error = "Incorrect username or password."

        if error is None:
            session.clear()
            session["user_id"] = user["id"]
            return redirect(url_for("app.index"))

        flash(error)

    return render_template("login.html", demo_login={"username": "admin", "password": "admin123"})


@bp.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("app.login"))


@bp.route("/", methods=("GET", "POST"))
@login_required
def index():
    db = get_db()
    if request.method == "POST":
        group_name = " ".join(request.form["group_name"].split())
        if not group_name:
            flash("Group name is required.")
        elif any(
            normalize_group_name(existing["name"]) == normalize_group_name(group_name)
            for existing in db.execute("SELECT name FROM groups").fetchall()
        ):
            flash(f"Group '{group_name}' already exists.")
        else:
            db.execute(
                "INSERT INTO groups (name, base_currency, created_by) VALUES (?, ?, ?)",
                (group_name, "INR", g.user["id"]),
            )
            db.commit()
            flash(f"Created group '{group_name}'.")
            return redirect(url_for("app.index"))

    groups = db.execute(
        """
        SELECT g.*, u.display_name AS owner_name
        FROM groups g
        JOIN users u ON u.id = g.created_by
        ORDER BY g.created_at, g.id
        """
    ).fetchall()
    return render_template("dashboard.html", groups=groups)


@bp.route("/groups/<int:group_id>")
@login_required
def group_detail(group_id: int):
    db = get_db()
    group = db.execute("SELECT * FROM groups WHERE id = ?", (group_id,)).fetchone()
    if group is None:
        flash("Group not found.")
        return redirect(url_for("app.index"))

    memberships = db.execute(
        """
        SELECT gm.*, p.display_name, p.is_guest
        FROM group_memberships gm
        JOIN people p ON p.id = gm.person_id
        WHERE gm.group_id = ?
        ORDER BY gm.starts_on, p.display_name
        """,
        (group_id,),
    ).fetchall()

    imports = db.execute(
        """
        SELECT ir.*, u.display_name AS imported_by_name
        FROM import_runs ir
        JOIN users u ON u.id = ir.imported_by
        WHERE ir.group_id = ?
        ORDER BY ir.imported_at DESC, ir.id DESC
        """,
        (group_id,),
    ).fetchall()

    recent_expenses = db.execute(
        """
        SELECT e.*, p.display_name AS payer_name
        FROM expenses e
        JOIN people p ON p.id = e.payer_person_id
        WHERE e.group_id = ?
        ORDER BY e.occurred_on DESC, e.id DESC
        LIMIT 12
        """,
        (group_id,),
    ).fetchall()

    latest_issues = db.execute(
        """
        SELECT ii.*, ir.row_number
        FROM import_issues ii
        JOIN import_rows ir ON ir.id = ii.import_row_id
        JOIN import_runs run ON run.id = ii.import_run_id
        WHERE run.group_id = ?
        ORDER BY ii.id DESC
        LIMIT 20
        """,
        (group_id,),
    ).fetchall()

    snapshot = calculate_group_snapshot(db, group_id)
    import_summaries = []
    for run in imports:
        summary = json.loads(run["summary_json"]) if run["summary_json"] else {}
        import_summaries.append({"run": run, "summary": summary})

    return render_template(
        "group_detail.html",
        group=group,
        memberships=memberships,
        import_summaries=import_summaries,
        recent_expenses=recent_expenses,
        latest_issues=latest_issues,
        snapshot=snapshot,
    )


@bp.route("/groups/<int:group_id>/delete", methods=("POST",))
@login_required
def delete_group(group_id: int):
    db = get_db()
    group = db.execute("SELECT id, name FROM groups WHERE id = ?", (group_id,)).fetchone()
    if group is None:
        flash("Group not found.")
        return redirect(url_for("app.index"))

    delete_group_records(db, group_id)
    db.commit()
    flash(f"Deleted group '{group['name']}'.")
    return redirect(url_for("app.index"))


@bp.route("/groups/<int:group_id>/memberships", methods=("POST",))
@login_required
def add_membership(group_id: int):
    db = get_db()
    display_name = request.form["display_name"].strip()
    starts_on = request.form["starts_on"].strip()
    ends_on = request.form["ends_on"].strip() or None
    if not display_name or not starts_on:
        flash("Member name and start date are required.")
        return redirect(url_for("app.group_detail", group_id=group_id))

    person = db.execute(
        "SELECT id FROM people WHERE canonical_name = ?",
        ("".join(char for char in display_name.lower() if char.isalnum()),),
    ).fetchone()
    if person is None:
        person_id = db.execute(
            "INSERT INTO people (canonical_name, display_name, is_guest) VALUES (?, ?, 0)",
            ("".join(char for char in display_name.lower() if char.isalnum()), display_name),
        ).lastrowid
    else:
        person_id = person["id"]

    db.execute(
        """
        INSERT INTO group_memberships (group_id, person_id, starts_on, ends_on, source)
        VALUES (?, ?, ?, ?, ?)
        """,
        (group_id, person_id, starts_on, ends_on, "manual"),
    )
    db.commit()
    flash(f"Added membership window for {display_name}.")
    return redirect(url_for("app.group_detail", group_id=group_id))


@bp.route("/groups/<int:group_id>/import", methods=("POST",))
@login_required
def import_group_file(group_id: int):
    db = get_db()
    source_path = request.form.get("source_path", "").strip()
    uploaded = request.files.get("upload_file")

    temp_file_path = None
    if uploaded and uploaded.filename:
        filename = secure_filename(uploaded.filename)
        temp_dir = Path(tempfile.mkdtemp(prefix="shared-expenses-"))
        temp_file_path = str(temp_dir / filename)
        uploaded.save(temp_file_path)
        source_path = temp_file_path

    if not source_path:
        flash("Provide a local file path or upload a spreadsheet to import.")
        return redirect(url_for("app.group_detail", group_id=group_id))

    try:
        fx_rate = request.form.get("fx_usd_to_inr", "83").strip() or "83"
        run_id = import_expense_file(db, group_id, g.user["id"], source_path, fx_rate)
        flash("Import completed.")
        return redirect(url_for("app.import_report", run_id=run_id))
    except Exception as exc:
        flash(f"Import failed: {exc}")
        return redirect(url_for("app.group_detail", group_id=group_id))


@bp.route("/import-runs/<int:run_id>")
@login_required
def import_report(run_id: int):
    db = get_db()
    run = db.execute(
        """
        SELECT ir.*, g.name AS group_name, u.display_name AS imported_by_name
        FROM import_runs ir
        JOIN groups g ON g.id = ir.group_id
        JOIN users u ON u.id = ir.imported_by
        WHERE ir.id = ?
        """,
        (run_id,),
    ).fetchone()
    if run is None:
        flash("Import run not found.")
        return redirect(url_for("app.index"))

    rows = db.execute(
        """
        SELECT *
        FROM import_rows
        WHERE import_run_id = ?
        ORDER BY row_number
        """,
        (run_id,),
    ).fetchall()

    row_issues = {}
    for issue in db.execute(
        """
        SELECT *
        FROM import_issues
        WHERE import_run_id = ?
        ORDER BY import_row_id, id
        """,
        (run_id,),
    ).fetchall():
        row_issues.setdefault(issue["import_row_id"], []).append(issue)

    summary = json.loads(run["summary_json"]) if run["summary_json"] else {}
    return render_template("import_report.html", run=run, rows=rows, row_issues=row_issues, summary=summary)


@bp.route("/expenses/<int:expense_id>")
@login_required
def expense_detail(expense_id: int):
    db = get_db()
    expense = db.execute(
        """
        SELECT e.*, p.display_name AS payer_name, ir.row_number, ir.raw_json, ir.normalized_json
        FROM expenses e
        JOIN people p ON p.id = e.payer_person_id
        JOIN import_rows ir ON ir.id = e.import_row_id
        WHERE e.id = ?
        """,
        (expense_id,),
    ).fetchone()
    if expense is None:
        flash("Expense not found.")
        return redirect(url_for("app.index"))

    shares = db.execute(
        """
        SELECT es.*, p.display_name
        FROM expense_shares es
        JOIN people p ON p.id = es.person_id
        WHERE es.expense_id = ?
        ORDER BY p.display_name
        """,
        (expense_id,),
    ).fetchall()

    issues = db.execute(
        """
        SELECT *
        FROM import_issues
        WHERE import_row_id = ?
        ORDER BY id
        """,
        (expense["import_row_id"],),
    ).fetchall()

    return render_template(
        "expense_detail.html",
        expense=expense,
        shares=shares,
        issues=issues,
        raw_json=json.loads(expense["raw_json"]),
        normalized_json=json.loads(expense["normalized_json"]),
    )
