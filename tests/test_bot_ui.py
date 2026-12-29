import asyncio

import bot_ui
import database

_original_init_db = database.init_db
database.init_db = lambda: None
try:
    import bot_registration
    import handlers
finally:
    database.init_db = _original_init_db


def test_authorized_main_menu_uses_category_navigation(monkeypatch):
    monkeypatch.setattr(bot_ui, "ADMIN_IDS", [7])
    monkeypatch.setattr(bot_ui, "get_user", lambda _uid: {"api_key": "configured", "exchange": "bybit"})
    monkeypatch.setattr(bot_ui, "has_active_access", lambda _uid: True)
    monkeypatch.setattr(bot_ui, "get_settings", lambda _uid: {
        "trading_on": 1,
        "trade_mode": "manual",
    })
    monkeypatch.setattr(bot_ui, "get_exchange_label", lambda exchange: exchange.upper())

    text, keyboard = bot_ui._menu_content(7, "home")
    callbacks = {
        button.callback_data
        for row in keyboard.inline_keyboard
        for button in row
    }

    assert "Access: <code>Active</code>" in text
    assert callbacks.issuperset({
        "menu_trading",
        "menu_portfolio",
        "menu_tools",
        "menu_account",
        "cmd_subscribers",
        "cmd_payments",
    })


def test_trading_menu_reflects_current_trading_state(monkeypatch):
    monkeypatch.setattr(bot_ui, "ADMIN_IDS", [])
    monkeypatch.setattr(bot_ui, "get_user", lambda _uid: {"api_key": "configured", "exchange": "bybit"})
    monkeypatch.setattr(bot_ui, "has_active_access", lambda _uid: True)
    monkeypatch.setattr(bot_ui, "get_settings", lambda _uid: {
        "trading_on": 1,
        "trade_mode": "auto",
    })

    _, keyboard = bot_ui._menu_content(7, "trading")
    callbacks = [
        button.callback_data
        for row in keyboard.inline_keyboard
        for button in row
    ]
    labels = [
        button.text
        for row in keyboard.inline_keyboard
        for button in row
    ]

    assert "cmd_stop_trade" in callbacks
    assert "cmd_start_trade" not in callbacks
    assert "Stop trading" in labels
    assert "menu_home" in callbacks


def test_menu_commands_are_registered_and_all_menu_actions_are_routable(monkeypatch):
    class ApplicationStub:
        def __init__(self):
            self.handlers = []

        def add_handler(self, handler):
            self.handlers.append(handler)

    application = ApplicationStub()
    bot_registration.register_handlers(application)
    monkeypatch.setattr(bot_ui, "ADMIN_IDS", [])
    monkeypatch.setattr(bot_ui, "get_user", lambda _uid: None)
    monkeypatch.setattr(bot_ui, "has_active_access", lambda _uid: False)
    monkeypatch.setattr(bot_ui, "get_settings", lambda _uid: {})
    registered_commands = {
        command
        for handler in application.handlers
        for command in getattr(handler, "commands", set())
    }

    assert "menu" in registered_commands
    for reply_keyboard in (bot_ui.get_main_menu(7), bot_ui.get_unauth_menu()):
        for row in reply_keyboard.keyboard:
            for button in row:
                assert button.text in handlers.REPLY_BUTTON_COMMANDS

    for section in ("home", "trading", "portfolio", "tools", "account"):
        _, keyboard = bot_ui._menu_content(7, section)
        for row in keyboard.inline_keyboard:
            for button in row:
                if button.callback_data and button.callback_data.startswith("cmd_"):
                    assert button.callback_data in handlers.BUTTON_MAP


def test_menu_callback_edits_message_to_selected_section(monkeypatch):
    monkeypatch.setattr(bot_ui, "ADMIN_IDS", [])
    monkeypatch.setattr(bot_ui, "get_user", lambda _uid: None)
    monkeypatch.setattr(bot_ui, "has_active_access", lambda _uid: False)
    monkeypatch.setattr(bot_ui, "get_settings", lambda _uid: {})

    class QueryStub:
        data = "menu_trading"
        from_user = type("UserStub", (), {"id": 7})()

        def __init__(self):
            self.edited_text = None

        async def answer(self):
            pass

        async def edit_message_text(self, text, **kwargs):
            self.edited_text = text

    query = QueryStub()
    update = type("UpdateStub", (), {"callback_query": query})()
    asyncio.run(handlers.handle_callback(update, None))

    assert "DUYS · Trading" in query.edited_text
