import os
import sqlite3
from urllib.parse import quote

os.environ.setdefault("DATABASE_URL", "postgresql://test:test@localhost/test")

import database
from web_app import app


def test_dca_status_update_is_scoped_to_the_owner(monkeypatch):
    connection = sqlite3.connect(":memory:")
    connection.execute(
        "CREATE TABLE dca_plans (id INTEGER PRIMARY KEY, user_id INTEGER, status TEXT)"
    )
    connection.executemany(
        "INSERT INTO dca_plans (id, user_id, status) VALUES (?, ?, ?)",
        [(1, 101, "active"), (2, 202, "active")],
    )
    monkeypatch.setattr(database, "get_conn", lambda: connection)

    try:
        assert database.set_dca_status(101, 1, "paused")
        assert not database.set_dca_status(101, 2, "paused")
        statuses = dict(
            connection.execute("SELECT id, status FROM dca_plans").fetchall()
        )
    finally:
        connection.close()

    assert statuses == {1: "paused", 2: "active"}


def test_invalid_dashboard_token_is_json_escaped(monkeypatch):
    monkeypatch.setattr(database, "get_webdash_token_user", lambda token: None)
    token = '<tag>&"'

    response = app.test_client().get(f"/dashboard/{quote(token, safe='')}")
    html = response.get_data(as_text=True)

    assert response.status_code == 200
    assert r'const TOKEN = "\u003ctag\u003e\u0026\"";' in html
    assert token not in html
