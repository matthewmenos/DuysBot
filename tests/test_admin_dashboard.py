import asyncio
import hashlib
import hmac
import time

import pytest

import web_app
import admin_jobs
from web_app import app


BOT_TOKEN = "123456789:abcdefghijklmnopqrstuvwxyz_1234567890"
AUTH_CONFIG = {
    "admin_ids": {12345, 67890},
    "operator_ids": {12345},
    "bot_token": BOT_TOKEN,
    "bot_username": "DuysTradingBot",
}


def signed_telegram_payload(user_id=12345, auth_date=None):
    payload = {
        "id": user_id,
        "first_name": "Admin",
        "auth_date": auth_date or int(time.time()),
    }
    data = "\n".join(f"{key}={value}" for key, value in sorted(payload.items()))
    secret_key = hashlib.sha256(BOT_TOKEN.encode()).digest()
    payload["hash"] = hmac.new(
        secret_key, data.encode(), hashlib.sha256
    ).hexdigest()
    return payload


@pytest.fixture
def admin_client(monkeypatch):
    monkeypatch.setattr(web_app, "_admin_auth_config", lambda: (AUTH_CONFIG, None))
    monkeypatch.setitem(app.config, "SECRET_KEY", "s" * 48)
    monkeypatch.setitem(app.config, "SESSION_COOKIE_SECURE", False)
    client = app.test_client()
    with client.session_transaction() as session:
        session["admin_id"] = 12345
        session["csrf_token"] = "csrf-test-token"
    return client


def test_telegram_login_verifies_hash_age_and_admin_allowlist(monkeypatch):
    monkeypatch.setattr(web_app.time, "time", lambda: 1_800_000_000)
    payload = signed_telegram_payload(auth_date=1_800_000_000)

    assert web_app._verify_telegram_login(payload, AUTH_CONFIG) == 12345

    tampered = dict(payload, first_name="Not the signed name")
    assert web_app._verify_telegram_login(tampered, AUTH_CONFIG) is None
    assert web_app._verify_telegram_login(
        signed_telegram_payload(user_id=99999, auth_date=1_800_000_000),
        AUTH_CONFIG,
    ) is None
    assert web_app._verify_telegram_login(
        signed_telegram_payload(auth_date=1_800_000_000 - 301),
        AUTH_CONFIG,
    ) is None
    assert web_app._verify_telegram_login(
        signed_telegram_payload(auth_date=1_800_000_000 + 31),
        AUTH_CONFIG,
    ) is None


def test_admin_login_requires_same_origin_and_sets_secure_session(monkeypatch):
    monkeypatch.setattr(web_app, "_admin_auth_config", lambda: (AUTH_CONFIG, None))
    monkeypatch.setitem(app.config, "SECRET_KEY", "s" * 48)
    client = app.test_client()
    payload = signed_telegram_payload()

    rejected = client.post(
        "/admin/auth/telegram",
        json=payload,
        headers={"Origin": "https://attacker.example"},
        base_url="https://localhost",
    )
    assert rejected.status_code == 403

    accepted = client.post(
        "/admin/auth/telegram",
        json=payload,
        headers={"Origin": "https://localhost"},
        base_url="https://localhost",
    )
    assert accepted.status_code == 200
    assert accepted.json["redirect"] == "/admin"
    cookie = accepted.headers["Set-Cookie"]
    assert "Secure" in cookie
    assert "HttpOnly" in cookie
    assert "SameSite=Strict" in cookie


def test_admin_routes_require_authentication(monkeypatch):
    monkeypatch.setattr(web_app, "_admin_auth_config", lambda: (AUTH_CONFIG, None))
    monkeypatch.setitem(app.config, "SECRET_KEY", "s" * 48)
    client = app.test_client()

    assert client.get("/admin").status_code == 302
    response = client.get("/admin/api/overview")
    assert response.status_code == 401
    assert response.json["error"] == "Admin authentication required."


def test_authenticated_admin_dashboard_renders_private_shell(admin_client):
    response = admin_client.get("/admin/overview")
    client_css = admin_client.get("/static/admin.css")
    client_js = admin_client.get("/static/admin.js")

    assert response.status_code == 200
    assert b"Admin control room" in response.data
    assert b"csrf-token" in response.data
    assert b"/static/admin.js" in response.data
    assert b'data-admin-page="overview"' in response.data
    assert client_css.status_code == 200
    assert client_js.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["X-Frame-Options"] == "DENY"


def test_admin_sections_are_independent_pages(admin_client):
    pages = {
        "overview": b"PLATFORM SNAPSHOT",
        "users": b"ACCOUNT MANAGEMENT",
        "payments": b"REVENUE OPERATIONS",
        "revenue": b"SUBSCRIPTION OPERATIONS",
        "trading": b"LIVE OPERATIONS",
        "risk": b"EXPOSURE MONITORING",
        "exchanges": b"CREDENTIAL CONNECTIVITY",
        "support": b"CUSTOMER CARE",
        "alerts": b"INCIDENT RESPONSE",
        "system": b"SERVICE STATUS",
        "audit": b"ACCOUNTABILITY",
        "broadcast": b"MESSAGING",
    }

    for slug, heading in pages.items():
        response = admin_client.get(f"/admin/{slug}")
        assert response.status_code == 200
        assert heading in response.data
        assert f'data-admin-page="{slug}"'.encode() in response.data


def test_admin_root_redirects_to_the_overview_page(admin_client):
    response = admin_client.get("/admin")

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/admin/overview")


def test_admin_changes_require_csrf_token(admin_client):
    response = admin_client.post(
        "/admin/api/global-trading",
        json={"action": "pause"},
    )

    assert response.status_code == 403
    assert response.json["error"] == "Invalid or missing CSRF token."


def test_read_only_admin_cannot_mutate_support_or_trading(monkeypatch):
    monkeypatch.setattr(web_app, "_admin_auth_config", lambda: (AUTH_CONFIG, None))
    monkeypatch.setitem(app.config, "SECRET_KEY", "s" * 48)
    client = app.test_client()
    with client.session_transaction() as session:
        session["admin_id"] = 67890
        session["csrf_token"] = "csrf-test-token"

    trading = client.post(
        "/admin/api/users/42/trading",
        json={"action": "pause"},
        headers={"X-CSRF-Token": "csrf-test-token"},
    )
    support = client.post(
        "/admin/api/support/1/status",
        json={"status": "closed"},
        headers={"X-CSRF-Token": "csrf-test-token"},
    )

    assert trading.status_code == 403
    assert support.status_code == 403
    assert trading.json["error"] == "This action requires operator access."


def test_support_inbox_and_alert_apis_are_protected_and_shaped(admin_client, monkeypatch):
    import database

    monkeypatch.setattr(database, "list_admin_support_messages", lambda **kwargs: {
        "total": 1,
        "tickets": [{"id": 7, "status": "open", "pending_admin_notifications": 1}],
    })
    monkeypatch.setattr(database, "list_admin_alerts", lambda **kwargs: [
        {"id": 2, "severity": "high", "status": "open"},
    ])

    inbox = admin_client.get("/admin/api/support?status=open")
    alerts = admin_client.get("/admin/api/alerts")

    assert inbox.status_code == 200
    assert inbox.json["tickets"][0]["id"] == 7
    assert alerts.status_code == 200
    assert alerts.json["alerts"][0]["severity"] == "high"


def test_support_reply_is_queued_with_ticket_and_target_user(admin_client, monkeypatch):
    import admin_jobs
    import database

    queued = {}
    monkeypatch.setattr(database, "get_admin_support_message", lambda _ticket_id: {
        "ticket": {"id": 7, "user_id": 88},
    })
    monkeypatch.setattr(database, "write_admin_audit", lambda *args: None)
    monkeypatch.setattr(admin_jobs, "admin_job_runtime_ready", lambda: True)
    monkeypatch.setattr(
        admin_jobs,
        "submit_admin_job",
        lambda action, payload, actor: queued.update(
            action=action, payload=payload, actor=actor
        ) or "job-123",
    )

    response = admin_client.post(
        "/admin/api/support/7/reply",
        json={"message": "I can help."},
        headers={"X-CSRF-Token": "csrf-test-token"},
    )

    assert response.status_code == 202
    assert response.json["job_id"] == "job-123"
    assert queued == {
        "action": "support_reply",
        "payload": {"ticket_id": 7, "user_id": 88, "message": "I can help."},
        "actor": 12345,
    }


def test_admin_profile_api_returns_only_safe_profile_shape(admin_client, monkeypatch):
    import database

    monkeypatch.setattr(database, "get_admin_user_profile", lambda user_id: {
        "user": {"user_id": user_id, "username": "sample", "has_exchange": 1},
        "settings": {"trading_on": 0},
        "trade_stats": {"total": 0, "wins": 0, "total_pnl": 0},
        "open_trades": [],
        "payments": [],
        "referrals": 0,
    })

    response = admin_client.get("/admin/api/users/99")

    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert "api_key" not in body
    assert "api_secret" not in body
    assert response.json["user"]["user_id"] == 99


def test_admin_audit_api_redacts_exchange_and_session_secrets(admin_client, monkeypatch):
    import database

    monkeypatch.setattr(database, "list_admin_audit_events", lambda **kwargs: [{
        "user_id": 12345,
        "event_type": "test",
        "created_at": "2026-01-01T00:00:00",
        "details": (
            '{"api_key":"key-value","api_secret":"secret-value",'
            '"api_pass":"pass-value","webhook_token":"token-value",'
            '"nested":{"safe":"visible"}}'
        ),
    }])

    response = admin_client.get("/admin/api/audit")

    assert response.status_code == 200
    body = response.get_data(as_text=True)
    for secret in ("key-value", "secret-value", "pass-value", "token-value"):
        assert secret not in body
    assert response.json["entries"][0]["details"]["nested"]["safe"] == "visible"


def test_global_pause_requires_csrf_and_records_admin_action(admin_client, monkeypatch):
    import config
    import database

    state = {"paused": False, "actor": None, "event": None}
    monkeypatch.setattr(config, "GLOBAL_TRADING_ENABLED", True)
    monkeypatch.setattr(
        database, "set_global_trading_paused",
        lambda value: state.update(paused=value),
    )
    monkeypatch.setattr(
        database, "get_global_trading_paused", lambda: state["paused"]
    )
    monkeypatch.setattr(
        database, "write_admin_audit",
        lambda actor, event, details: state.update(actor=actor, event=event),
    )

    response = admin_client.post(
        "/admin/api/global-trading",
        json={"action": "pause"},
        headers={"X-CSRF-Token": "csrf-test-token"},
    )

    assert response.status_code == 200
    assert response.json["global_trading_paused"] is True
    assert state == {
        "paused": True,
        "actor": 12345,
        "event": "admin_global_trading_paused",
    }


def test_platform_close_requires_typed_confirmation(admin_client):
    response = admin_client.post(
        "/admin/api/jobs/close-all",
        json={"confirmation": "close all"},
        headers={"X-CSRF-Token": "csrf-test-token"},
    )

    assert response.status_code == 400
    assert "CLOSE ALL" in response.json["error"]


def test_admin_jobs_run_on_the_bound_bot_event_loop(monkeypatch):
    async def scenario():
        completed = asyncio.Event()

        async def execute(_application, job):
            completed.set()
            return {"action": job["action"]}

        monkeypatch.setattr(admin_jobs, "_execute_job", execute)

        class FakeApplication:
            def create_task(self, coroutine, *, name=None):
                return asyncio.create_task(coroutine, name=name)

        application = FakeApplication()
        admin_jobs.configure_admin_job_runtime(application)
        try:
            assert admin_jobs.admin_job_runtime_ready()
            job_id = admin_jobs.submit_admin_job("test", {}, 12345)
            await asyncio.wait_for(completed.wait(), timeout=1)
            await asyncio.wait_for(admin_jobs._queue.join(), timeout=1)
            job = admin_jobs.get_admin_job(job_id)
            assert job["status"] == "completed"
            assert job["result"] == {"action": "test"}
        finally:
            worker_task = admin_jobs._worker_task
            worker_task.cancel()
            try:
                await worker_task
            except asyncio.CancelledError:
                pass
            admin_jobs._worker_task = None
            admin_jobs._queue = None
            admin_jobs._loop = None

    asyncio.run(scenario())
