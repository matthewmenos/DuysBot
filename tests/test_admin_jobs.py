import asyncio

import admin_jobs
import database


def test_broadcast_retries_rate_limited_delivery_and_reports_failures(monkeypatch):
    attempts = {}
    sent = []
    audits = []

    class RateLimited(Exception):
        retry_after = 0

    class FakeBot:
        async def send_message(self, chat_id, text):
            attempts[chat_id] = attempts.get(chat_id, 0) + 1
            if chat_id == 42 and attempts[chat_id] == 1:
                raise RateLimited()
            if chat_id == 43:
                raise RuntimeError("user blocked the bot")
            sent.append((chat_id, text))

    monkeypatch.setattr(database, "list_admin_broadcast_user_ids", lambda: [42, 43])
    monkeypatch.setattr(
        database,
        "write_admin_audit",
        lambda *args: audits.append(args),
    )

    class FakeApplication:
        bot = FakeBot()

    result = asyncio.run(admin_jobs._broadcast(
        FakeApplication(),
        {
            "payload": {"message": "Service update"},
            "requested_by": 7,
        },
    ))

    assert attempts == {42: 2, 43: 1}
    assert sent == [(42, "Service update")]
    assert result == {"total": 2, "sent": 1, "failed": 1}
    assert audits[0][1:] == ("admin_broadcast_completed", result)
