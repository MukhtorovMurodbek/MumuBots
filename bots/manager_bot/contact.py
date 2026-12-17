# Since 3.0.0 ManagerBot is also the family's contact bot: anybody who is not an operator can write
# to it, and the message reaches the operator without the operator's own account being shown. The
# pattern is the one LiveGram-style feedback bots use, cut down to what is needed now.
#
# **Nothing is stored.** The sender's id travels inside the copied message itself, as the callback
# data of its 👤 button. A reply from the operator is a Telegram reply to that copy, and Telegram
# hands the bot the replied-to message with its keyboard, so the id is read back from there. No
# table, no persistence: the conversation exists only in the two Telegram chats.
#
# ---- None ----
# ---- None ----
# ---- None ----
# ---- None ----
# ---- None ----
# ---- `allowed()` ----
# A per-sender limit, in memory: at most MBOT_CONTACT_PER_MINUTE (5) messages a minute and
# MBOT_CONTACT_PER_HOUR (30) an hour reach the operator. It keeps the operator's chat usable if
# somebody floods the bot. The table is capped at SENDERS_KEPT senders, oldest dropped first, so
# it cannot grow without bound; a restart forgets it, which only loosens the limit for a moment.
#
# ---- `_tell_too_fast()` ----
# Over the limit, the sender is told once a minute at most, not on every message.
#
# ---- `sender_label()` ----
# The 👤 button: the name (cut to NAME_CHARS), the @username if any, and the id. The operator sees
# who wrote without anything being written down.
#
# ---- `sender_of()` ----
# The sender id behind a reply, read from the replied-to message's 👤 button; None when the reply
# is to anything else (a status board, a report), so those replies go on to the usual handlers.
#
# ---- `from_stranger()` ----
# Called from bot.strangers_stop_here() for every update that is not from an operator, which then
# stops the update whatever happens here.
#
# - A button tap is answered and dropped: a stranger has no buttons of this bot.
# - Only private chats. In a group the bot stays silent.
# - /privacy gets the privacy text; any other command gets the welcome.
# - Anything else is copied (copy_message, so it arrives as the operator would see it, with no
#   "forwarded from" that a sender's privacy settings may hide anyway) to every operator, with the
#   👤 button. Then a 👌 reaction tells the sender it arrived; where a reaction cannot be set, a
#   short text does.
# - Edits are not followed: an edited message is a new update with no `message`, and is dropped.
#
# ---- `operator_reply()` ----
# Group -50, after the wall and before everything else: an operator's reply to a copied message is
# copied to that sender (again copy_message, so the operator's name is not shown), and the update
# stops there. A command sent as a reply is left alone. A sender who has blocked the bot gets the
# operator a one-line explanation.
#
# ---- `sender_button()` ----
# Tapping the 👤 button explains how to answer.
import contextlib
import logging
import os
import time
from collections import OrderedDict, deque

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, ReactionTypeEmoji, Update
from telegram.constants import ChatType
from telegram.error import Forbidden
from telegram.ext import ApplicationHandlerStop, ContextTypes

import i18n

logger = logging.getLogger(__name__)

PREFIX = "ct:"
PER_MINUTE = int(os.environ.get("MBOT_CONTACT_PER_MINUTE") or 5)
PER_HOUR = int(os.environ.get("MBOT_CONTACT_PER_HOUR") or 30)
SENDERS_KEPT = 5000
NAME_CHARS = 40
COMMANDS = ("start", "help", "privacy")

PRIVACY_URL = (os.environ.get("MBOT_PRIVACY_URL") or os.environ.get("PRIVACY_URL") or "").strip()
OPERATOR_CONTACT = (os.environ.get("OPERATOR_CONTACT") or "mukhtorovmurodbek@gmail.com").strip()

_recent: "OrderedDict[int, deque]" = OrderedDict()
_told_too_fast: "OrderedDict[int, float]" = OrderedDict()


def allowed(user_id: int, now: "float | None" = None) -> bool:
    now = time.monotonic() if now is None else now
    times = _recent.pop(user_id, None) or deque()
    while times and now - times[0] >= 3600:
        times.popleft()
    if len(times) >= PER_HOUR or sum(1 for at in times if now - at < 60) >= PER_MINUTE:
        _recent[user_id] = times
        return False
    times.append(now)
    _recent[user_id] = times
    while len(_recent) > SENDERS_KEPT:
        _recent.popitem(last=False)
    return True


def _tell_too_fast(user_id: int, now: "float | None" = None) -> bool:
    now = time.monotonic() if now is None else now
    last = _told_too_fast.pop(user_id, None)
    _told_too_fast[user_id] = last if last is not None and now - last < 60 else now
    while len(_told_too_fast) > SENDERS_KEPT:
        _told_too_fast.popitem(last=False)
    return last is None or now - last >= 60


def sender_label(user) -> str:
    name = " ".join(part for part in (user.first_name, user.last_name) if part).strip() or "?"
    if len(name) > NAME_CHARS:
        name = name[:NAME_CHARS - 1] + "…"
    handle = f" @{user.username}" if user.username else ""
    return f"👤 {name}{handle} · {user.id}"


def sender_keyboard(user) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton(sender_label(user), callback_data=f"{PREFIX}{user.id}")]])


def sender_of(message) -> "int | None":
    replied = getattr(message, "reply_to_message", None)
    markup = getattr(replied, "reply_markup", None) if replied is not None else None
    for row in getattr(markup, "inline_keyboard", None) or ():
        for button in row:
            data = getattr(button, "callback_data", None)
            if isinstance(data, str) and data.startswith(PREFIX) and data[len(PREFIX):].isdigit():
                return int(data[len(PREFIX):])
    return None


def command_of(message) -> "str | None":
    text = getattr(message, "text", None) or ""
    if not text.startswith("/"):
        return None
    return text.split()[0][1:].split("@")[0].lower()


def privacy_text(lang: str) -> str:
    lines = [i18n.t(lang, "contact_privacy")]
    tail = []
    if PRIVACY_URL:
        tail.append(i18n.t(lang, "contact_privacy_link", url=PRIVACY_URL))
    if OPERATOR_CONTACT:
        tail.append(i18n.t(lang, "contact_privacy_contact", contact=OPERATOR_CONTACT))
    if tail:
        lines.append("\n".join(tail))
    return "\n\n".join(lines)


async def from_stranger(update: Update, context: ContextTypes.DEFAULT_TYPE, admin_ids, bots: str) -> None:
    query = update.callback_query
    if query is not None:
        with contextlib.suppress(Exception):
            await query.answer()
        return
    chat, user, message = update.effective_chat, update.effective_user, update.message
    if message is None or user is None or chat is None or chat.type != ChatType.PRIVATE:
        return
    # Not a message to pass on: the bot's own service messages come back to it from the operator's
    # chat ("Manager pinned a file", 2026-12-17 22:00, answered with "Not delivered" because a
    # service message cannot be copied), and anyone may pin a message in a private chat.
    if getattr(user, "is_bot", False) or getattr(message, "pinned_message", None) is not None:
        return
    lang = i18n.language_of(user)
    command = command_of(message)
    if command == "privacy":
        await message.reply_text(privacy_text(lang), disable_web_page_preview=True)
        return
    if command is not None:
        await message.reply_text(i18n.t(lang, "contact_welcome", bots=bots))
        return
    if not allowed(user.id):
        if _tell_too_fast(user.id):
            await message.reply_text(i18n.t(lang, "contact_too_fast"))
        return
    keyboard = sender_keyboard(user)
    delivered = False
    for admin_id in sorted(admin_ids):
        try:
            await context.bot.copy_message(admin_id, chat.id, message.message_id, reply_markup=keyboard)
            delivered = True
        except Exception as exc:
            logger.warning("A contact message did not reach %s (%s)", admin_id, type(exc).__name__)
    if not delivered:
        await message.reply_text(i18n.t(lang, "contact_not_delivered"))
        return
    try:
        await message.set_reaction(ReactionTypeEmoji("👌"))
    except Exception:
        await message.reply_text(i18n.t(lang, "contact_delivered"))


async def operator_reply(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.message
    if message is None or command_of(message) is not None:
        return
    target = sender_of(message)
    if target is None:
        return
    try:
        await context.bot.copy_message(target, message.chat_id, message.message_id)
    except Forbidden:
        await message.reply_text("⚠️ Not delivered: that person has blocked the bot.")
    except Exception as exc:
        await message.reply_text(f"⚠️ Not delivered: {type(exc).__name__}: {exc}")
    else:
        with contextlib.suppress(Exception):
            await message.set_reaction(ReactionTypeEmoji("👌"))
    raise ApplicationHandlerStop


async def sender_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.callback_query.answer(
        "A reply to this message (swipe or Reply) is copied to this person, without the operator's name.",
        show_alert=True)
