from __future__ import annotations

import argparse
import json

from app import create_app
from app.db import ensure_demo_data, get_db, reset_database
from app.importer import import_expense_file


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the shared expenses assignment app.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=5000)
    parser.add_argument("--reset-db", action="store_true", help="Rebuild the local SQLite database before starting.")
    parser.add_argument("--import-file", help="Import a CSV or XLSX file before starting the server.")
    parser.add_argument("--fx-usd-to-inr", default="83.00", help="Demo FX rate used for USD rows.")
    parser.add_argument("--no-server", action="store_true", help="Run setup/import work only, then exit.")
    args = parser.parse_args()

    app = create_app()
    with app.app_context():
        if args.reset_db:
            reset_database()
        else:
            ensure_demo_data()
            get_db().commit()

        db = get_db()
        admin = db.execute("SELECT id FROM users WHERE username = 'admin'").fetchone()
        group = db.execute("SELECT id FROM groups WHERE name = 'Spreetail Flat'").fetchone()

        if args.import_file:
            run_id = import_expense_file(db, group["id"], admin["id"], args.import_file, args.fx_usd_to_inr)
            summary = db.execute("SELECT summary_json FROM import_runs WHERE id = ?", (run_id,)).fetchone()
            print(f"Imported file into run {run_id}")
            print(json.dumps(json.loads(summary["summary_json"]), indent=2))

    if not args.no_server:
        app.run(host=args.host, port=args.port, debug=False)


if __name__ == "__main__":
    main()
