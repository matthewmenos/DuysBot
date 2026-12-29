import asyncio
from types import SimpleNamespace

import database

_original_init_db = database.init_db
database.init_db = lambda: None
try:
    import handlers
finally:
    database.init_db = _original_init_db


def test_exchange_key_removal_requires_confirmation_and_can_be_cancelled():
    replies = []

    class MessageStub:
        async def reply_text(self, text, **kwargs):
            replies.append((text, kwargs))

    update = SimpleNamespace(
        effective_user=SimpleNamespace(id=42),
        effective_message=MessageStub(),
    )
    asyncio.run(handlers.revoke_credentials_cmd(update, None))

    prompt, options = replies[0]
    callbacks = {
        button.callback_data
        for row in options["reply_markup"].inline_keyboard
        for button in row
    }
    assert "Remove saved exchange keys?" in prompt
    assert callbacks == {
        "privacy_revoke_keys_confirm",
        "privacy_revoke_keys_cancel",
    }


def test_confirming_exchange_key_removal_deletes_credentials(monkeypatch):
    removed = []

    class QueryStub:
        data = "privacy_revoke_keys_confirm"
        from_user = SimpleNamespace(id=42)

        def __init__(self):
            self.edited_text = ""

        async def answer(self):
            pass

        async def edit_message_text(self, text, **kwargs):
            self.edited_text = text

    monkeypatch.setattr(
        handlers,
        "delete_exchange_credentials",
        lambda user_id: removed.append(("credentials", user_id)) or 2,
    )
    monkeypatch.setattr(
        handlers,
        "revoke_webdash_token",
        lambda user_id: removed.append(("dashboard", user_id)) or 1,
    )
    query = QueryStub()
    update = SimpleNamespace(callback_query=query)

    asyncio.run(handlers.handle_callback(update, None))

    assert removed == [("credentials", 42), ("dashboard", 42)]
    assert "Removed <b>2</b>" in query.edited_text
