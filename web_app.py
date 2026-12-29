"""
web_app.py - Flask web application for DUYS Bot dashboard and chart API.
Routes:
  GET  /                  - Home page
  GET  /features           - Feature overview
  GET  /arbitrage           - Arbitrage scanner details
  GET  /exchanges           - Supported exchanges and credential guidance
  GET  /pricing             - Subscription plans
  GET  /privacy-policy      - Privacy policy
  GET  /terms-of-operation  - Terms of operation
  GET  /dashboard/<token>  - Personal analytics dashboard (24h token)
  GET  /api/analytics/<token> - JSON analytics data for dashboard charts
  GET  /admin/login        - Telegram admin sign-in
  GET  /admin              - Redirect to the protected admin overview page
  GET  /admin/<page>        - Independent protected admin pages
  /admin/api/*             - Protected admin data and operations
  GET  /health             - JSON health check
"""

import os
import json
import hashlib
import hmac
import math
import logging
import mimetypes
import re
import secrets
import time
import threading
from datetime import datetime, timedelta
from functools import wraps
from urllib.parse import urlsplit
from flask import (
    Flask, jsonify, abort, redirect, render_template, render_template_string,
    request, session, url_for,
)

logger = logging.getLogger(__name__)
mimetypes.add_type("font/otf", ".otf")
app = Flask(__name__, static_folder="static")
app.secret_key = os.getenv("FLASK_SECRET_KEY") or None
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Strict",
    SESSION_COOKIE_SECURE=True,
    PERMANENT_SESSION_LIFETIME=timedelta(hours=8),
    MAX_CONTENT_LENGTH=16 * 1024,
)

ADMIN_LOGIN_MAX_AGE_SECONDS = 300
ADMIN_LOGIN_FUTURE_SKEW_SECONDS = 30
_ADMIN_TX_HASH_RE = re.compile(r"^[A-Za-z0-9:_-]{1,160}$")

@app.context_processor
def inject_current_year():
    return {"current_year": datetime.now().year}


@app.after_request
def protect_admin_responses(response):
    if request.path == "/admin" or request.path.startswith("/admin/"):
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
    return response


PUBLIC_PAGES = {
    "features": ("features.html", "Features"),
    "arbitrage": ("arbitrage.html", "Arbitrage"),
    "exchanges": ("exchanges.html", "Exchanges"),
    "pricing": ("pricing.html", "Pricing"),
    "privacy-policy": ("privacy-policy.html", "Privacy policy"),
    "terms-of-operation": ("terms-of-operation.html", "Terms of operation"),
}

ADMIN_PAGES = {
    "overview": ("admin_dashboard.html", "Overview"),
    "users": ("admin_users.html", "Users"),
    "payments": ("admin_payments.html", "Payments"),
    "revenue": ("admin_revenue.html", "Revenue"),
    "trading": ("admin_trading.html", "Trading"),
    "risk": ("admin_risk.html", "Risk overview"),
    "exchanges": ("admin_exchanges.html", "Exchange health"),
    "support": ("admin_support.html", "Support inbox"),
    "alerts": ("admin_alerts.html", "Alerts"),
    "system": ("admin_system.html", "System health"),
    "audit": ("admin_audit.html", "Audit log"),
    "broadcast": ("admin_broadcast.html", "Broadcast"),
}

# ── Simple in-process rate limiter ───────────────────────────────────────────
# Tracks (ip, endpoint) → list of timestamps within the window.
_rate_store: dict = {}
_rate_lock = threading.Lock()
RATE_LIMIT_MAX   = 60   # requests
RATE_LIMIT_WINDOW = 60  # seconds


def _check_rate_limit(key: str, max_requests: int = RATE_LIMIT_MAX) -> bool:
    """Return True if the request is allowed, False if rate-limited."""
    now = time.time()
    with _rate_lock:
        hits = _rate_store.get(key, [])
        hits = [t for t in hits if now - t < RATE_LIMIT_WINDOW]
        if len(hits) >= max_requests:
            _rate_store[key] = hits
            return False
        hits.append(now)
        _rate_store[key] = hits
        return True


def _admin_auth_config() -> tuple[dict, str | None]:
    from config import (
        ADMIN_IDS, ADMIN_READ_ONLY_IDS, BOT_TOKEN, BOT_USERNAME, FLASK_SECRET_KEY,
    )

    secret_key = app.secret_key or FLASK_SECRET_KEY
    if secret_key:
        app.secret_key = secret_key
    if (
        not re.fullmatch(r"[A-Za-z0-9_]{5,32}", BOT_USERNAME)
        or not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]{20,}", BOT_TOKEN)
    ):
        return {}, "Configure BOT_USERNAME and BOT_TOKEN to enable Telegram admin sign-in."
    if not ADMIN_IDS:
        return {}, "Configure at least one Telegram ID in ADMIN_IDS."
    if not secret_key or len(secret_key) < 32:
        return {}, "Configure FLASK_SECRET_KEY with at least 32 characters."
    return {
        "admin_ids": set(ADMIN_IDS) | set(ADMIN_READ_ONLY_IDS),
        "operator_ids": set(ADMIN_IDS),
        "bot_token": BOT_TOKEN,
        "bot_username": BOT_USERNAME,
    }, None


def _verify_telegram_login(payload: dict, auth_config: dict) -> int | None:
    if not isinstance(payload, dict) or len(payload) > 20:
        return None
    if any(not isinstance(key, str) or not re.fullmatch(r"[a-z_]+", key) for key in payload):
        return None
    if any(not isinstance(value, (str, int)) for value in payload.values()):
        return None

    supplied_hash = str(payload.get("hash", "")).lower()
    if not re.fullmatch(r"[0-9a-f]{64}", supplied_hash):
        return None
    try:
        auth_date = int(payload["auth_date"])
        telegram_id = int(payload["id"])
    except (KeyError, TypeError, ValueError):
        return None
    now = int(time.time())
    if (
        telegram_id <= 0
        or auth_date < now - ADMIN_LOGIN_MAX_AGE_SECONDS
        or auth_date > now + ADMIN_LOGIN_FUTURE_SKEW_SECONDS
    ):
        return None

    check_string = "\n".join(
        f"{key}={value}"
        for key, value in sorted(payload.items())
        if key != "hash"
    )
    secret_key = hashlib.sha256(auth_config["bot_token"].encode("utf-8")).digest()
    expected_hash = hmac.new(
        secret_key, check_string.encode("utf-8"), hashlib.sha256
    ).hexdigest()
    if not hmac.compare_digest(expected_hash, supplied_hash):
        return None
    if telegram_id not in auth_config["admin_ids"]:
        return None
    return telegram_id


def _same_origin_request() -> bool:
    origin = request.headers.get("Origin", "")
    if not origin:
        return False
    try:
        parsed = urlsplit(origin)
    except ValueError:
        return False
    return parsed.scheme in {"http", "https"} and parsed.netloc.lower() == request.host.lower()


def _admin_authenticated() -> bool:
    auth_config, error = _admin_auth_config()
    if error:
        return False
    try:
        admin_id = int(session.get("admin_id", 0))
    except (TypeError, ValueError):
        return False
    return admin_id in auth_config["admin_ids"]


def _admin_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        _, config_error = _admin_auth_config()
        if config_error:
            if request.path.startswith("/admin/api/"):
                return jsonify({"error": config_error}), 503
            return render_template("admin_login.html", setup_error=config_error), 503
        if not _admin_authenticated():
            if request.path.startswith("/admin/api/"):
                return jsonify({"error": "Admin authentication required."}), 401
            return redirect(url_for("admin_login"))
        return view(*args, **kwargs)
    return wrapped


def _admin_operator_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        auth_config, config_error = _admin_auth_config()
        if config_error:
            return jsonify({"error": config_error}), 503
        try:
            admin_id = int(session.get("admin_id", 0))
        except (TypeError, ValueError):
            admin_id = 0
        if admin_id not in auth_config["operator_ids"]:
            return jsonify({"error": "This action requires operator access."}), 403
        return view(*args, **kwargs)
    return wrapped


def _csrf_valid() -> bool:
    token = request.headers.get("X-CSRF-Token", "") or request.form.get("csrf", "")
    expected = session.get("csrf_token", "")
    return bool(token and expected and hmac.compare_digest(token, expected))


def _csrf_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not _csrf_valid():
            return jsonify({"error": "Invalid or missing CSRF token."}), 403
        return view(*args, **kwargs)
    return wrapped


def _safe_audit_value(value):
    if isinstance(value, dict):
        redacted = {}
        sensitive = (
            "key", "secret", "token", "password", "pass", "authorization", "credential",
        )
        for key, item in value.items():
            normalized = str(key).lower()
            if any(part in normalized for part in sensitive):
                redacted[str(key)] = "[redacted]"
            else:
                redacted[str(key)] = _safe_audit_value(item)
        return redacted
    if isinstance(value, list):
        return [_safe_audit_value(item) for item in value[:100]]
    if isinstance(value, str):
        return value[:1000]
    return value


# ── Health ────────────────────────────────────────────────────────────────────

@app.route("/health")
def health():
    from metrics import snapshot
    return jsonify({
        "status": "ok",
        "ts": datetime.utcnow().isoformat(),
        "metrics": snapshot(),
    })


# ── Landing page ──────────────────────────────────────────────────────────────

@app.route("/")
def index():
    return render_template("index.html", current_page="home", page_title="Home")


@app.route("/<page>")
def public_page(page: str):
    page_data = PUBLIC_PAGES.get(page)
    if page_data is None:
        abort(404)
    template, title = page_data
    return render_template(
        template,
        current_page=page,
        page_title=title,
    )


# ── Web admin authentication and operations ──────────────────────────────────

@app.route("/admin/login")
def admin_login():
    auth_config, config_error = _admin_auth_config()
    if config_error:
        return render_template("admin_login.html", setup_error=config_error), 503
    if _admin_authenticated():
        return redirect(url_for("admin_dashboard"))
    return render_template(
        "admin_login.html",
        setup_error=None,
        bot_username=auth_config["bot_username"],
    )


@app.route("/admin/auth/telegram", methods=["POST"])
def admin_telegram_auth():
    auth_config, config_error = _admin_auth_config()
    if config_error:
        return jsonify({"error": config_error}), 503
    ip = request.remote_addr or "unknown"
    if not _check_rate_limit(f"{ip}:admin-login", max_requests=10):
        return jsonify({"error": "Too many sign-in attempts. Try again shortly."}), 429
    if not _same_origin_request():
        return jsonify({"error": "Sign-in request origin was rejected."}), 403
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "Invalid Telegram sign-in payload."}), 400
    admin_id = _verify_telegram_login(payload, auth_config)
    if admin_id is None:
        return jsonify({"error": "Telegram account could not be verified as an administrator."}), 401

    session.clear()
    session.permanent = True
    session["admin_id"] = admin_id
    session["admin_role"] = (
        "operator" if admin_id in auth_config["operator_ids"] else "read-only"
    )
    session["csrf_token"] = secrets.token_urlsafe(32)
    return jsonify({"ok": True, "redirect": url_for("admin_dashboard")})


@app.route("/admin/logout", methods=["POST"])
@_admin_required
@_csrf_required
def admin_logout():
    session.clear()
    return redirect(url_for("admin_login"))


@app.route("/admin")
@_admin_required
def admin_dashboard():
    return redirect(url_for("admin_page", page="overview"))


@app.route("/admin/<page>")
@_admin_required
def admin_page(page: str):
    page_data = ADMIN_PAGES.get(page)
    if page_data is None:
        abort(404)
    template, title = page_data
    return render_template(
        template,
        admin_id=session["admin_id"],
        admin_role=session.get("admin_role", "operator"),
        csrf_token=session["csrf_token"],
        active_page=page,
        page_title=title,
        admin_pages={slug: data[1] for slug, data in ADMIN_PAGES.items()},
    )


@app.route("/admin/api/overview")
@_admin_required
def admin_api_overview():
    from config import GLOBAL_TRADING_ENABLED
    from database import get_admin_overview_stats, get_global_trading_paused

    return jsonify({
        "stats": get_admin_overview_stats(),
        "global_trading_paused": get_global_trading_paused(),
        "global_trading_allowed_by_environment": bool(GLOBAL_TRADING_ENABLED),
    })


@app.route("/admin/api/users")
@_admin_required
def admin_api_users():
    from database import list_admin_users

    try:
        page = max(1, int(request.args.get("page", "1")))
        limit = min(50, max(1, int(request.args.get("limit", "25"))))
    except ValueError:
        return jsonify({"error": "Page and limit must be integers."}), 400
    result = list_admin_users(
        search=request.args.get("q", ""),
        limit=limit,
        offset=(page - 1) * limit,
    )
    return jsonify({
        **result,
        "page": page,
        "limit": limit,
        "pages": (result["total"] + limit - 1) // limit,
    })


@app.route("/admin/api/users/<int:user_id>")
@_admin_required
def admin_api_user(user_id: int):
    from database import get_admin_user_profile

    profile = get_admin_user_profile(user_id)
    if not profile:
        return jsonify({"error": "User not found."}), 404
    return jsonify(profile)


@app.route("/admin/api/users/<int:user_id>/trading", methods=["POST"])
@_admin_required
@_admin_operator_required
@_csrf_required
def admin_api_user_trading(user_id: int):
    from database import set_admin_user_trading, write_admin_audit

    payload = request.get_json(silent=True)
    if not isinstance(payload, dict) or payload.get("action") not in {"pause", "resume"}:
        return jsonify({"error": "Action must be 'pause' or 'resume'."}), 400
    enabled = payload["action"] == "resume"
    admin_id = int(session["admin_id"])
    if not set_admin_user_trading(user_id, enabled, admin_id):
        return jsonify({"error": "User not found."}), 404
    write_admin_audit(
        admin_id,
        "admin_user_trading_resumed" if enabled else "admin_user_trading_paused",
        {"admin_id": admin_id, "target_user_id": user_id, "enabled": enabled},
    )
    return jsonify({"ok": True, "trading_on": enabled})


@app.route("/admin/api/users/<int:user_id>/subscription", methods=["POST"])
@_admin_required
@_admin_operator_required
@_csrf_required
def admin_api_user_subscription(user_id: int):
    from database import extend_admin_user_subscription, write_admin_audit

    payload = request.get_json(silent=True)
    months = payload.get("months") if isinstance(payload, dict) else None
    if isinstance(months, bool) or not isinstance(months, int) or not 1 <= months <= 12:
        return jsonify({"error": "Months must be an integer from 1 to 12."}), 400
    try:
        expiry = extend_admin_user_subscription(user_id, months)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 409
    if not expiry:
        return jsonify({"error": "User not found."}), 404
    admin_id = int(session["admin_id"])
    write_admin_audit(
        admin_id,
        "admin_subscription_extended",
        {"admin_id": admin_id, "target_user_id": user_id, "months": months},
    )
    return jsonify({"ok": True, "expiry": expiry})


@app.route("/admin/api/jobs/users/<int:user_id>/close", methods=["POST"])
@_admin_required
@_admin_operator_required
@_csrf_required
def admin_api_user_close(user_id: int):
    from admin_jobs import admin_job_runtime_ready, submit_admin_job
    from database import get_admin_user_profile, set_admin_user_trading, write_admin_audit

    payload = request.get_json(silent=True)
    if not isinstance(payload, dict) or payload.get("confirmation") != f"CLOSE {user_id}":
        return jsonify({"error": f"Type CLOSE {user_id} to confirm this operation."}), 400
    if not get_admin_user_profile(user_id):
        return jsonify({"error": "User not found."}), 404
    if not admin_job_runtime_ready():
        return jsonify({"error": "The Telegram admin job worker is not available."}), 503

    admin_id = int(session["admin_id"])
    set_admin_user_trading(user_id, False, admin_id)
    write_admin_audit(
        admin_id,
        "admin_user_close_requested",
        {"admin_id": admin_id, "target_user_id": user_id, "trading_paused": True},
    )
    try:
        job_id = submit_admin_job("close_user", {"user_id": user_id}, admin_id)
    except RuntimeError as exc:
        logger.exception("Could not queue admin close for user %s", user_id)
        return jsonify({"error": str(exc)}), 503
    return jsonify({"ok": True, "job_id": job_id}), 202


@app.route("/admin/api/users/<int:user_id>/exchange-test", methods=["POST"])
@_admin_required
@_admin_operator_required
@_csrf_required
def admin_api_user_exchange_test(user_id: int):
    from admin_jobs import admin_job_runtime_ready, submit_admin_job
    from database import get_admin_user_profile

    profile = get_admin_user_profile(user_id)
    if not profile:
        return jsonify({"error": "User not found."}), 404
    if not profile["user"].get("has_exchange"):
        return jsonify({"error": "This user has no saved exchange credentials."}), 409
    if not admin_job_runtime_ready():
        return jsonify({"error": "The Telegram admin job worker is not available."}), 503
    try:
        job_id = submit_admin_job(
            "exchange_test", {"user_id": user_id}, int(session["admin_id"])
        )
    except RuntimeError as exc:
        return jsonify({"error": str(exc)}), 503
    return jsonify({"ok": True, "job_id": job_id}), 202


@app.route("/admin/api/users/<int:user_id>/access", methods=["POST"])
@_admin_required
@_admin_operator_required
@_csrf_required
def admin_api_user_access(user_id: int):
    from database import (
        grant_user_lifetime, revoke_user_access, upsert_user, write_admin_audit,
    )

    if user_id <= 0:
        return jsonify({"error": "User ID must be positive."}), 400
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "Expected a JSON object."}), 400
    action = payload.get("action")
    if not isinstance(action, str):
        return jsonify({"error": "Action must be 'grant' or 'revoke'."}), 400
    admin_id = int(session["admin_id"])
    if action == "grant":
        upsert_user(user_id)
        grant_user_lifetime(user_id)
        write_admin_audit(
            admin_id,
            "admin_access_granted",
            {"admin_id": admin_id, "target_user_id": user_id, "access": "lifetime"},
        )
        return jsonify({"ok": True, "access": "lifetime"})
    if action == "revoke":
        if not revoke_user_access(user_id):
            return jsonify({"error": "User not found."}), 404
        write_admin_audit(
            admin_id,
            "admin_access_revoked",
            {"admin_id": admin_id, "target_user_id": user_id},
        )
        return jsonify({"ok": True, "access": "revoked"})
    return jsonify({"error": "Action must be 'grant' or 'revoke'."}), 400


@app.route("/admin/api/support")
@_admin_required
def admin_api_support():
    from database import list_admin_support_messages

    status = request.args.get("status", "open")
    try:
        page = max(1, int(request.args.get("page", "1")))
        limit = min(50, max(1, int(request.args.get("limit", "25"))))
        result = list_admin_support_messages(
            status=status,
            search=request.args.get("q", ""),
            limit=limit,
            offset=(page - 1) * limit,
        )
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({
        **result,
        "page": page,
        "limit": limit,
        "pages": (result["total"] + limit - 1) // limit,
    })


@app.route("/admin/api/support/<int:ticket_id>")
@_admin_required
def admin_api_support_ticket(ticket_id: int):
    from database import get_admin_support_message

    ticket = get_admin_support_message(ticket_id)
    if not ticket:
        return jsonify({"error": "Support ticket not found."}), 404
    return jsonify(ticket)


@app.route("/admin/api/support/<int:ticket_id>/reply", methods=["POST"])
@_admin_required
@_admin_operator_required
@_csrf_required
def admin_api_support_reply(ticket_id: int):
    from admin_jobs import admin_job_runtime_ready, submit_admin_job
    from database import get_admin_support_message, write_admin_audit

    ticket = get_admin_support_message(ticket_id)
    if not ticket:
        return jsonify({"error": "Support ticket not found."}), 404
    payload = request.get_json(silent=True)
    raw_message = payload.get("message") if isinstance(payload, dict) else None
    if not isinstance(raw_message, str):
        return jsonify({"error": "Reply must be plain text."}), 400
    message = raw_message.strip()
    if (
        not message
        or len(message) > 3800
        or len(message.encode("utf-16-le")) // 2 > 3900
    ):
        return jsonify({"error": "Reply must contain 1 to 3800 characters."}), 400
    if not admin_job_runtime_ready():
        return jsonify({"error": "The Telegram admin job worker is not available."}), 503
    admin_id = int(session["admin_id"])
    write_admin_audit(
        admin_id,
        "admin_support_reply_requested",
        {"admin_id": admin_id, "ticket_id": ticket_id, "message_length": len(message)},
    )
    try:
        job_id = submit_admin_job(
            "support_reply",
            {
                "ticket_id": ticket_id,
                "user_id": int(ticket["ticket"]["user_id"]),
                "message": message,
            },
            admin_id,
        )
    except RuntimeError as exc:
        return jsonify({"error": str(exc)}), 503
    return jsonify({"ok": True, "job_id": job_id}), 202


@app.route("/admin/api/support/<int:ticket_id>/status", methods=["POST"])
@_admin_required
@_admin_operator_required
@_csrf_required
def admin_api_support_status(ticket_id: int):
    from database import set_admin_support_status, write_admin_audit

    payload = request.get_json(silent=True)
    status = payload.get("status") if isinstance(payload, dict) else None
    if status not in {"open", "closed"}:
        return jsonify({"error": "Status must be 'open' or 'closed'."}), 400
    admin_id = int(session["admin_id"])
    try:
        updated = set_admin_support_status(ticket_id, status)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    if not updated:
        return jsonify({"error": "Support ticket not found."}), 404
    write_admin_audit(
        admin_id,
        f"admin_support_ticket_{status}",
        {"admin_id": admin_id, "ticket_id": ticket_id},
    )
    return jsonify({"ok": True, "status": status})


@app.route("/admin/api/payments")
@_admin_required
def admin_api_payments():
    from database import list_admin_payments

    status = request.args.get("status", "pending")
    try:
        payments = list_admin_payments(status=status)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"payments": payments})


@app.route("/admin/api/revenue")
@_admin_required
def admin_api_revenue():
    from database import get_admin_revenue

    try:
        days = int(request.args.get("days", "30"))
        result = get_admin_revenue(days)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify(result)


@app.route("/admin/api/risk")
@_admin_required
def admin_api_risk():
    from database import get_admin_risk_overview

    return jsonify(get_admin_risk_overview())


@app.route("/admin/api/alerts")
@_admin_required
def admin_api_alerts():
    from database import list_admin_alerts

    try:
        alerts = list_admin_alerts(
            status=request.args.get("status", "open"),
            limit=int(request.args.get("limit", "100")),
        )
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"alerts": alerts})


@app.route("/admin/api/alerts/<int:alert_id>/resolve", methods=["POST"])
@_admin_required
@_admin_operator_required
@_csrf_required
def admin_api_resolve_alert(alert_id: int):
    from database import resolve_admin_alert, write_admin_audit

    admin_id = int(session["admin_id"])
    if not resolve_admin_alert(alert_id, admin_id):
        return jsonify({"error": "Open alert not found."}), 404
    write_admin_audit(
        admin_id,
        "admin_alert_resolved",
        {"admin_id": admin_id, "alert_id": alert_id},
    )
    return jsonify({"ok": True})


@app.route("/admin/api/exchanges")
@_admin_required
def admin_api_exchange_health():
    from database import list_admin_exchange_health

    try:
        limit = int(request.args.get("limit", "100"))
        return jsonify({"exchanges": list_admin_exchange_health(limit)})
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@app.route("/admin/api/scheduler")
@_admin_required
def admin_api_scheduler():
    from metrics import snapshot

    metrics = snapshot()
    counts = metrics.get("counts", {})
    return jsonify({
        "uptime_seconds": metrics.get("uptime_seconds", 0),
        "scheduler_ticks": counts.get("scheduler_ticks", 0),
        "scheduler_errors": counts.get("scheduler_errors", 0),
        "observed_durations": metrics.get("durations", {}),
    })


@app.route("/admin/api/payments/<tx_hash>/<action>", methods=["POST"])
@_admin_required
@_admin_operator_required
@_csrf_required
def admin_api_payment_action(tx_hash: str, action: str):
    from database import (
        confirm_crypto_payment, reject_crypto_payment, write_admin_audit,
    )

    if not _ADMIN_TX_HASH_RE.fullmatch(tx_hash):
        return jsonify({"error": "Invalid transaction reference."}), 400
    admin_id = int(session["admin_id"])
    if action == "confirm":
        expiry = confirm_crypto_payment(tx_hash)
        if expiry is None:
            return jsonify({"error": "Payment is missing or no longer pending."}), 409
        write_admin_audit(
            admin_id,
            "admin_crypto_payment_confirmed",
            {"admin_id": admin_id, "tx_hash": tx_hash, "expiry": expiry},
        )
        return jsonify({"ok": True, "expiry": expiry})
    if action == "reject":
        if not reject_crypto_payment(tx_hash):
            return jsonify({"error": "Payment is missing or no longer pending."}), 409
        write_admin_audit(
            admin_id,
            "admin_crypto_payment_rejected",
            {"admin_id": admin_id, "tx_hash": tx_hash},
        )
        return jsonify({"ok": True})
    return jsonify({"error": "Action must be 'confirm' or 'reject'."}), 400


@app.route("/admin/api/trading")
@_admin_required
def admin_api_trading():
    from config import GLOBAL_TRADING_ENABLED
    from database import (
        get_global_trading_paused, list_admin_open_trades, list_admin_recent_trades,
    )

    return jsonify({
        "global_trading_paused": get_global_trading_paused(),
        "global_trading_allowed_by_environment": bool(GLOBAL_TRADING_ENABLED),
        "open_trades": list_admin_open_trades(),
        "recent_trades": list_admin_recent_trades(),
    })


@app.route("/admin/api/global-trading", methods=["POST"])
@_admin_required
@_admin_operator_required
@_csrf_required
def admin_api_global_trading():
    from config import GLOBAL_TRADING_ENABLED
    from database import (
        get_global_trading_paused, set_global_trading_paused, write_admin_audit,
    )

    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "Expected a JSON object."}), 400
    action = payload.get("action")
    if not isinstance(action, str) or action not in {"pause", "resume"}:
        return jsonify({"error": "Action must be 'pause' or 'resume'."}), 400
    if action == "resume" and not GLOBAL_TRADING_ENABLED:
        return jsonify({
            "error": "Global trading remains disabled by GLOBAL_TRADING_ENABLED."
        }), 409

    paused = action == "pause"
    set_global_trading_paused(paused)
    admin_id = int(session["admin_id"])
    write_admin_audit(
        admin_id,
        "admin_global_trading_paused" if paused else "admin_global_trading_resumed",
        {"admin_id": admin_id, "paused": paused},
    )
    return jsonify({"ok": True, "global_trading_paused": get_global_trading_paused()})


@app.route("/admin/api/system")
@_admin_required
def admin_api_system():
    from backup import get_backup_list
    from metrics import snapshot

    return jsonify({"metrics": snapshot(), "backups": get_backup_list()})


@app.route("/admin/api/audit")
@_admin_required
def admin_api_audit():
    from database import list_admin_audit_events

    user_id = request.args.get("user_id")
    if user_id:
        try:
            user_id = int(user_id)
        except ValueError:
            return jsonify({"error": "User ID must be an integer."}), 400
    event_type = request.args.get("event", "").strip()
    if len(event_type) > 100:
        return jsonify({"error": "Event filter is too long."}), 400
    entries = []
    for row in list_admin_audit_events(user_id=user_id, event_type=event_type):
        item = dict(row)
        details = item.get("details")
        if isinstance(details, str):
            try:
                details = json.loads(details)
            except json.JSONDecodeError:
                details = {"unparsed": "[non-JSON audit details redacted]"}
        item["details"] = _safe_audit_value(details)
        entries.append(item)
    return jsonify({"entries": entries})


@app.route("/admin/api/jobs/broadcast", methods=["POST"])
@_admin_required
@_admin_operator_required
@_csrf_required
def admin_api_broadcast():
    from admin_jobs import admin_job_runtime_ready, submit_admin_job
    from database import write_admin_audit

    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "Expected a JSON object."}), 400
    raw_message = payload.get("message", "")
    if payload.get("confirmed") is not True:
        return jsonify({"error": "Confirm the broadcast before submitting it."}), 400
    if not isinstance(raw_message, str):
        return jsonify({"error": "Message must be plain text."}), 400
    message = raw_message.strip()
    if not message or len(message) > 4096:
        return jsonify({"error": "Message must contain 1 to 4096 characters."}), 400
    if not admin_job_runtime_ready():
        return jsonify({"error": "The Telegram admin job worker is not available."}), 503
    admin_id = int(session["admin_id"])
    write_admin_audit(
        admin_id,
        "admin_broadcast_requested",
        {"admin_id": admin_id, "message_length": len(message)},
    )
    try:
        job_id = submit_admin_job("broadcast", {"message": message}, admin_id)
    except RuntimeError as exc:
        return jsonify({"error": str(exc)}), 503
    return jsonify({"ok": True, "job_id": job_id}), 202


@app.route("/admin/api/jobs/close-all", methods=["POST"])
@_admin_required
@_admin_operator_required
@_csrf_required
def admin_api_close_all():
    from admin_jobs import admin_job_runtime_ready, submit_admin_job
    from database import set_global_trading_paused, write_admin_audit

    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "Expected a JSON object."}), 400
    if payload.get("confirmation") != "CLOSE ALL":
        return jsonify({"error": "Type CLOSE ALL to confirm this operation."}), 400
    if not admin_job_runtime_ready():
        return jsonify({"error": "The Telegram admin job worker is not available."}), 503

    admin_id = int(session["admin_id"])
    set_global_trading_paused(True)
    write_admin_audit(
        admin_id,
        "admin_global_close_requested",
        {"admin_id": admin_id, "global_trading_paused": True},
    )
    try:
        job_id = submit_admin_job("close_all", {}, admin_id)
    except RuntimeError:
        logger.exception("Could not queue admin global close")
        return jsonify({
            "error": "The close operation could not be queued. Global trading remains paused."
        }), 503
    return jsonify({"ok": True, "job_id": job_id}), 202


@app.route("/admin/api/jobs/<job_id>")
@_admin_required
def admin_api_job(job_id: str):
    from admin_jobs import get_admin_job

    job = get_admin_job(job_id)
    if not job:
        return jsonify({"error": "Admin job not found or expired."}), 404
    return jsonify(job)


# ── Analytics JSON API ─────────────────────────────────────────────────────────

@app.route("/api/analytics/<token>")
def api_analytics(token: str):
    from database import get_webdash_token_user, get_full_trade_history, get_open_trades
    from analytics import compute_analytics

    ip = request.remote_addr or "unknown"
    if not _check_rate_limit(f"{ip}:analytics"):
        abort(429)

    user_info = get_webdash_token_user(token)
    if not user_info:
        abort(403)

    uid    = user_info["user_id"]
    trades = get_full_trade_history(uid, days=90)
    result = compute_analytics(trades, 90)

    open_t = [dict(t) for t in get_open_trades(uid)]

    return jsonify({
        "total_trades":    result.total_trades,
        "wins":            result.wins,
        "losses":          result.losses,
        "win_rate":        result.win_rate_pct,
        "total_pnl":       result.total_pnl_usdt,
        "total_pnl_pct":   result.total_pnl_pct,
        "sharpe":          result.sharpe_ratio if not math.isnan(result.sharpe_ratio) else None,
        "max_drawdown":    result.max_drawdown_pct,
        "profit_factor":   result.profit_factor if result.profit_factor != float("inf") else None,
        "avg_duration_hrs":result.avg_trade_duration_hrs,
        "best_symbol":     result.best_symbol,
        "worst_symbol":    result.worst_symbol,
        "equity_curve":    result.equity_curve,
        "monthly":         result.monthly_breakdown,
        "open_positions":  open_t,
        "recent_trades":   trades[-20:],
    })


# ── Dashboard HTML ─────────────────────────────────────────────────────────────

DASHBOARD_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>DUYS Bot — Dashboard</title>
<script src="https://cdnjs.cloudflare.com/ajax/libs/Chart.js/4.4.0/chart.umd.min.js"></script>
<style>
:root{--bg:#04060f;--panel:#0b0f1e;--border:#141c32;--accent:#4fffb0;--text:#dce6f0;--muted:#4a5878;--red:#ff4f6d}
*{box-sizing:border-box;margin:0;padding:0}
body{font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;background:var(--bg);color:var(--text);padding:1.5rem}
h1{font-size:1.4rem;margin-bottom:1.5rem;color:var(--accent)}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:1rem;margin-bottom:2rem}
.card{background:var(--panel);border:1px solid var(--border);border-radius:12px;padding:1.2rem}
.card-label{font-size:.72rem;color:var(--muted);text-transform:uppercase;letter-spacing:.08em;margin-bottom:.4rem}
.card-val{font-size:1.6rem;font-weight:600}
.pos{color:var(--accent)}.neg{color:var(--red)}
.chart-wrap{background:var(--panel);border:1px solid var(--border);border-radius:12px;padding:1.5rem;margin-bottom:1.5rem}
.chart-wrap h3{font-size:.9rem;color:var(--muted);margin-bottom:1rem;text-transform:uppercase;letter-spacing:.06em}
table{width:100%;border-collapse:collapse;font-size:.82rem}
th{text-align:left;color:var(--muted);padding:.5rem;border-bottom:1px solid var(--border)}
td{padding:.5rem;border-bottom:1px solid rgba(20,28,50,.6)}
.expired-msg{text-align:center;padding:4rem;font-size:1.1rem;color:var(--muted)}
.loading{text-align:center;padding:4rem;color:var(--muted)}
canvas{max-height:260px}
</style>
</head>
<body>
<h1>⚡ DUYS Bot Dashboard</h1>
<div id="root"><div class="loading">Loading your data…</div></div>
<script>
const TOKEN = {{ token|tojson }};
async function load() {
  const r = await fetch("/api/analytics/" + TOKEN);
  if (r.status === 403) {
    document.getElementById("root").innerHTML =
      '<div class="expired-msg">🔒 Link expired — generate a new one with /webdash in Telegram.</div>';
    return;
  }
  const d = await r.json();
  render(d);
}

function fmt(n, digits=2) {
  if (n == null) return "N/A";
  return (n >= 0 ? "+" : "") + Number(n).toFixed(digits);
}

function render(d) {
  const pnlClass = d.total_pnl >= 0 ? "pos" : "neg";
  const stats = [
    {l:"Total Trades", v: d.total_trades, c:""},
    {l:"Win Rate",     v: (d.win_rate||0).toFixed(1)+"%", c: d.win_rate>=50?"pos":"neg"},
    {l:"Total PnL",    v: fmt(d.total_pnl)+" USDT", c: pnlClass},
    {l:"Profit Factor",v: d.profit_factor!=null?Number(d.profit_factor).toFixed(2):"N/A", c:""},
    {l:"Sharpe Ratio", v: d.sharpe!=null?Number(d.sharpe).toFixed(2):"N/A", c:""},
    {l:"Max Drawdown", v: (d.max_drawdown||0).toFixed(2)+"%", c:"neg"},
  ];

  let html = '<div class="grid">' +
    stats.map(s => `<div class="card"><div class="card-label">${s.l}</div>
      <div class="card-val ${s.c}">${s.v}</div></div>`).join("") +
    "</div>";

  // Equity curve
  if (d.equity_curve && d.equity_curve.length) {
    html += `<div class="chart-wrap"><h3>Weekly PnL</h3><canvas id="eq"></canvas></div>`;
  }

  // Win/loss pie
  html += `<div class="chart-wrap" style="max-width:300px">
    <h3>Win / Loss</h3><canvas id="pie"></canvas></div>`;

  // Open positions
  if (d.open_positions && d.open_positions.length) {
    html += `<div class="chart-wrap"><h3>Open Positions</h3><table>
      <tr><th>Symbol</th><th>Side</th><th>Entry</th><th>Amount</th><th>Exchange</th></tr>` +
      d.open_positions.map(p =>
        `<tr><td>${p.symbol}</td><td>${p.side}</td>
         <td>$${Number(p.entry_price).toFixed(4)}</td>
         <td>$${Number(p.amount).toFixed(2)}</td>
         <td>${p.exchange||"-"}</td></tr>`
      ).join("") + "</table></div>";
  }

  // Recent trades
  if (d.recent_trades && d.recent_trades.length) {
    html += `<div class="chart-wrap"><h3>Recent Trades</h3><table>
      <tr><th>Symbol</th><th>Entry</th><th>Exit</th><th>PnL</th><th>Closed</th></tr>` +
      d.recent_trades.slice(-15).reverse().map(t => {
        const pnl = Number(t.pnl||0);
        const cls = pnl >= 0 ? "pos" : "neg";
        return `<tr><td>${t.symbol}</td>
          <td>$${Number(t.entry_price).toFixed(4)}</td>
          <td>${t.exit_price ? "$"+Number(t.exit_price).toFixed(4) : "-"}</td>
          <td class="${cls}">${pnl>=0?"+":""}${pnl.toFixed(4)}</td>
          <td>${(t.closed_at||"").substring(0,16)}</td></tr>`;
      }).join("") + "</table></div>";
  }

  document.getElementById("root").innerHTML = html;

  // Chart.js charts
  const chartOpts = {
    plugins:{legend:{labels:{color:"#dce6f0"}}},
    scales:{x:{ticks:{color:"#4a5878"},grid:{color:"#141c32"}},
            y:{ticks:{color:"#4a5878"},grid:{color:"#141c32"}}}
  };

  if (d.equity_curve && d.equity_curve.length) {
    new Chart(document.getElementById("eq"), {
      type: "bar",
      data: {
        labels: d.equity_curve.map(e=>e[0]),
        datasets:[{
          label:"Weekly PnL (USDT)",
          data: d.equity_curve.map(e=>e[1]),
          backgroundColor: d.equity_curve.map(e => e[1]>=0 ? "#4fffb0" : "#ff4f6d"),
        }]
      },
      options: chartOpts,
    });
  }

  new Chart(document.getElementById("pie"), {
    type:"doughnut",
    data:{
      labels:["Wins","Losses"],
      datasets:[{data:[d.wins,d.losses],backgroundColor:["#4fffb0","#ff4f6d"]}]
    },
    options:{plugins:{legend:{labels:{color:"#dce6f0"}}}}
  });
}

load();
</script>
</body>
</html>"""


@app.route("/dashboard/<token>")
def dashboard(token: str):
    from database import get_webdash_token_user
    ip = request.remote_addr or "unknown"
    if not _check_rate_limit(f"{ip}:dashboard"):
        abort(429)
    user_info = get_webdash_token_user(token)
    if not user_info:
        return render_template_string(DASHBOARD_HTML, token=token), 200
    return render_template_string(DASHBOARD_HTML, token=token)


def run_web_app(host: str = "0.0.0.0", port: int = 5000):
    app.run(host=host, port=port, debug=False, use_reloader=False)
