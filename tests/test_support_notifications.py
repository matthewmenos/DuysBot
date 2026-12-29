import asyncio

import database
import admin_jobs

_original_init_db = database.init_db
database.init_db = lambda: None
try:
    import handlers
finally:
    database.init_db = _original_init_db


def test_support_notification_respects_telegram_limit_for_supplementary_text():
    text = handlers._support_notification(12, 88, "@customer", "🙂" * 4096)

    assert len(text.encode("utf-16-le")) // 2 <= 4000
    assert text.endswith("or open the admin dashboard.")
    assert "…" in text


def test_support_ticket_is_saved_and_all_admins_are_attempted(monkeypatch):
    sent = []
    delivery_results = []
    alerts = []

    class FakeBot:
        async def send_message(self, chat_id, text):
            sent.append((chat_id, text))
            if chat_id == 1001:
                raise RuntimeError("blocked")

    monkeypatch.setattr(handlers, "ADMIN_IDS", [1001])
    monkeypatch.setattr(handlers, "ADMIN_READ_ONLY_IDS", [1001, 1002])
    monkeypatch.setattr(handlers, "SUPPORT_CHANNEL_ID", "")
    monkeypatch.setattr(handlers, "save_support_message", lambda *args: 21)
    monkeypatch.setattr(
        handlers, "create_support_deliveries",
        lambda ticket_id, admins: delivery_results.append(("created", ticket_id, admins)),
    )
    monkeypatch.setattr(
        handlers, "mark_support_delivery",
        lambda ticket_id, admin_id, error=None: delivery_results.append(
            ("delivery", ticket_id, admin_id, error)
        ),
    )
    monkeypatch.setattr(
        handlers, "create_admin_alert",
        lambda *args: alerts.append(args),
    )
    monkeypatch.setattr(handlers, "resolve_admin_alert_by_key", lambda _key: True)

    async def scenario():
        await handlers._send_support_message(
            type("Context", (), {"bot": FakeBot()})(),
            88,
            "@customer",
            "Help, please",
        )

    asyncio.run(scenario())

    assert delivery_results[0] == ("created", 21, [1001, 1002])
    assert [target for target, _ in sent] == [1001, 1002, 88]
    assert any(row[:3] == ("delivery", 21, 1001) and row[3] == "blocked" for row in delivery_results)
    assert len(alerts) == 1
    assert sent[-1][1].startswith("Your support request #21 has been saved.")


def test_queued_support_reply_is_sent_then_recorded(monkeypatch):
    sent = []
    recorded = []
    audits = []

    class FakeBot:
        async def send_message(self, chat_id, text):
            sent.append((chat_id, text))

    class FakeApplication:
        bot = FakeBot()

    monkeypatch.setattr(
        database, "record_support_reply",
        lambda ticket, admin, message: recorded.append((ticket, admin, message)) or True,
    )
    monkeypatch.setattr(
        database, "write_admin_audit",
        lambda admin, event, details: audits.append((admin, event, details)),
    )

    result = asyncio.run(admin_jobs._send_support_reply(
        FakeApplication(),
        {
            "requested_by": 1001,
            "payload": {"ticket_id": 21, "user_id": 88, "message": "Follow-up"},
        },
    ))

    assert sent == [(88, "Reply from DUYS Support\n\nFollow-up")]
    assert recorded == [(21, 1001, "Follow-up")]
    assert result == {"ticket_id": 21, "delivered": True}
    assert audits[0][1] == "admin_support_reply_sent"
