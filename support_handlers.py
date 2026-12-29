"""Telegram support ticket commands and admin reply delivery."""

import logging
import re

from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import ContextTypes

from config import ADMIN_IDS, ADMIN_READ_ONLY_IDS, SUPPORT_CHANNEL_ID
from database import (
    create_admin_alert,
    create_support_deliveries,
    get_pending_support_notifications,
    mark_support_delivery,
    record_latest_support_reply,
    record_support_reply,
    resolve_admin_alert_by_key,
    save_support_message,
)
from utils import PENDING_INPUT, is_admin

logger = logging.getLogger(__name__)


async def support(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    username = f"@{user.username}" if user.username else user.full_name
    message = " ".join(context.args) if context.args else ""

    if not message:
        PENDING_INPUT[user.id] = {"field": "support_msg"}
        await update.effective_message.reply_text(
            "📩 <b>Contact support</b>\n\n"
            "Send your question in your next message. You can also use "
            "<code>/support &lt;message&gt;</code>.",
            parse_mode=ParseMode.HTML,
        )
        return

    await _send_support_message(context, user.id, username, message)


def _support_notification(ticket_id: int, user_id: int, username: str, message: str) -> str:
    header = (
        f"New support ticket #{ticket_id}\n"
        f"User: {username} ({user_id})\n\n"
    )
    footer = f"\n\nReply with /reply {user_id} <message> or open the admin dashboard."
    available_units = 3999 - len(header.encode("utf-16-le")) // 2 - len(
        footer.encode("utf-16-le")
    ) // 2
    content = []
    used_units = 0
    for character in message:
        units = 2 if ord(character) > 0xFFFF else 1
        if used_units + units > available_units:
            content.append("…")
            break
        content.append(character)
        used_units += units
    return header + "".join(content) + footer


async def _send_support_message(context, user_id: int, username: str, message: str):
    """Persist a ticket before delivering admin notifications."""
    ticket_id = save_support_message(user_id, message, username)
    admin_ids = sorted(set(ADMIN_IDS) | set(ADMIN_READ_ONLY_IDS))
    create_support_deliveries(ticket_id, admin_ids)
    notification = _support_notification(ticket_id, user_id, username, message)

    if SUPPORT_CHANNEL_ID:
        try:
            await context.bot.send_message(
                chat_id=int(SUPPORT_CHANNEL_ID),
                text=notification,
            )
        except Exception as exc:
            logger.error("Could not send support ticket %s to the support channel: %s", ticket_id, exc)

    for admin_id in admin_ids:
        alert_key = f"support-delivery-{ticket_id}-{admin_id}"
        try:
            await context.bot.send_message(chat_id=admin_id, text=notification)
        except Exception as exc:
            mark_support_delivery(ticket_id, admin_id, str(exc))
            create_admin_alert(
                alert_key,
                "high",
                "Support notification delivery failed",
                f"Ticket #{ticket_id} could not be delivered to admin {admin_id}. "
                "It remains saved in the web support inbox and will be retried.",
                "support",
            )
            logger.warning(
                "Could not deliver support ticket %s to admin %s: %s",
                ticket_id, admin_id, exc,
            )
        else:
            mark_support_delivery(ticket_id, admin_id)
            resolve_admin_alert_by_key(alert_key)

    await context.bot.send_message(
        chat_id=user_id,
        text=(
            f"Your support request #{ticket_id} has been saved. "
            "The team will follow up as soon as possible."
        ),
    )


async def retry_pending_support_notifications(context: ContextTypes.DEFAULT_TYPE):
    """Retry support notifications that could not be delivered to an admin."""
    for item in get_pending_support_notifications(limit=50):
        ticket_id = int(item["support_message_id"])
        admin_id = int(item["admin_id"])
        alert_key = f"support-delivery-{ticket_id}-{admin_id}"
        notification = _support_notification(
            ticket_id,
            int(item["user_id"]),
            item["username"] or "Telegram user",
            item["message"],
        )
        try:
            await context.bot.send_message(chat_id=admin_id, text=notification)
        except Exception as exc:
            mark_support_delivery(ticket_id, admin_id, str(exc))
            create_admin_alert(
                alert_key,
                "high",
                "Support notification delivery failed",
                f"Ticket #{ticket_id} could not be delivered to admin {admin_id}. "
                "It remains available in the web support inbox.",
                "support",
            )
            logger.warning(
                "Support notification retry failed for ticket %s, admin %s: %s",
                ticket_id, admin_id, exc,
            )
        else:
            mark_support_delivery(ticket_id, admin_id)
            resolve_admin_alert_by_key(alert_key)


async def reply_user(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Admin reply command; supports direct IDs and replies to forwarded tickets."""
    admin_id = update.effective_user.id
    if not is_admin(admin_id):
        await update.effective_message.reply_text("🚫 Admin only.")
        return

    if context.args and len(context.args) >= 2:
        try:
            target_id = int(context.args[0])
        except ValueError:
            target_id = 0
        if target_id <= 0:
            await update.effective_message.reply_text(
                "Usage: <code>/reply &lt;user_id&gt; &lt;message&gt;</code>",
                parse_mode=ParseMode.HTML,
            )
            return
        await _deliver_admin_reply(
            update,
            context,
            target_id,
            " ".join(context.args[1:]),
        )
        return

    replied_message = update.message.reply_to_message if update.message else None
    if replied_message and replied_message.text:
        user_match = re.search(r"\((\d{5,})\)", replied_message.text)
        ticket_match = re.search(r"Support ticket #(\d+)", replied_message.text)
        message = " ".join(context.args) if context.args else (
            update.message.text.replace("/reply", "").strip()
            if update.message else ""
        )
        if user_match and message:
            await _deliver_admin_reply(
                update,
                context,
                int(user_match.group(1)),
                message,
                ticket_id=int(ticket_match.group(1)) if ticket_match else None,
            )
            return

    await update.effective_message.reply_text(
        "Usage:\n"
        "  <code>/reply &lt;user_id&gt; &lt;message&gt;</code>\n\n"
        "Or reply to a support notification with <code>/reply &lt;message&gt;</code>.",
        parse_mode=ParseMode.HTML,
    )


async def _deliver_admin_reply(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    target_id: int,
    message: str,
    ticket_id: int | None = None,
):
    admin_id = update.effective_user.id
    try:
        await context.bot.send_message(
            chat_id=target_id,
            text=f"Reply from DUYS Support\n\n{message}",
        )
    except Exception as exc:
        await update.effective_message.reply_text(
            f"❌ Could not send reply: <code>{exc}</code>",
            parse_mode=ParseMode.HTML,
        )
        return

    if ticket_id is not None:
        record_support_reply(ticket_id, admin_id, message)
    else:
        record_latest_support_reply(target_id, admin_id, message)
    await update.effective_message.reply_text(
        f"✅ Reply sent to <code>{target_id}</code>.",
        parse_mode=ParseMode.HTML,
    )
