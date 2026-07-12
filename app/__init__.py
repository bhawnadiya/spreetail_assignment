from __future__ import annotations

from pathlib import Path

from flask import Flask

from . import db


def create_app(test_config: dict | None = None) -> Flask:
    app = Flask(__name__, instance_relative_config=True)
    app.config.from_mapping(
        SECRET_KEY="dev-shared-expenses-secret",
        DATABASE=str(Path(app.instance_path) / "shared_expenses.sqlite"),
    )

    if test_config is not None:
        app.config.update(test_config)

    Path(app.instance_path).mkdir(parents=True, exist_ok=True)
    db.init_app(app)

    with app.app_context():
        database_path = Path(app.config["DATABASE"])
        if not database_path.exists():
            db.reset_database()
        else:
            try:
                db.ensure_demo_data()
                db.get_db().commit()
            except Exception:
                db.reset_database()

    from .routes import bp

    app.register_blueprint(bp)
    return app

