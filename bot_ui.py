"""Telegram menu keyboards and navigation flows."""

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton, ReplyKeyboardMarkup

from config import ADMIN_IDS
from database import get_user, get_settings, has_active_access
from exchange import get_exchange_label


_MENU_SECTIONS = {
    "home": ("Main menu", "Choose an area to continue."),
    "trading": ("Trading", "Start or stop trading, review your setup, and inspect live signals."),
    "portfolio": ("Portfolio", "Review balances, positions, recent performance, and trade history."),
    "tools": ("Trading tools", "Manage alerts, simulations, strategy tools, and analytics."),
    "account": ("Account", "Manage exchange access, subscription, referrals, and account data."),
}


def get_main_menu(user_id: int) -> ReplyKeyboardMarkup:
    rows = [
        [KeyboardButton("📈 Trading"), KeyboardButton("💼 Portfolio")],
        [KeyboardButton("🧰 Tools"), KeyboardButton("👤 Account")],
        [KeyboardButton("📊 Dashboard"), KeyboardButton("▶️ Start Trade")],
        [KeyboardButton("⚙️ Settings"), KeyboardButton("💳 Subscribe")],
        [KeyboardButton("📩 Support"), KeyboardButton("❓ Help")],
        [KeyboardButton("🏠 Main Menu")],
    ]
    if user_id in ADMIN_IDS:
        rows.append([KeyboardButton("👥 Subscribers"), KeyboardButton("📴 Close All")])
    return ReplyKeyboardMarkup(rows, resize_keyboard=True, is_persistent=True)


def get_unauth_menu() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        [
            [KeyboardButton("💳 Subscribe"), KeyboardButton("❓ Help")],
            [KeyboardButton("🏦 Exchanges"), KeyboardButton("📩 Support")],
            [KeyboardButton("🏠 Main Menu")],
        ],
        resize_keyboard=True,
        is_persistent=True,
    )


def _menu_state(user_id: int) -> tuple[bool, bool, str, bool]:
    user = get_user(user_id)
    has_exchange = bool(user and user.get("api_key"))
    has_access = user_id in ADMIN_IDS or has_active_access(user_id)
    settings = get_settings(user_id) if has_access else {}
    return (
        has_access,
        bool(settings.get("trading_on")),
        settings.get("trade_mode", "auto"),
        has_exchange,
    )


def _button(label: str, callback: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(label, callback_data=callback)


def _menu_keyboard(
    user_id: int,
    section: str,
    has_access: bool,
    trading_on: bool,
    trade_mode: str,
    has_exchange: bool,
) -> InlineKeyboardMarkup:
    rows = []
    if section == "home":
        if has_access:
            rows = [
                [_button("Trading", "menu_trading"), _button("Portfolio", "menu_portfolio")],
                [_button("Trading tools", "menu_tools"), _button("Account", "menu_account")],
                [_button("Dashboard", "cmd_dashboard"), _button("Help", "cmd_help")],
                [_button("Support", "cmd_support")],
            ]
            if user_id in ADMIN_IDS:
                rows.append([
                    _button("Subscribers", "cmd_subscribers"),
                    _button("Pending payments", "cmd_payments"),
                ])
        else:
            rows = [
                [_button("Subscribe / start trial", "subscribe")],
                [_button("Supported exchanges", "cmd_exchanges"), _button("Help", "cmd_help")],
                [_button("Contact support", "cmd_support")],
            ]
    elif section == "trading":
        trade_label = "Stop trading" if trading_on else "Start trading"
        trade_action = "cmd_stop_trade" if trading_on else "cmd_start_trade"
        rows = [
            [_button(trade_label, trade_action)],
            [_button("Emergency close", "cmd_panic")],
            [_button("Settings", "cmd_settings"), _button("Chart", "cmd_chart")],
            [_button("Connect exchange" if not has_exchange else "Exchange settings", "cmd_exchanges")],
            [_button("Main menu", "menu_home")],
        ]
    elif section == "portfolio":
        rows = [
            [_button("Balance", "cmd_balance"), _button("Positions", "cmd_positions")],
            [_button("P&L", "cmd_pnl"), _button("Trade health", "cmd_health")],
            [_button("History", "cmd_history"), _button("Signals", "cmd_signals")],
            [_button("Main menu", "menu_home")],
        ]
    elif section == "tools":
        rows = [
            [_button("Set price alert", "cmd_setalert"), _button("My alerts", "cmd_myalerts")],
            [_button("Arbitrage", "cmd_arbitrage"), _button("Paper trading", "cmd_paper")],
            [_button("DCA plans", "cmd_dca"), _button("Grid plans", "cmd_grid")],
            [_button("Analytics", "cmd_analytics"), _button("Backtest", "cmd_backtest")],
            [_button("Webhooks", "cmd_webhook"), _button("Strategy marketplace", "cmd_market")],
            [_button("Smart orders", "cmd_smart_orders"), _button("Audit log", "cmd_audit")],
            [_button("Main menu", "menu_home")],
        ]
    elif section == "account":
        rows = [
            [_button("Settings", "cmd_settings"), _button("Exchanges", "cmd_exchanges")],
            [_button("Subscription", "cmd_mystatus"), _button("Referral", "cmd_referral")],
            [_button("Renew / change plan", "subscribe")],
            [_button("Export my data", "cmd_export_data"), _button("Remove exchange keys", "cmd_revoke_keys")],
            [_button("Delete my account", "cmd_delete_account")],
            [_button("Main menu", "menu_home")],
        ]
    else:
        rows = [[_button("Main menu", "menu_home")]]
    return InlineKeyboardMarkup(rows)


def _menu_content(user_id: int, section: str) -> tuple[str, InlineKeyboardMarkup]:
    if section not in _MENU_SECTIONS:
        section = "home"
    title, description = _MENU_SECTIONS[section]
    has_access, trading_on, trade_mode, has_exchange = _menu_state(user_id)
    if section == "home":
        access_label = "Active" if has_access else "Subscription required"
        trade_label = "On" if trading_on else "Off"
        user = get_user(user_id)
        exchange_label = get_exchange_label(user.get("exchange", "") if user else "")
        text = (
            f"<b>DUYS · {title}</b>\n\n{description}\n\n"
            f"Access: <code>{access_label}</code>\n"
            f"Trading: <code>{trade_label} · {trade_mode.title()}</code>\n"
            f"Exchange: <code>{exchange_label if has_exchange else 'Not connected'}</code>"
        )
    else:
        text = f"<b>DUYS · {title}</b>\n\n{description}"
    keyboard = _menu_keyboard(
        user_id, section, has_access, trading_on, trade_mode, has_exchange
    )
    return text, keyboard


async def menu_command(update, context) -> None:
    await send_menu(update, context, "home")


async def send_menu(update, context, section: str = "home") -> None:
    user_id = update.effective_user.id
    text, keyboard = _menu_content(user_id, section)
    await update.effective_message.reply_text(
        text,
        reply_markup=keyboard,
        parse_mode="HTML",
    )


async def handle_menu_callback(query, section: str) -> None:
    text, keyboard = _menu_content(query.from_user.id, section)
    await query.edit_message_text(
        text,
        reply_markup=keyboard,
        parse_mode="HTML",
    )


def main_inline_menu(user_id: int) -> InlineKeyboardMarkup:
    has_access, trading_on, trade_mode, has_exchange = _menu_state(user_id)
    return _menu_keyboard(
        user_id, "home", has_access, trading_on, trade_mode, has_exchange
    )
