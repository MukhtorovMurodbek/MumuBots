# AnonBot: anonymous inboxes. A link anyone can write to, and a threaded conversation after that.
import asyncio
import html
import json
import logging
import os
import time
from datetime import datetime, timedelta, timezone
from io import BytesIO

# main.py gives each bot its settings; this only reads a .env if one is present.
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

from telegram import (
    BotCommand, InlineKeyboardButton, InlineKeyboardMarkup,
    LinkPreviewOptions, Update,
)

# The inbox link is sent as a plain, tappable link rather than as a code block, so it reads and shares like a link.
NO_PREVIEW = {"link_preview_options": LinkPreviewOptions(is_disabled=True)}
from telegram.constants import ParseMode
from telegram.error import BadRequest, Forbidden, RetryAfter, TelegramError
from telegram.ext import (
    ApplicationBuilder,
    ApplicationHandlerStop,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    MessageReactionHandler,
    PreCheckoutQueryHandler,
    TypeHandler,
    filters,
)

import family_link
import i18n
import lifecycle
import live_message
import names
import report_cards
import shared_features
from live_message import LiveMessage, edit_in_place
from anon_logic import (
    REACTION_NOTE_SECONDS,
    RELAYABLE_REACTIONS,
    EditTooLong,
    edit_relayed,
    message_allowed,
    new_conversation_allowed,
    pick_reaction,
    quote,
    reaction_note_allowed,
    relay_content,
    words_of,
)
from db import (
    CONVERSATIONS_PER_PAGE,
    RELAY_RETENTION_DAYS,
    REPORT_RETENTION_DAYS,
    REPORTS_PER_DAY,
    banned_ids,
    conversation_message_ids,
    get_report,
    list_bans,
    list_reports,
    report_patterns,
    save_report,
    set_banned,
    claim_reactions_note,
    clear_follower_state,
    count_owner_conversation_states,
    first_relay_message,
    get_active_conversation_for_follower,
    get_anon_link_state,
    get_anon_stats,
    get_conversation,
    get_conversation_for_relay,
    get_edit_route,
    forget_anon_relays,
    get_reaction_route,
    get_relay_row,
    get_routing_context,
    list_owner_conversations,
    set_conversation_archived,
    list_anon_blocks_with_conversations,
    get_delivery_context,
    get_link_view,
    get_or_create_anon_link,
    get_user_language,
    set_user_language,
    init_db,
    record_relay_and_touch,
    record_anon_relays,
    mark_follower_opened,
    cancel_unopened_conversation,
    regenerate_anon_link,
    set_anon_blocked,
    set_anon_link_paused,
    start_new_anon_conversation,
    dump_database_csv_zip,
    count_active_users_since,
)
from shared_features import (
    note_stat,
    publish_profile,
    publish_commands,
    refresh_chat_menu,
    ERASE_PREFIX,
    delete_my_data_chosen,
    delete_my_data_command,
    privacy_command,
    terms_command,
    paysupport_command,
    attach_problem_reports,
    problem_report_callback,
    attach_flood_gate,
    attach_maintenance,
    awaited_text_received,
    feedback_command,
    FORCE_REPLY_KEY,
    HELP_PAGE_PATTERN,
    HELP_TOGGLE_PATTERN,
    full_help_command,
    help_page_button,
    help_page_name,
    help_page_text,
    help_keyboard,
    help_toggle,
    wants_full_help,
    CANCEL_PICK_ALL,
    CANCEL_PICK_NONE,
    CancelItem,
    ask_cancel_choice,
    cancel_choice_key,
    cancel_items,
    cancel_shared_item,
    finish_cancel_choice,
    keep_going,
    finish_cancel,
    flush_on_shutdown,
    language_keyboard,
    tune_runtime,
    donate_amount_chosen,
    donate_fiat_amount_chosen,
    donate_custom_button_chosen,
    balance_command,
    donate_command,
    donation_payment_callback,
    donation_precheckout_callback,
    maybe_donation_nudge,
    refuse_new_work,
    sibling_bots_blurb,
    sibling_bots_keyboard_row,
    setup_logging,
    error_handler,
    track_activity,
    build_status_text,
)

setup_logging(__file__)
logger = logging.getLogger(__name__)

START_TIME = datetime.now(timezone.utc)

BOT_TOKEN = os.environ.get("ABOT_TOKEN")
BOT_USERNAME = (os.environ.get("ABOT_USERNAME") or "").strip().lstrip("@") or None
BOT = names.ANON

# Operator-only admin tools (/messageas, /dbdump, /status).
ADMIN_IDS = {int(x) for x in os.environ.get("ABOT_ADMIN_ID", "").split(",") if x.strip()}

# Telegram's long-poll window -- see the note in main().
POLL_TIMEOUT = int(os.environ.get("POLL_TIMEOUT", "30"))


# An admin in user view (ManagerBot's /userview) is answered as anybody else is.
def _is_admin(user_id: int) -> bool:
    return user_id in ADMIN_IDS and not shared_features.in_user_view(user_id)


# How an operator-only command answers everybody else: exactly the way a misspelling does. Giving back the same sentence
# a typo gets makes the operator-only commands indistinguishable from commands that were never there.
async def _deny(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await unknown_command(update, context)


# Works whether this came from a command or a button tap.
async def _reply(update: Update, text: str, **kwargs):
    if update.message:
        return await LiveMessage.reply_to(update.message, text, **kwargs)
    return await edit_in_place(update.callback_query.message, update.get_bot(), text, **kwargs)


def build_help_text(lang: str, full: bool = False) -> str:
    if not full:
        text = i18n.t(lang, "help_brief").rstrip("\n")
    else:
        text = i18n.t(lang, "help_text", reactions=" ".join(RELAYABLE_REACTIONS)).rstrip("\n")
        if _edits_cache["mode"] == "everyone":
            text += "\n\n" + i18n.t(lang, "help_edits")
    blurb = sibling_bots_blurb(BOT.key, lang)
    return text + "\n\n" + blurb if blurb else text


# ---- /help <name> and the buttons under /help: a page for each command ----
# The mechanism is in shared_features ("A page for each command").
def _help_page_link(lang: str) -> str:
    return i18n.t(lang, "helppage_link")


def _help_page_which(lang: str) -> str:
    # The bot's own answer, as the inbox holder gets it.
    return i18n.t(lang, "helppage_which", example=i18n.t(lang, "which_owner", conv_number=4))


HELP_PAGES = {"link": _help_page_link, "which": _help_page_which}
HELP_ALIASES = {}


# Public command menu (the "/" button in Telegram's chat UI).
BOT_COMMANDS = [
    BotCommand("start", "What this bot does, and how to start"),
    BotCommand("language", "Choose the language / Tilni tanlash / Выбрать язык"),
    BotCommand("link", "The inbox link, and its settings"),
    BotCommand("conversations", "Conversations"),
    BotCommand("which", "Which conversation is this? — reply to a message"),
    BotCommand("blocked", "Blocked people"),
    BotCommand("report", "Report a message to the operator — reply to it"),
    BotCommand("cancel", "Stop the current step"),
    BotCommand("help", "Everything this bot does"),
    BotCommand("feedback", "Suggest something, or report a problem"),
    BotCommand("balance", f"⚡{names.CREDITS} balance"),
    BotCommand("donate", "Chip in for hosting costs"),
    BotCommand("paysupport", "Trouble with a payment"),
    BotCommand("privacy", "What is kept, and for how long"),
    BotCommand("terms", "What this bot may be used for"),
    BotCommand("deletemydata", "Delete all stored data"),
]

# Operator-only, so not in the public menu.
ADMIN_COMMANDS = [
    BotCommand("status", "🔒 Uptime, host, errors, active users"),
    BotCommand("messageas", "🔒 messageas <user_id> <text> — DM as this bot"),
    BotCommand("dbdump", "🔒 This bot's tables as a zip of CSVs"),
    BotCommand("editing", "🔒 Who may edit and delete relayed messages"),
    BotCommand("reports", "🔒 The latest reports"),
    BotCommand("bans", "🔒 Accounts barred from the bot"),
    BotCommand("ban", "🔒 ban <user_id> — bar an account from the bot"),
    BotCommand("unban", "🔒 unban <user_id> — lift a bar"),
]


DELETE_COMMAND = BotCommand("delete", "Delete a message on both sides — reply to it")

EDITS_SETTING = "anon:edits"
EDITS_DEFAULT = "everyone"
EDITS_MODES = ("admins", "everyone", "off")
EDITS_REFRESH_SECONDS = 60
_edits_cache: dict = {"at": None, "mode": EDITS_DEFAULT}


# Who may carry an edit or a deletion over.
def _edits_mode(fresh: bool = False) -> str:
    at = _edits_cache["at"]
    if not fresh and at is not None and time.monotonic() - at < EDITS_REFRESH_SECONDS:
        return _edits_cache["mode"]
    mode = family_link.get_setting(EDITS_SETTING, EDITS_DEFAULT)
    if mode not in EDITS_MODES:
        mode = EDITS_DEFAULT
    _edits_cache.update(at=time.monotonic(), mode=mode)
    return mode


async def _edits_allowed(user_id: int) -> bool:
    mode = await asyncio.to_thread(_edits_mode)
    return mode == "everyone" or (mode == "admins" and _is_admin(user_id))


# /delete is in the public menu once it is for everyone, and in the admin's own menu while only the admins have it.
def _menus(mode: str):
    if mode == "everyone":
        return BOT_COMMANDS + [DELETE_COMMAND], ADMIN_COMMANDS
    if mode == "admins":
        return BOT_COMMANDS, ADMIN_COMMANDS + [DELETE_COMMAND]
    return BOT_COMMANDS, ADMIN_COMMANDS


def _link_url(token: str) -> str:
    return f"https://t.me/{BOT_USERNAME}?start=q_{token}"


# ⚠️ Report, under every relayed message on both sides.
def _report_button(conversation_id: int, lang: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(i18n.t(lang, "msgreport_button"), callback_data=f"aq_rep:{conversation_id}")


# Under a message arriving in the inbox holder's chat: Block and Report.
def _incoming_keyboard(conversation_id: int, lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton(i18n.t(lang, "block_button"), callback_data=f"aq_block:{conversation_id}"),
          _report_button(conversation_id, lang)]]
    )


# Under a message arriving in the GUEST's chat. Report alone -- blocking is the inbox holder's tool, and a guest who
# wants out just stops answering.
def _follower_keyboard(conversation_id: int, lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[_report_button(conversation_id, lang)]])


# Under the line a link tap opens with, for a guest who changes their mind.
def _follow_cancel_keyboard(conversation_id: int, lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton(i18n.t(lang, "follow_cancel_button"), callback_data=f"aq_fcancel:{conversation_id}")]]
    )


# ---- /start (also handles someone tapping an inbox link: /start q_<token>) ----
async def _continue_start(update: Update, context: ContextTypes.DEFAULT_TYPE, lang: str, args):
    if args and args[0].startswith("q_"):
        return await start_follow_link(update, context, args[0][2:], lang)

    await _reply(
        update,
        i18n.t(lang, "start_greeting") + build_help_text(lang),
        reply_markup=help_keyboard(lang, False, [sibling_bots_keyboard_row(BOT.key)], HELP_PAGES),
    )
    # The short help says reactions travel, so whoever has just read it has been told.
    await _knows_reactions(context, update.effective_user.id)


# /start prints the instructions.
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    lang = await asyncio.to_thread(get_user_language, update.effective_user.id)
    if lang is None:
        context.user_data["pending_start_args"] = context.args
        await update.message.reply_text(i18n.LANGUAGE_PROMPT, reply_markup=language_keyboard())
        return

    context.user_data["lang"] = lang
    if context.args:
        await _continue_start(update, context, lang, context.args)
        return

    context.user_data.pop("pending_start_args", None)
    await _continue_start(update, context, lang, None)


# Same trilingual greeting and same three buttons.
async def language_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    lang = await asyncio.to_thread(get_user_language, update.effective_user.id)
    # Keep the cached language warm even though the picker itself is trilingual.
    if lang:
        context.user_data["lang"] = lang
    await update.message.reply_text(i18n.LANGUAGE_PROMPT, reply_markup=language_keyboard(lang))


# The single path every language change goes through so all four end the same way.
async def _apply_language(update: Update, context: ContextTypes.DEFAULT_TYPE, lang: str):
    await asyncio.to_thread(set_user_language, update.effective_user.id, lang)
    context.user_data["lang"] = lang
    # The menu follows the choice too.
    await refresh_chat_menu(context, update.effective_user.id, lang)
    pending = context.user_data.pop("pending_start_args", None) or []
    await _continue_start(update, context, lang, pending)


async def _set_language(update: Update, context: ContextTypes.DEFAULT_TYPE, lang: str):
    await update.message.reply_text(i18n.t(lang, "language_set_confirmation"))
    await _apply_language(update, context, lang)


async def set_language_en(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _set_language(update, context, "en")


async def set_language_uz(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _set_language(update, context, "uz")


async def set_language_rus(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _set_language(update, context, "ru")


# A tap on the picker.
async def language_chosen(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    lang = query.data.split(":", 1)[1]
    await query.answer(i18n.t(lang, "language_set_confirmation"))
    await _apply_language(update, context, lang)


async def start_follow_link(update: Update, context: ContextTypes.DEFAULT_TYPE, token: str, lang: str):
    follower = update.effective_user
    owner_id, is_paused, blocked = await asyncio.to_thread(
        get_link_view, token, follower.id
    )
    if owner_id is None:
        await _reply(update, i18n.t(lang, "follow_link_invalid"))
        return

    if owner_id == follower.id:
        await _reply(update, i18n.t(lang, "follow_link_own"))
        return

    if blocked:
        await _reply(update, i18n.t(lang, "follow_link_blocked"))
        return

    if is_paused:
        await _reply(update, i18n.t(lang, "follow_link_paused"))
        return

    # Opening a conversation writes rows the inbox holder is then notified about, and it is one tap to do.
    wait = new_conversation_allowed(follower.id)
    if wait:
        await _reply(update, i18n.t(lang, "too_fast", seconds=wait))
        return

    # A conversation opened while the bot is stopping would be cut off at once.
    refusal = await refuse_new_work(lang, follower.id, update.effective_chat.id)
    if refusal:
        await _reply(update, refusal)
        return

    conv = await asyncio.to_thread(start_new_anon_conversation, owner_id, follower.id)
    try:
        opening = await context.bot.send_message(
            chat_id=update.effective_chat.id,
            text=i18n.t(lang, "follow_link_started"),
            reply_markup=_follow_cancel_keyboard(conv["id"], lang),
        )
    # The person blocked the bot between opening the link and this message.
    except Forbidden:
        logger.info("A link was opened by someone who blocked the bot at once; its empty conversation was removed")
        await asyncio.to_thread(cancel_unopened_conversation, conv["id"], follower.id)
        return
    live_message.bump(opening.chat_id, opening.message_id)
    # Registered as a relay target so the guest's *first* message has something to reply to.
    await asyncio.to_thread(
        record_anon_relays, follower.id, [opening.message_id], conv["id"]
    )


# The opening line's Cancel button.
async def follow_cancel_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    conversation_id = int(query.data.split(":", 1)[1])
    lang = await i18n.get_lang(update.effective_user.id, context)
    await query.answer()
    _, cancelled = await asyncio.gather(
        query.edit_message_text(i18n.t(lang, "follow_link_cancelled")),
        asyncio.to_thread(cancel_unopened_conversation, conversation_id, update.effective_user.id),
        return_exceptions=True,
    )
    if cancelled is not True:
        if isinstance(cancelled, Exception):
            logger.error("Cancelling conversation %s failed: %r", conversation_id, cancelled)
        try:
            await query.edit_message_text(i18n.t(lang, "follow_link_started"))
        except BadRequest:
            pass


# /help is the short version; /help full is the long one.
async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    lang = await i18n.get_lang(update.effective_user.id, context)
    page = help_page_name(context, HELP_PAGES, HELP_ALIASES)
    if page:
        # A page says nothing about reactions, so it does not count as told.
        await update.message.reply_text(help_page_text(lang, HELP_PAGES, page),
                                        link_preview_options=shared_features.NO_PREVIEW)
        return
    full = wants_full_help(context)
    await update.message.reply_text(build_help_text(lang, full=full),
                                    reply_markup=help_keyboard(lang, full, (), HELP_PAGES))
    await _knows_reactions(context, update.effective_user.id)


_full_help = full_help_command(build_help_text, None, HELP_PAGES)


# /fullhelp: what /help full gives.
async def fullhelp_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _full_help(update, context)
    await _knows_reactions(context, update.effective_user.id)


# ---- inbox holder: inbox link management ----
def _link_message(token: str, paused: bool, lang: str, note: str = "",
                  stats: "dict | None" = None) -> tuple[str, InlineKeyboardMarkup]:
    status = i18n.t(lang, "link_status_paused" if paused else "link_status_active")
    text = i18n.t(lang, "link_message", status=status, url=html.escape(_link_url(token)))
    if stats:
        text += "\n\n" + i18n.t(lang, "stats_message",
                                 followers=stats["distinct_followers"],
                                 conversations=stats["conversations"])
    if note:
        text = f"{note}\n\n{text}"
    kb = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    i18n.t(lang, "link_button_resume" if paused else "link_button_pause"),
                    callback_data="anonlink:toggle",
                ),
                InlineKeyboardButton(i18n.t(lang, "link_button_newlink"), callback_data="anonlink:newlink"),
            ]
        ]
    )
    return text, kb


async def link_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    owner = update.effective_user
    lang = await i18n.get_lang(owner.id, context)
    token, is_paused = await asyncio.to_thread(get_or_create_anon_link, owner.id)
    stats = await asyncio.to_thread(get_anon_stats, owner.id)
    text, kb = _link_message(token, is_paused, lang, stats=stats)
    await update.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=kb, **NO_PREVIEW)


async def anonlink_toggle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    owner_id = update.effective_user.id
    lang = await i18n.get_lang(owner_id, context)
    state = await asyncio.to_thread(get_anon_link_state, owner_id)
    if not state:
        await query.answer(i18n.t(lang, "anonlink_no_link_yet"), show_alert=True)
        return
    new_paused = not state["is_paused"]
    await asyncio.to_thread(set_anon_link_paused, owner_id, new_paused)
    await query.answer(i18n.t(lang, "anonlink_paused_answer" if new_paused else "anonlink_resumed_answer"))
    stats = await asyncio.to_thread(get_anon_stats, owner_id)
    text, kb = _link_message(state["token"], new_paused, lang, stats=stats)
    await edit_in_place(query.message, context.bot, text, parse_mode=ParseMode.HTML,
                        reply_markup=kb, **NO_PREVIEW)


async def anonlink_newlink_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    owner_id = update.effective_user.id
    lang = await i18n.get_lang(owner_id, context)
    # A new link does not un-pause the inbox, and the screen has to keep saying so.
    token, is_paused = await asyncio.to_thread(regenerate_anon_link, owner_id)
    await query.answer(i18n.t(lang, "anonlink_newlink_answer"))
    stats = await asyncio.to_thread(get_anon_stats, owner_id)
    text, kb = _link_message(token, is_paused, lang, stats=stats)
    await edit_in_place(query.message, context.bot, text, parse_mode=ParseMode.HTML,
                        reply_markup=kb, **NO_PREVIEW)


async def newlink_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    owner = update.effective_user
    lang = await i18n.get_lang(owner.id, context)
    token, _ = await asyncio.to_thread(regenerate_anon_link, owner.id)
    await update.message.reply_text(
        i18n.t(lang, "newlink_message", url=html.escape(_link_url(token))),
        parse_mode=ParseMode.HTML,
        **NO_PREVIEW,
    )


async def pause_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    owner = update.effective_user
    lang = await i18n.get_lang(owner.id, context)
    await asyncio.to_thread(get_or_create_anon_link, owner.id)
    await asyncio.to_thread(set_anon_link_paused, owner.id, True)
    await update.message.reply_text(i18n.t(lang, "pause_message"))


async def resume_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    lang = await i18n.get_lang(update.effective_user.id, context)
    await asyncio.to_thread(set_anon_link_paused, update.effective_user.id, False)
    await update.message.reply_text(i18n.t(lang, "resume_message"))


async def stats_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    lang = await i18n.get_lang(update.effective_user.id, context)
    stats = await asyncio.to_thread(get_anon_stats, update.effective_user.id)
    await update.message.reply_text(
        i18n.t(lang, "stats_message", followers=stats["distinct_followers"], conversations=stats["conversations"])
    )


# /dbdump -- exports every table in this bot's own database as one zip of CSVs.
async def dbdump_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _is_admin(update.effective_user.id):
        return await _deny(update, context)
    status = await LiveMessage.reply_to(update.message, "Exporting the database...")
    try:
        data = await asyncio.to_thread(dump_database_csv_zip)
    except Exception as exc:
        await status.set(context.bot, f"⚠️ Export failed: {exc}")
        return
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d_%H%M")
    await update.message.reply_document(document=BytesIO(data), filename=f"anonbot_db_{stamp}.zip")
    await status.delete(context.bot)


# /messageas <user_id> <text> -- sends a message to that user as this bot.
async def messageas_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _is_admin(update.effective_user.id):
        return await _deny(update, context)

    if len(context.args) < 2 or not context.args[0].lstrip("-").isdigit():
        await update.message.reply_text("Usage: /messageas <user_id> <message text>")
        return

    user_id = int(context.args[0])
    text = " ".join(context.args[1:])
    try:
        await context.bot.send_message(chat_id=user_id, text=text)
        await update.message.reply_text("✅ Sent.")
    except Exception as exc:
        await update.message.reply_text(f"⚠️ Couldn't send it: {exc}")


# /status -- uptime, hosting environment, any crashes since this process started, and active-user counts.
async def status_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _is_admin(update.effective_user.id):
        return await _deny(update, context)
    now = datetime.now(timezone.utc)
    users_hour = await asyncio.to_thread(count_active_users_since, now - timedelta(hours=1))
    users_since_start = await asyncio.to_thread(count_active_users_since, START_TIME)
    await update.message.reply_text(build_status_text(START_TIME, users_hour, users_since_start))


async def _blocked_list_text_and_kb(owner_id: int, lang: str):
    rows = await asyncio.to_thread(list_anon_blocks_with_conversations, owner_id)
    if not rows:
        return i18n.t(lang, "blocked_none"), None
    lines = [i18n.t(lang, "blocked_header")]
    kb = []
    for conversation_id, conv_numbers in rows:
        # By conversation id, never by the guest's Telegram id.
        if conv_numbers:
            joined = ", ".join(f"#{n}" for n in conv_numbers)
            line = i18n.t(lang, "blocked_guest_line", conversations=joined)
            button = i18n.t(lang, "blocked_unblock_button", conversations=joined)
        else:
            line = i18n.t(lang, "blocked_guest_line_unknown")
            button = i18n.t(lang, "blocked_unblock_button_unknown")
        lines.append(line)
        if conversation_id is not None:
            kb.append([InlineKeyboardButton(button, callback_data=f"aq_unblockg:{conversation_id}")])
    return "\n".join(lines), InlineKeyboardMarkup(kb) if kb else None


async def blocked_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    lang = await i18n.get_lang(update.effective_user.id, context)
    text, kb = await _blocked_list_text_and_kb(update.effective_user.id, lang)
    await update.message.reply_text(text, reply_markup=kb)


# ---- /conversations: an inbox's own list of its threads ----
CONVS_PREFIX = "aq_convs:"
CONV_CARD_PREFIX = "aq_conv:"
CONV_ARCH_PREFIX = "aq_arch:"
CONV_JUMP_PREFIX = "aq_jump:"


# How long ago, in whole units, with no date and no clock time in it.
def _ago(lang: str, when: str | None) -> str:
    if not when:
        return i18n.t(lang, "rel_now")
    try:
        seen = datetime.fromisoformat(when)
    except (TypeError, ValueError):
        return i18n.t(lang, "rel_now")
    if seen.tzinfo is None:
        seen = seen.replace(tzinfo=timezone.utc)
    seconds = max(0, int((datetime.now(timezone.utc) - seen).total_seconds()))
    if seconds < 90:
        return i18n.t(lang, "rel_now")
    if seconds < 3600:
        return i18n.t(lang, "rel_minutes", n=seconds // 60)
    if seconds < 86400:
        return i18n.t(lang, "rel_hours", n=seconds // 3600)
    return i18n.t(lang, "rel_days", n=seconds // 86400)


# The list message: what it says and what is under it.
async def _conversations_view(owner_id: int, lang: str, archived: bool, page: int):
    counts = await asyncio.to_thread(count_owner_conversation_states, owner_id)
    total = counts["archived"] if archived else counts["open"]
    pages = max(1, -(-total // CONVERSATIONS_PER_PAGE))
    page = max(0, min(page, pages - 1))
    rows = await asyncio.to_thread(
        list_owner_conversations, owner_id, archived,
        page * CONVERSATIONS_PER_PAGE, CONVERSATIONS_PER_PAGE,
    )

    text = (i18n.t(lang, "convs_title_archived" if archived else "convs_title") + "\n"
            + i18n.t(lang, "convs_summary_blocked" if counts["blocked"] else "convs_summary",
                     **counts))
    if not rows:
        text += "\n\n" + i18n.t(lang, "convs_empty_archived" if archived else "convs_empty_open")

    here = f"{1 if archived else 0}:{page}"
    kb = [
        [InlineKeyboardButton(
            i18n.t(lang, "convs_row_button", conv_number=row["conv_number"],
                   when=_ago(lang, row["last_activity_at"])),
            callback_data=f"{CONV_CARD_PREFIX}{row['id']}:{here}")]
        for row in rows
    ]
    if pages > 1:
        flag = 1 if archived else 0
        kb.append([
            InlineKeyboardButton(i18n.t(lang, "convs_prev"),
                                 callback_data=f"{CONVS_PREFIX}{flag}:{max(0, page - 1)}"),
            InlineKeyboardButton(i18n.t(lang, "convs_page", page=page + 1, pages=pages),
                                 callback_data=f"{CONVS_PREFIX}{flag}:{page}"),
            InlineKeyboardButton(i18n.t(lang, "convs_next"),
                                 callback_data=f"{CONVS_PREFIX}{flag}:{min(pages - 1, page + 1)}"),
        ])
    kb.append([InlineKeyboardButton(
        i18n.t(lang, "convs_show_open" if archived else "convs_show_archived"),
        callback_data=f"{CONVS_PREFIX}{0 if archived else 1}:0")])
    return text, InlineKeyboardMarkup(kb)


# One conversation, and the two things that can be done to it from here.
def _conversation_card(conv: dict, lang: str, archived: bool, page: int):
    is_archived = conv.get("archived_at") is not None
    text = i18n.t(lang, "conv_card", conv_number=conv["conv_number"],
                  started=_ago(lang, conv.get("started_at")),
                  when=_ago(lang, conv.get("last_activity_at")))
    if is_archived:
        text += "\n" + i18n.t(lang, "conv_card_archived",
                              archived=_ago(lang, conv.get("archived_at")))
    back = f"{1 if archived else 0}:{page}"
    kb = [
        [InlineKeyboardButton(i18n.t(lang, "conv_jump_button"),
                              callback_data=f"{CONV_JUMP_PREFIX}{conv['id']}")],
        [
            InlineKeyboardButton(
                i18n.t(lang, "conv_unarchive_button" if is_archived else "conv_archive_button"),
                callback_data=f"{CONV_ARCH_PREFIX}{conv['id']}:{0 if is_archived else 1}:{back}"),
            InlineKeyboardButton(i18n.t(lang, "conv_back_button"),
                                 callback_data=f"{CONVS_PREFIX}{back}"),
        ],
    ]
    return text, InlineKeyboardMarkup(kb)


# The conversation a card button names, if it is this user's to act on.
async def _owned_conversation(update, context, args, lang: str):
    conv = (await asyncio.to_thread(get_conversation, args[0])) if args else None
    if not conv or conv["owner_user_id"] != update.effective_user.id:
        await update.callback_query.answer(i18n.t(lang, "conv_gone"), show_alert=True)
        return None
    return conv


async def conversations_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    lang = await i18n.get_lang(update.effective_user.id, context)
    text, kb = await _conversations_view(update.effective_user.id, lang, False, 0)
    await update.message.reply_text(text, reply_markup=kb)


# Page turns and the Open/Archived switch, both of which are just "draw the list again with different arguments".
async def conversations_page_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    lang = await i18n.get_lang(update.effective_user.id, context)
    args = _callback_ints(query, 2)
    await query.answer()
    if args is None:
        return
    text, kb = await _conversations_view(
        update.effective_user.id, lang, bool(args[0]), args[1])
    await edit_in_place(query.message, context.bot, text, reply_markup=kb)


async def conversation_card_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    lang = await i18n.get_lang(update.effective_user.id, context)
    args = _callback_ints(query, 3)
    conv = await _owned_conversation(update, context, args, lang)
    if conv is None:
        return
    await query.answer()
    text, kb = _conversation_card(conv, lang, bool(args[1]), args[2])
    await edit_in_place(query.message, context.bot, text, reply_markup=kb)


# Filing, and nothing more.
async def conversation_archive_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    lang = await i18n.get_lang(update.effective_user.id, context)
    args = _callback_ints(query, 4)
    conv = await _owned_conversation(update, context, args, lang)
    if conv is None:
        return
    archive = bool(args[1])
    await asyncio.to_thread(set_conversation_archived, conv["id"],
                            update.effective_user.id, archive)
    await query.answer(i18n.t(lang, "conv_archived_answer" if archive
                              else "conv_unarchived_answer"))
    conv["archived_at"] = datetime.now(timezone.utc).isoformat() if archive else None
    text, kb = _conversation_card(conv, lang, bool(args[2]), args[3])
    await edit_in_place(query.message, context.bot, text, reply_markup=kb)


# /archive -- the same filing /conversations does, without the walk to it.
ARCH_CMD_PREFIX = "aq_archcmd:"


async def archive_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.message
    user_id = update.effective_user.id
    lang = await i18n.get_lang(user_id, context)
    target = message.reply_to_message
    if target is None:
        await message.reply_text(i18n.t(lang, "archive_needs_reply"))
        return

    conversation_id = await asyncio.to_thread(
        get_conversation_for_relay, message.chat_id, target.message_id)
    conv = (await asyncio.to_thread(get_conversation, conversation_id)
            if conversation_id else None)
    if not conv or user_id not in (conv["owner_user_id"], conv["follower_user_id"]):
        await message.reply_text(i18n.t(lang, "which_unknown"))
        return
    if conv["owner_user_id"] != user_id:
        await message.reply_text(i18n.t(lang, "archive_not_owner"))
        return
    if conv.get("archived_at"):
        await message.reply_text(
            i18n.t(lang, "archive_already", conv_number=conv["conv_number"]))
        return

    await message.reply_text(
        i18n.t(lang, "archive_confirm", conv_number=conv["conv_number"]),
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton(
                i18n.t(lang, "archive_button_yes", conv_number=conv["conv_number"]),
                callback_data=f"{ARCH_CMD_PREFIX}{conv['id']}:1"),
            InlineKeyboardButton(i18n.t(lang, "archive_button_no"),
                                 callback_data=f"{ARCH_CMD_PREFIX}{conv['id']}:0"),
        ]]),
    )


# The answer to that question.
async def archive_command_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    user_id = update.effective_user.id
    lang = await i18n.get_lang(user_id, context)
    try:
        conv_id, archive = (int(part) for part in query.data.split(":")[1:3])
    except (ValueError, IndexError):
        await query.answer()
        return
    await query.answer()
    if not archive:
        await edit_in_place(query.message, context.bot, i18n.t(lang, "archive_kept"))
        return

    conv = await asyncio.to_thread(get_conversation, conv_id)
    if not conv or conv["owner_user_id"] != user_id:
        await edit_in_place(query.message, context.bot, i18n.t(lang, "conv_gone"))
        return
    if conv.get("archived_at"):
        await edit_in_place(query.message, context.bot,
                            i18n.t(lang, "archive_already", conv_number=conv["conv_number"]))
        return
    await asyncio.to_thread(set_conversation_archived, conv["id"], user_id, True)
    await edit_in_place(query.message, context.bot,
                        i18n.t(lang, "archive_done", conv_number=conv["conv_number"]))


# A message pointing at an older one, and a relay row saying which conversation it belongs to.
async def _send_bookmark(bot, chat_id: int, conversation_id: int, text: str, anchor: int):
    try:
        sent = await bot.send_message(chat_id=chat_id, text=text, reply_to_message_id=anchor)
    except BadRequest:
        sent = await bot.send_message(chat_id=chat_id, text=text)
    live_message.bump(sent.chat_id, sent.message_id)
    await asyncio.to_thread(record_anon_relays, chat_id, [sent.message_id], conversation_id)
    return sent


async def conversation_jump_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    lang = await i18n.get_lang(update.effective_user.id, context)
    args = _callback_ints(query, 1)
    conv = await _owned_conversation(update, context, args, lang)
    if conv is None:
        return
    await query.answer()
    chat_id = query.message.chat_id
    anchor = await asyncio.to_thread(first_relay_message, chat_id, conv["id"])
    if anchor is None:
        # Everything from this conversation has been pruned, so there is nothing left in the chat to point at.
        await context.bot.send_message(
            chat_id=chat_id,
            text=i18n.t(lang, "jump_no_anchor", conv_number=conv["conv_number"],
                        days=RELAY_RETENTION_DAYS),
        )
        return
    await _send_bookmark(context.bot, chat_id, conv["id"],
                         i18n.t(lang, "jump_bookmark", conv_number=conv["conv_number"]),
                         anchor)


async def which_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.message
    user_id = update.effective_user.id
    lang = await i18n.get_lang(user_id, context)
    target = message.reply_to_message
    if target is None:
        await message.reply_text(i18n.t(lang, "which_needs_reply"))
        return

    conversation_id = await asyncio.to_thread(
        get_conversation_for_relay, message.chat_id, target.message_id)
    conv = (await asyncio.to_thread(get_conversation, conversation_id)
            if conversation_id else None)
    if not conv or user_id not in (conv["owner_user_id"], conv["follower_user_id"]):
        await message.reply_text(i18n.t(lang, "which_unknown"))
        return

    if conv["owner_user_id"] == user_id:
        await message.reply_text(
            i18n.t(lang, "which_owner", conv_number=conv["conv_number"]), do_quote=True)
        return

    anchor = await asyncio.to_thread(first_relay_message, message.chat_id, conv["id"])
    if anchor is None:
        await message.reply_text(
            i18n.t(lang, "which_follower_no_anchor",
                   started=_ago(lang, conv.get("started_at"))), do_quote=True)
        return
    await _send_bookmark(context.bot, message.chat_id, conv["id"],
                         i18n.t(lang, "which_follower"), anchor)


# ---- the Reply / Block buttons under an incoming message ----
# The `count` numeric fields after the prefix in a button's callback_data.
def _callback_ints(query, count: int) -> "list[int] | None":
    _, _, tail = (query.data or "").partition(":")
    parts = tail.split(":")
    if len(parts) != count:
        return None
    try:
        return [int(part) for part in parts]
    except ValueError:
        return None


# The conversation id out of a single-field button, or None.
def _conversation_arg(query) -> int | None:
    args = _callback_ints(query, 1)
    return args[0] if args else None


async def reply_button_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    user_id = update.effective_user.id
    lang = await i18n.get_lang(user_id, context)
    conversation_id = _conversation_arg(query)
    conv = (await asyncio.to_thread(get_conversation, conversation_id)
            if conversation_id is not None else None)
    if not conv or user_id not in (conv["owner_user_id"], conv["follower_user_id"]):
        await query.answer(i18n.t(lang, "not_your_conversation"), show_alert=True)
        return

    await query.answer(i18n.t(lang, "reply_button_hint"), show_alert=True)


async def block_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    lang = await i18n.get_lang(update.effective_user.id, context)
    conversation_id = _conversation_arg(query)
    conv = (await asyncio.to_thread(get_conversation, conversation_id)
            if conversation_id is not None else None)
    if not conv or conv["owner_user_id"] != update.effective_user.id:
        await query.answer(i18n.t(lang, "not_your_conversation"), show_alert=True)
        return

    await asyncio.to_thread(set_anon_blocked, conv["owner_user_id"], conv["follower_user_id"], True)
    # One tap, one answer.
    await query.answer(i18n.t(lang, "blocked_answer"), show_alert=False)
    kb = InlineKeyboardMarkup(
        [[InlineKeyboardButton(
            i18n.t(lang, "unblock_button_labelled", conv_number=conv["conv_number"]),
            callback_data=f"aq_unblockc:{conversation_id}",
        )], [_report_button(conversation_id, lang)]]
    )
    try:
        await query.edit_message_reply_markup(reply_markup=kb)
    except BadRequest:
        pass


async def unblock_from_conversation_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    lang = await i18n.get_lang(update.effective_user.id, context)
    conversation_id = _conversation_arg(query)
    conv = (await asyncio.to_thread(get_conversation, conversation_id)
            if conversation_id is not None else None)
    if not conv or conv["owner_user_id"] != update.effective_user.id:
        await query.answer(i18n.t(lang, "not_your_conversation"), show_alert=True)
        return

    await asyncio.to_thread(set_anon_blocked, conv["owner_user_id"], conv["follower_user_id"], False)
    await query.answer(i18n.t(lang, "unblocked_answer"))
    try:
        await query.edit_message_reply_markup(reply_markup=_incoming_keyboard(conversation_id, lang))
    except BadRequest:
        pass


# The /blocked list's own Undo.
async def unblock_from_list_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    lang = await i18n.get_lang(update.effective_user.id, context)
    conversation_id = _conversation_arg(query)
    owner_id = update.effective_user.id
    conv = (await asyncio.to_thread(get_conversation, conversation_id)
            if conversation_id is not None else None)
    if not conv or conv["owner_user_id"] != owner_id:
        await query.answer(i18n.t(lang, "not_your_conversation"), show_alert=True)
        return
    await asyncio.to_thread(set_anon_blocked, owner_id, conv["follower_user_id"], False)
    await query.answer(i18n.t(lang, "unblocked_answer"))
    text, kb = await _blocked_list_text_and_kb(owner_id, lang)
    await edit_in_place(query.message, context.bot, text, reply_markup=kb)


# ---- reports and bars ----
# A report goes to the operator with the message, through ManagerBot, without showing either account.
BAR_CACHE_SECONDS = 30.0
_bars: dict = {"at": float("-inf"), "ids": frozenset()}
# What a barred account can still do: read what is held and the rules, and erase. Payments go through too (bar_gate), so
# money is never taken without its credit.
OPEN_TO_BARRED = ("/privacy", "/terms", "/deletemydata")


async def _barred_ids(fresh: bool = False) -> "frozenset[int]":
    if fresh or time.monotonic() - _bars["at"] > BAR_CACHE_SECONDS:
        _bars["ids"] = frozenset(await asyncio.to_thread(banned_ids))
        _bars["at"] = time.monotonic()
    return _bars["ids"]


def _command_of(message) -> str:
    words = (message.text or "").split(maxsplit=1)
    return words[0].split("@", 1)[0].lower() if words else ""


# Before every handler but the activity count and the flood gate (main()): a barred account is answered once with what
# it can still do, and the update goes no further. The operator is never barred, except an operator's account in user
# view, which a bar treats as anybody's.
async def bar_gate(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if user is None or _is_admin(user.id) or update.pre_checkout_query is not None:
        return
    message, query = update.message, update.callback_query
    if message is not None and (message.successful_payment is not None
                                or _command_of(message) in OPEN_TO_BARRED):
        return
    if query is not None and (query.data or "").startswith(ERASE_PREFIX):
        return
    try:
        barred = user.id in await _barred_ids()
    except Exception:
        logger.warning("The bar list could not be read; this update goes through", exc_info=True)
        return
    if not barred:
        return
    # The answer may fail (a burst of messages meets Telegram's limit); the update stops here all the same.
    try:
        lang = await i18n.get_lang(user.id, context)
        if message is not None:
            await message.reply_text(i18n.t(lang, "banned_notice"))
        elif query is not None:
            await query.answer(i18n.t(lang, "banned_notice"), show_alert=True)
    except Exception as exc:
        logger.info("A barred account could not be told so (%s)", type(exc).__name__)
    raise ApplicationHandlerStop


# The conversation and the other side of it, for a message in the reporter's own chat.
def _report_target(user_id: int, chat_id: int, message_id: int) -> "tuple[dict, int] | str":
    row = get_relay_row(chat_id, message_id) if chat_id == user_id else None
    conversation = get_conversation(row["conversation_id"]) if row else None
    if not conversation or user_id not in (conversation["owner_user_id"], conversation["follower_user_id"]):
        return "msgreport_gone"
    if user_id == conversation["owner_user_id"]:
        other = conversation["follower_user_id"]
    else:
        other = conversation["owner_user_id"]
    return "msgreport_own" if other == user_id else (conversation, other)


# What is stored of the reported message.
def _report_content(message) -> dict:
    content = {"kind": "text", "text": words_of(message) or message.text or message.caption or ""}
    for kind in report_cards.KINDS:
        media = getattr(message, kind, None)
        if media:
            media = media[-1] if kind == "photo" else media
            content.update(kind=kind, file_id=media.file_id)
            break
    return content


def _report_choice_keyboard(lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(i18n.t(lang, "msgreport_send_message"), callback_data="aq_repok:0")],
        [InlineKeyboardButton(i18n.t(lang, "msgreport_send_conversation"), callback_data="aq_repok:1")],
        [InlineKeyboardButton(i18n.t(lang, "msgreport_cancel_button"), callback_data="aq_repno")],
    ])


# Whether the message is the person's own.
def _sent_by(message, user_id: int) -> bool:
    sender = getattr(message, "from_user", None)
    return sender is not None and sender.id == user_id


# The notice, as a reply to the message, with the three choices.
async def _offer_report(update: Update, context: ContextTypes.DEFAULT_TYPE, lang: str, target) -> "str | None":
    user_id = update.effective_user.id
    if _sent_by(target, user_id):
        return "msgreport_own"
    found = await asyncio.to_thread(_report_target, user_id, target.chat.id, target.message_id)
    if isinstance(found, str):
        return found
    await context.bot.send_message(
        chat_id=target.chat.id, text=i18n.t(lang, "msgreport_notice", days=REPORT_RETENTION_DAYS),
        reply_to_message_id=target.message_id, reply_markup=_report_choice_keyboard(lang),
    )
    return None


async def report_button_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    lang = await i18n.get_lang(update.effective_user.id, context)
    refusal = await _offer_report(update, context, lang, query.message) if query.message else "msgreport_gone"
    if refusal:
        await query.answer(i18n.t(lang, refusal), show_alert=True)
    else:
        await query.answer()


# The message replied to, or None.
def _replied_to(message):
    target = message.reply_to_message
    if (target is not None and getattr(message, "is_topic_message", False)
            and target.message_id == message.message_thread_id):
        return None
    return target


# /report as a reply, for messages relayed before the button existed, and for a person who reaches for a command.
async def report_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.message
    lang = await i18n.get_lang(update.effective_user.id, context)
    target = _replied_to(message)
    if target is None:
        await message.reply_text(i18n.t(lang, "msgreport_how"))
        return
    refusal = await _offer_report(update, context, lang, target)
    if refusal:
        await message.reply_text(i18n.t(lang, refusal))


# The notice is edited, not answered below it: its buttons must not stay to be pressed again.
async def _settle_notice(query, text: str) -> None:
    try:
        await query.edit_message_text(text)
    except BadRequest:
        pass


async def report_choice_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    user_id = update.effective_user.id
    lang = await i18n.get_lang(user_id, context)
    notice = query.message
    target = notice.reply_to_message if notice is not None else None
    if target is None:
        await query.answer(i18n.t(lang, "msgreport_gone"), show_alert=True)
        return
    if _sent_by(target, user_id):
        found = "msgreport_own"
    else:
        found = await asyncio.to_thread(_report_target, user_id, target.chat.id, target.message_id)
    await query.answer()
    if isinstance(found, str):
        await _settle_notice(query, i18n.t(lang, found))
        return
    conversation, reported = found
    whole = query.data == "aq_repok:1"
    content = _report_content(target)
    saved = await asyncio.to_thread(save_report, user_id, reported, conversation["id"], target.message_id,
                                    content, whole)
    if saved == "limit":
        await _settle_notice(query, i18n.t(lang, "msgreport_limit", limit=REPORTS_PER_DAY))
        return
    if isinstance(saved, str):
        await _settle_notice(query, i18n.t(lang, "msgreport_already"))
        return
    await _settle_notice(query, i18n.t(lang, "msgreport_sent"))
    ids = await asyncio.to_thread(conversation_message_ids, target.chat.id, conversation["id"]) if whole else []
    report = await asyncio.to_thread(get_report, saved["id"])
    if report is not None:
        await _tell_operators(context, report, ids)


async def report_cancel_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    lang = await i18n.get_lang(update.effective_user.id, context)
    await query.answer()
    await _settle_notice(query, i18n.t(lang, "msgreport_cancelled"))


def _when(stamp: str) -> str:
    return (stamp or "")[:16].replace("T", " ")


def _times(count: int) -> str:
    return "once" if count == 1 else f"{count} times"


# No account, name or link: the operator bars a side without seeing whose it is.
def _report_card(report: dict, patterns: dict, holder_reported: bool, whole: int) -> str:
    reported, reporter = ("the inbox holder", "the guest") if holder_reported else ("the guest", "the inbox holder")
    content = report["content"]
    kind, text = content.get("kind") or "text", (content.get("text") or "").strip()
    lines = [
        f"⚠️ <b>AnonBot report #{report['id']}</b> · {_when(report['reported_at'])} UTC",
        f"Reported: {reported}. Reported {_times(patterns['times_reported'])} in all, by "
        f"{patterns['reporters']} account(s) in {REPORT_RETENTION_DAYS} days.",
        f"Reporter: {reporter}. {patterns['filed']} report(s) sent in {REPORT_RETENTION_DAYS} days, against "
        f"{patterns['filed_against']} account(s); reported {_times(patterns['reporter_times_reported'])}.",
    ]
    if whole:
        lines.append("The whole conversation follows." if whole <= REPORT_READ_MAX
                     else f"The newest {REPORT_READ_MAX} messages of the conversation follow.")
    lines.append("The message:" if kind == "text" else f"The message, a {_kind_name(kind)}:")
    if text:
        lines.append(quote(text[:3000]))
    return "\n".join(lines)


def _kind_name(kind: str) -> str:
    return {"video_note": "video message", "voice": "voice message", "audio": "sound file"}.get(kind, kind)


async def _bar_state(reporter: int, reported: int, fresh: bool = False) -> "set[str]":
    barred = await _barred_ids(fresh)
    return {who for who, person in (("d", reported), ("r", reporter)) if person in barred}


# The card as a part to show (shared/report_cards.py), and the file it carries, if any.
async def _card_part(report: dict, whole: int = 0) -> "tuple[dict, str | None]":
    reporter, reported = report["reporter"], report["reported"]
    patterns = await asyncio.to_thread(report_patterns, reporter, reported)
    conversation = await asyncio.to_thread(get_conversation, report["conversation_id"]) or {}
    part = {"report": report["id"], "kind": report["content"].get("kind"),
            "text": _report_card(report, patterns, reported == conversation.get("owner_user_id"), whole),
            "barred": sorted(await _bar_state(reporter, reported, True))}
    return part, report["content"].get("file_id")


# ---- the whole conversation ----
REPORT_READ_MAX = 100
REPORT_FILES_MAX = 10
REPORT_PAGE_CHARS = 3500


async def _read_message(bot, chat_id: int, message_id: int):
    for _ in range(5):
        try:
            seen = await bot.forward_message(chat_id=chat_id, from_chat_id=chat_id, message_id=message_id,
                                             disable_notification=True)
            break
        except RetryAfter as exc:
            await asyncio.sleep(_seconds(exc.retry_after) + 1)
        except (BadRequest, Forbidden):
            # Deleted since, or nothing Telegram forwards.
            return None
        except TelegramError:
            await asyncio.sleep(1)
    else:
        return None
    try:
        await bot.delete_message(chat_id=chat_id, message_id=seen.message_id)
    except TelegramError:
        logger.warning("A message read for a report could not be taken back out of the chat", exc_info=True)
    return seen


def _seconds(value) -> float:
    return value.total_seconds() if isinstance(value, timedelta) else float(value)


# (whether the reporter wrote it, its words, its kind, its file id) or None for a line that is the bot's own (a header
# above a file, "This chat is anonymous", a bookmark).
def _said(message, bot_id: int) -> "tuple[bool, str, str, str | None] | None":
    sender = getattr(getattr(message, "forward_origin", None), "sender_user", None)
    own = sender is None or sender.id != bot_id
    content = _report_content(message)
    words = (message.text or message.caption or "") if own else words_of(message)
    if content["kind"] == "text" and not words:
        return None
    return own, words, content["kind"], content.get("file_id")


# The conversation as parts: a quote per message under the side that wrote it, and each file as itself.
def _conversation_parts(report_id: int, said: list, holder_reports: bool) -> "list[tuple[dict, str | None]]":
    parts, lines, room, files, last = [], [], REPORT_PAGE_CHARS, 0, None

    def part(text, kind=None):
        return {"report": report_id, "text": text, "kind": kind, "barred": None}

    def turn_page():
        nonlocal lines, room, last
        if lines:
            parts.append((part("\n".join(lines)), None))
        lines, room, last = [], REPORT_PAGE_CHARS, None

    for own, words, kind, file_id in said:
        name = "Inbox holder" if own == holder_reports else "Guest"
        if file_id is not None and files < REPORT_FILES_MAX:
            files += 1
            turn_page()
            text = f"<b>{name}</b>, a {_kind_name(kind)}:"
            parts.append((part(text + ("\n" + quote(words[:REPORT_PAGE_CHARS]) if words else ""), kind), file_id))
            continue
        if file_id is not None:
            words = f"[a {_kind_name(kind)}] {words}".strip()
        for start in range(0, len(words), REPORT_PAGE_CHARS):
            piece = words[start:start + REPORT_PAGE_CHARS]
            if len(piece) + len(name) + 2 > room:
                turn_page()
            if name != last:
                lines.append(f"<b>{name}</b>:")
                last = name
            lines.append(quote(piece))
            room -= len(piece) + len(name) + 2
    turn_page()
    return parts


# A file larger than this is named and not passed on to ManagerBot: it would go through the database.
REPORT_FILE_BYTES = 10 * 1024 * 1024


# One part to ManagerBot (family_link.hand_to_manager), or to every operator from this bot.
async def _show_part(context, part: dict, file_id: "str | None", number: int, through_manager: bool) -> None:
    if not through_manager:
        for admin in ADMIN_IDS:
            try:
                await report_cards.show(context.bot, admin, part, file_id)
            except TelegramError as exc:
                logger.warning("Report #%s could not be shown in full to an operator: %s", part["report"], exc)
        return
    data = name = None
    if file_id:
        try:
            file = await context.bot.get_file(file_id)
            if (file.file_size or 0) <= REPORT_FILE_BYTES:
                data = bytes(await file.download_as_bytearray())
                name = (file.file_path or "").rsplit("/", 1)[-1] or None
        except TelegramError as exc:
            logger.warning("A file of report #%s could not be fetched: %s", part["report"], exc)
        if data is None:
            part = {**part, "text": part["text"] + "\n(The file is too large to pass on, or could not be fetched.)"}
    await asyncio.to_thread(family_link.hand_to_manager, report_cards.SHOW, f"{part['report']}.{number}",
                            json.dumps(part, ensure_ascii=False), name, data)


async def _tell_operators(context, report: dict, message_ids: "list[int]") -> None:
    card, file_id = await _card_part(report, len(message_ids))
    try:
        through = await asyncio.to_thread(family_link.manager_takes, report_cards.SHOW)
        if through:
            await _show_part(context, card, file_id, 0, True)
    except Exception:
        logger.warning("Report #%s could not be handed to ManagerBot", report["id"], exc_info=True)
        through = False
    where = "in ManagerBot's chat" if through else "in AnonBot's chat"
    family_link.report_event_soon(
        "info" if through else "warning", "anon_report",
        f"A message was reported in AnonBot: report #{report['id']}, {where}. /reports in AnonBot lists the latest.",
        keep=True,
    )
    if not through:
        await _show_part(context, card, file_id, 0, False)
    if not message_ids:
        return
    said = []
    for message_id in message_ids[-REPORT_READ_MAX:]:
        seen = await _read_message(context.bot, report["reporter"], message_id)
        found = _said(seen, context.bot.id) if seen is not None else None
        if found:
            said.append(found)
    conversation = await asyncio.to_thread(get_conversation, report["conversation_id"]) or {}
    parts = _conversation_parts(report["id"], said, report["reporter"] == conversation.get("owner_user_id"))
    for number, (part, file_id) in enumerate(parts, 1):
        await _show_part(context, part, file_id, number, through)


# Bars a side of a report, or lifts the bar.
async def _bar_side(barring: bool, report_id: int, side: str) -> "tuple[str, set[str] | None]":
    report = await asyncio.to_thread(get_report, report_id)
    if report is None:
        return (f"Report #{report_id} is gone: reports are kept {REPORT_RETENTION_DAYS} days, and erased with "
                "/deletemydata. A bar is lifted with /bans in AnonBot.", None)
    person = report["reported"] if side == "d" else report["reporter"]
    await asyncio.to_thread(set_banned, person, barring, report_id if barring else None)
    return (f"{'Barred from AnonBot' if barring else 'Bar lifted'}: {report_cards.SIDES[side]} of report #{report_id}.",
            await _bar_state(report["reporter"], report["reported"], True))


# The bar buttons on a card shown here.
async def bar_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    asked = report_cards.pressed(*(query.data or "").removeprefix("aq_").split(":"))
    if update.effective_user.id not in ADMIN_IDS or asked is None:
        await query.answer()
        return
    done, barred = await _bar_side(*asked)
    await query.answer(done, show_alert=barred is None)
    if barred is None:
        return
    try:
        await query.edit_message_reply_markup(reply_markup=report_cards.keyboard(asked[1], barred))
    except BadRequest:
        pass


# The same buttons pressed in ManagerBot.
async def _bus_bar(context, args):
    asked = report_cards.pressed(*args) if len(args) == 3 else None
    if asked is None:
        return "Usage: bar <ban|unban> <report number> <d|r>", None, None
    done, barred = await _bar_side(*asked)
    return done, None if barred is None else "".join(sorted(barred)), None


# The ten latest, newest first, with a short preview each and a button that shows the card again.
async def reports_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _is_admin(update.effective_user.id):
        return await _deny(update, context)
    reports = await asyncio.to_thread(list_reports, 10)
    if not reports:
        await update.message.reply_text(f"No reports in the last {REPORT_RETENTION_DAYS} days.")
        return
    lines, buttons = [f"The latest {len(reports)} report(s), newest first. A button shows one in full."], []
    for report in reports:
        content = report["content"]
        text = " ".join((content.get("text") or "").split())
        kind = content.get("kind") or "text"
        preview = html.escape(text[:80] + ("…" if len(text) > 80 else "")) if text else f"a {_kind_name(kind)}"
        whole = " · whole conversation" if report["whole_conversation"] else ""
        lines.append(f"#{report['id']} · {_when(report['reported_at'])}{whole}: {preview}")
        buttons.append(InlineKeyboardButton(f"#{report['id']}", callback_data=f"aq_card:{report['id']}"))
    rows = [buttons[start:start + 5] for start in range(0, len(buttons), 5)]
    await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML,
                                    reply_markup=InlineKeyboardMarkup(rows), **NO_PREVIEW)


async def report_card_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    report_id = _conversation_arg(query)
    report = (await asyncio.to_thread(get_report, report_id)
              if update.effective_user.id in ADMIN_IDS and report_id is not None else None)
    if report is None:
        await query.answer()
        return
    await query.answer()
    part, file_id = await _card_part(report)
    await report_cards.show(context.bot, query.message.chat.id, part, file_id)


# Every bar, newest first, numbered, each with a button that lifts it.
BANS_SHOWN = 50


async def _bans_view() -> "tuple[str, InlineKeyboardMarkup | None]":
    bans = (await asyncio.to_thread(list_bans))[:BANS_SHOWN]
    if not bans:
        return "No account is barred from AnonBot.", None
    lines, rows = ["Barred from AnonBot:"], []
    for number, ban in enumerate(bans, 1):
        source = f"report #{ban['report_id']}" if ban["report_id"] else f"by id {ban['user_id']}"
        lines.append(f"{number}. since {ban['banned_at'][:10]} · {source}")
        rows.append(InlineKeyboardButton(f"↩️ Lift {number}", callback_data=f"aq_lift:{ban['user_id']}"))
    return "\n".join(lines), InlineKeyboardMarkup([rows[start:start + 3] for start in range(0, len(rows), 3)])


async def bans_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _is_admin(update.effective_user.id):
        return await _deny(update, context)
    text, keyboard = await _bans_view()
    await update.message.reply_text(text, reply_markup=keyboard)


async def lift_bar_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    person = _conversation_arg(query)
    if update.effective_user.id not in ADMIN_IDS or person is None:
        await query.answer()
        return
    changed = await asyncio.to_thread(set_banned, person, False)
    await _barred_ids(fresh=True)
    await query.answer("Bar lifted." if changed else "That bar was lifted already.")
    text, keyboard = await _bans_view()
    try:
        await query.edit_message_text(text, reply_markup=keyboard)
    except BadRequest:
        pass


# /ban and /unban by Telegram id, for an account the operator knows without a report, or one whose report is gone.
async def _set_bar_command(update: Update, context: ContextTypes.DEFAULT_TYPE, barring: bool):
    if not _is_admin(update.effective_user.id):
        return await _deny(update, context)
    command = "ban" if barring else "unban"
    if len(context.args) != 1 or not context.args[0].isdigit():
        await update.message.reply_text(f"Usage: /{command} <user_id>")
        return
    person = int(context.args[0])
    changed = await asyncio.to_thread(set_banned, person, barring)
    await _barred_ids(fresh=True)
    if barring:
        await update.message.reply_text(f"Barred from AnonBot: {person}." if changed else f"{person} was barred already.")
    else:
        await update.message.reply_text(f"Bar lifted: {person}." if changed else f"{person} was not barred.")


async def ban_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _set_bar_command(update, context, True)


async def unban_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _set_bar_command(update, context, False)


# ---- the reply requirement ----
# The words are never stored, only which messages belong together.
async def _refuse_unaddressed(update, context, lang: str, routing: dict) -> None:
    active, owned = routing["active"], routing["owned"]
    anchor = routing.get("active_anchor")

    if active and not owned:
        # One possible destination, so the refusal can name it and point at it.
        opening = active.get("follower_first_msg_at") is None
        text = i18n.t(lang, "must_reply_opening" if opening else "must_reply")
    else:
        text = i18n.t(lang, "must_reply_ambiguous")
        anchor = None

    if anchor is not None:
        try:
            await context.bot.send_message(
                chat_id=update.effective_chat.id, text=text,
                reply_to_message_id=anchor,
            )
            return
        except BadRequest:
            # The message it wanted to point at has been deleted.
            pass
    await update.message.reply_text(text, do_quote=True)


# ---- the actual message routing: inbox holder replies vs. follower questions ----
# An album is several updates, not one.
_ALBUM_WINDOW = 20
# media_group_id -> (conversation_id, when the first part was seen)
_albums: "dict[str, tuple[int, float]]" = {}


def _album_group(message) -> str | None:
    return getattr(message, "media_group_id", None) or None


def _album_prune(now: float) -> None:
    for key, (_, seen) in list(_albums.items()):
        if now - seen > _ALBUM_WINDOW:
            del _albums[key]


# The conversation an earlier part of this album already went to.
def _album_route(message) -> int | None:
    group = _album_group(message)
    if not group:
        return None
    _album_prune(datetime.now(timezone.utc).timestamp())
    known = _albums.get(group)
    return known[0] if known else None


# Note where this album is going.
def _album_remember(message, conversation_id: int) -> bool:
    group = _album_group(message)
    if not group:
        return False
    now = datetime.now(timezone.utc).timestamp()
    _album_prune(now)
    seen = group in _albums
    _albums[group] = (conversation_id, _albums[group][1] if seen else now)
    return seen


# Whether an announced update means this message should not be relayed now.
async def _refuse_if_updating(message, lang: str, user_id: int, chat_id: int) -> bool:
    refusal = await refuse_new_work(lang, user_id, chat_id)
    if refusal:
        await message.reply_text(refusal)
        return True
    return False


# Which message in the receiving chat the delivered copy hangs under.
def _anchor_for(peer_anchor: "int | None", conv: dict, newest_key: str) -> "int | None":
    if peer_anchor is not None:
        return peer_anchor
    return conv.get(newest_key)


# `message` is normally the one that just arrived; the Send-it-anyway button passes the earlier, held one instead.
async def _deliver_follower_message(update: Update, context: ContextTypes.DEFAULT_TYPE, active: dict,
                                    message=None, peer_anchor: int | None = None):
    message = message or update.message
    follower = update.effective_user
    owner_id = active["owner_user_id"]
    follower_lang = await i18n.get_lang(follower.id, context)
    quiet = _album_remember(message, active["id"])

    if not quiet:
        wait = message_allowed(follower.id)
        if wait:
            await message.reply_text(i18n.t(follower_lang, "too_fast", seconds=wait))
            return
        if await _refuse_if_updating(message, follower_lang, follower.id, message.chat_id):
            return

    blocked, inbox_exists, owner_lang = await asyncio.to_thread(
        get_delivery_context, owner_id, follower.id
    )
    if blocked:
        await message.reply_text(i18n.t(follower_lang, "delivery_blocked"))
        return
    if not inbox_exists:
        await message.reply_text(i18n.t(follower_lang, "inbox_gone"))
        return

    owner_lang = owner_lang or "en"
    header = None if quiet else i18n.t(owner_lang, "incoming_header", conv_number=active["conv_number"])
    kb = None if quiet else _incoming_keyboard(active["id"], owner_lang)

    try:
        sent = await relay_content(
            context.bot, message, owner_id,
            reply_to_message_id=_anchor_for(peer_anchor, active, "last_owner_msg_id"),
            reply_markup=kb, header=header, footer=None if quiet else i18n.t(owner_lang, "swipe_to_reply"),
        )
    except Forbidden:
        await message.reply_text(i18n.t(follower_lang, "delivery_forbidden"))
        return
    except BadRequest as exc:
        logger.exception("Failed relaying follower message")
        await message.reply_text(i18n.t(follower_lang, "delivery_failed", error=exc))
        return

    note_stat("anon_relay", "to_inbox")
    await asyncio.to_thread(
        record_relay_and_touch, active["id"],
        owner_id, [m.message_id for m in sent],
        message.chat_id, [message.message_id],
        sent[-1].message_id, message.message_id,
    )

    opening_line = None
    if active.get("follower_first_msg_at") is None:
        opening_line = await asyncio.to_thread(mark_follower_opened, active["id"], message.chat_id)

    # One confirmation per album, not one per photo.
    if not quiet:
        await message.reply_text(i18n.t(follower_lang, "sent_confirmation"))
    if opening_line:
        try:
            await context.bot.edit_message_reply_markup(message.chat_id, opening_line, reply_markup=None)
        except BadRequest:
            pass


# No donation nudge on this side.
async def _deliver_owner_reply(update: Update, context: ContextTypes.DEFAULT_TYPE, conversation_id: int,
                               peer_anchor: int | None = None):
    message = update.message
    owner = update.effective_user
    owner_lang = await i18n.get_lang(owner.id, context)
    conv = await asyncio.to_thread(get_conversation, conversation_id)
    if not conv or conv["owner_user_id"] != owner.id:
        # anon_relay rows for a chat are only ever written for that chat's real inbox holder, so this shouldn't normally
        # trip.
        await message.reply_text(i18n.t(owner_lang, "reply_no_match"))
        return

    quiet = _album_remember(message, conversation_id)
    if not quiet:
        wait = message_allowed(owner.id)
        if wait:
            await message.reply_text(i18n.t(owner_lang, "too_fast", seconds=wait))
            return
        if await _refuse_if_updating(message, owner_lang, owner.id, message.chat_id):
            return

    follower_id = conv["follower_user_id"]
    follower_lang = await asyncio.to_thread(get_user_language, follower_id) or "en"
    try:
        sent = await relay_content(
            context.bot, message, follower_id,
            reply_to_message_id=_anchor_for(peer_anchor, conv, "last_follower_msg_id"),
            # The guest sees no number: it is the inbox holder's own.
            header=None if quiet else i18n.t(follower_lang, "incoming_header_follower"),
            footer=None if quiet else i18n.t(follower_lang, "swipe_to_reply"),
            reply_markup=None if quiet else _follower_keyboard(conversation_id, follower_lang),
        )
    except Forbidden:
        await message.reply_text(i18n.t(owner_lang, "reply_forbidden"))
        return
    except BadRequest as exc:
        logger.exception("Failed relaying the inbox holder's reply")
        await message.reply_text(i18n.t(owner_lang, "reply_failed", error=exc))
        return

    note_stat("anon_relay", "reply")
    await asyncio.to_thread(
        record_relay_and_touch, conversation_id,
        owner.id, [message.message_id],
        follower_id, [m.message_id for m in sent],
        message.message_id, sent[-1].message_id,
    )

    if not quiet:
        await message.reply_text(i18n.t(owner_lang, "delivered_confirmation"))
    # Once per conversation, on the inbox holder's first answer in it -- not once per message. maybe_donation_nudge
    # counts the times it is called, and in the other bots one call is one whole conversion or download.
    if conv.get("last_owner_msg_id") is None:
        nudge = await maybe_donation_nudge(
            owner.id, owner_lang, context, message.chat_id)
        if nudge:
            await message.reply_text(nudge)


# **/export -- removed.
async def export_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    lang = await i18n.get_lang(update.effective_user.id, context)
    await update.message.reply_text(i18n.t(lang, "export_removed"))


# Everything this bot could be waiting on.
async def _cancel_items(update: Update, context: ContextTypes.DEFAULT_TYPE, lang: str) -> list[CancelItem]:
    items = cancel_items(context, lang)
    if await asyncio.to_thread(get_active_conversation_for_follower, update.effective_user.id):
        items.append(CancelItem("anon_session",
                                i18n.t(lang, "cancel_item_anon_session"),
                                i18n.t(lang, "cancel_button_anon_session")))
    return items


# Asks which of the things it is waiting on to stop, then stops that one.
async def cancel_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    lang = await i18n.get_lang(update.effective_user.id, context)
    items = await _cancel_items(update, context, lang)
    if await ask_cancel_choice(update, context, items, lang):
        return
    await finish_cancel(update, context, lang, [], stored_only=True)


# A tap on one of /cancel's buttons.
async def cancel_choice_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    lang = await i18n.get_lang(update.effective_user.id, context)
    key = cancel_choice_key(update)
    await query.answer()
    if key == CANCEL_PICK_NONE:
        await keep_going(update, context, lang)
        return

    items = {item.key: item for item in await _cancel_items(update, context, lang)}
    keys = list(items) if key == CANCEL_PICK_ALL else [key]
    stopped = []
    for chosen in keys:
        item = items.get(chosen)
        if item is None:
            continue
        if chosen == "anon_session":
            await asyncio.to_thread(clear_follower_state, update.effective_user.id)
            stopped.append(item.label)
        elif cancel_shared_item(context, lang, chosen):
            stopped.append(item.label)
    await finish_cancel_choice(update, context, lang, stopped)


# The Block button is always there: an owner must be able to block.
def _twin_dressing(route: dict, to_owner: bool, lang: str):
    if to_owner:
        return (i18n.t(lang, "incoming_header", conv_number=route["conv_number"]),
                _incoming_keyboard(route["conversation_id"], lang), i18n.t(lang, "swipe_to_reply"))
    return (i18n.t(lang, "incoming_header_follower"), _follower_keyboard(route["conversation_id"], lang),
            i18n.t(lang, "swipe_to_reply"))


# An edit reaches the other side only where its copy is one message (anon_logic.edit_relayed).
async def _relay_edit(context, edited, user_id: int) -> "str | None":
    route = await asyncio.to_thread(get_edit_route, edited.chat_id, edited.message_id)
    if route is None or user_id not in (route["owner_user_id"], route["follower_user_id"]):
        return None
    to_owner = user_id != route["owner_user_id"]
    if to_owner and route["blocked"]:
        return None
    if len(route["twins"]) != 1:
        return "edit_not_relayed_parts" if route["twins"] else None
    recipient = route["owner_user_id"] if to_owner else route["follower_user_id"]
    their_lang = await asyncio.to_thread(get_user_language, recipient) or "en"
    header, keyboard, footer = _twin_dressing(route, to_owner, their_lang)
    try:
        await edit_relayed(context.bot, edited, recipient, route["twins"][0], header=header,
                           reply_markup=keyboard, footer=footer)
    except EditTooLong:
        return "edit_not_relayed_parts"
    except Forbidden:
        return "edit_not_relayed"
    except BadRequest as exc:
        if "not modified" in str(exc).lower():
            return None
        logger.info("An edit could not be carried over: %s", exc)
        return "edit_not_relayed"
    note_stat("anon_relay", "edit")
    return "edit_relayed"


async def edited_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    edited = update.edited_message
    try:
        user = update.effective_user
        if update.effective_chat.type == "private" and user is not None and await _edits_allowed(user.id):
            lang = await i18n.get_lang(user.id, context)
            wait = message_allowed(user.id)
            if wait:
                await edited.reply_text(i18n.t(lang, "too_fast", seconds=wait))
                return
            if await _refuse_if_updating(edited, lang, user.id, edited.chat_id):
                return
            answer = await _relay_edit(context, edited, user.id)
            if answer == "edit_relayed":
                await _show_briefly(context, edited.chat_id, i18n.t(lang, answer))
            elif answer is not None:
                await edited.reply_text(i18n.t(lang, answer))
            return
        conversation_id = await asyncio.to_thread(
            get_conversation_for_relay, update.effective_chat.id, edited.message_id
        )
        if conversation_id is not None:
            lang = await i18n.get_lang(update.effective_user.id, context)
            await edited.reply_text(i18n.t(lang, "edit_not_relayed"))
    except Exception:
        # Logged, not swallowed.
        logger.exception("Could not answer an edited message")
    finally:
        raise ApplicationHandlerStop


# Telegram lets a bot delete a message only within 48 hours of sending it; a copy already gone counts as deleted.
async def _delete_twins(bot, chat_id: int, twins) -> "str | None":
    for twin in twins:
        try:
            await bot.delete_message(chat_id=chat_id, message_id=twin)
        except Forbidden:
            return "delete_failed"
        except BadRequest as exc:
            reason = str(exc).lower()
            if "not found" in reason:
                continue
            return "delete_too_old" if "can't be deleted" in reason or "cant be deleted" in reason else "delete_failed"
    return None


# /delete, as a reply to one's own message.
async def delete_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user, message = update.effective_user, update.message
    if message is None or update.effective_chat.type != "private" or not await _edits_allowed(user.id):
        return await _deny(update, context)
    lang = await i18n.get_lang(user.id, context)
    target = message.reply_to_message
    if target is None:
        await message.reply_text(i18n.t(lang, "delete_how"))
        return
    if target.from_user is None or target.from_user.id != user.id:
        await message.reply_text(i18n.t(lang, "delete_only_own"))
        return
    if await _refuse_if_updating(message, lang, user.id, message.chat_id):
        return
    route = await asyncio.to_thread(get_edit_route, message.chat_id, target.message_id)
    if (route is None or not route["twins"]
            or user.id not in (route["owner_user_id"], route["follower_user_id"])):
        await message.reply_text(i18n.t(lang, "delete_not_relayed"))
        return
    to_owner = user.id != route["owner_user_id"]
    if to_owner and route["blocked"]:
        await message.reply_text(i18n.t(lang, "delete_failed"))
        return
    recipient = route["owner_user_id"] if to_owner else route["follower_user_id"]
    problem = await _delete_twins(context.bot, recipient, route["twins"])
    if problem:
        await message.reply_text(i18n.t(lang, problem))
        return
    await asyncio.to_thread(forget_anon_relays, recipient, route["twins"])
    await asyncio.to_thread(forget_anon_relays, message.chat_id, [target.message_id])
    for mine in (target.message_id, message.message_id):
        try:
            await context.bot.delete_message(chat_id=message.chat_id, message_id=mine)
        except Exception:
            logger.debug("Could not delete the sender's own copy", exc_info=True)
    note_stat("anon_relay", "delete")
    if to_owner:
        their_lang = await asyncio.to_thread(get_user_language, recipient) or "en"
        header, keyboard, footer = _twin_dressing(route, True, their_lang)
        try:
            marker = await context.bot.send_message(
                chat_id=recipient, text="\n".join((header, i18n.t(their_lang, "delete_marker"), footer)),
                reply_markup=keyboard, disable_notification=True)
            await asyncio.to_thread(record_anon_relays, recipient, [marker.message_id],
                                    route["conversation_id"])
        except Exception:
            logger.debug("Could not leave the deletion note", exc_info=True)
    await _show_briefly(context, message.chat_id, i18n.t(lang, "deleted_both"))


# The admin's switch, in English like every admin command.
def _editing_text(mode: str) -> str:
    return ("✏️ Edits and /delete are carried over for: " + {
        "admins": "the admin account(s) only (ABOT_ADMIN_ID)",
        "everyone": "everyone",
        "off": "nobody",
    }[mode] + ".\n\nEveryone else is told that an edit did not reach the other side, and /delete does "
             "not exist for them. A change takes effect within a minute.")


def _editing_keyboard(mode: str) -> InlineKeyboardMarkup:
    labels = {"admins": "Admins only", "everyone": "Everyone", "off": "Off"}
    return InlineKeyboardMarkup([[
        InlineKeyboardButton(("✅ " if mode == m else "") + labels[m], callback_data=f"aq_edits:{m}")
        for m in EDITS_MODES]])


async def editing_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _is_admin(update.effective_user.id):
        return await _deny(update, context)
    mode = await asyncio.to_thread(_edits_mode, True)
    await update.message.reply_text(_editing_text(mode), reply_markup=_editing_keyboard(mode))


# Saves the mode and republishes the menus so /delete appears or goes at once.
async def editing_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not _is_admin(update.effective_user.id):
        await query.answer()
        return
    mode = query.data.split(":", 1)[1]
    if mode not in EDITS_MODES:
        await query.answer()
        return
    await asyncio.to_thread(family_link.set_setting, EDITS_SETTING, mode)
    mode = await asyncio.to_thread(_edits_mode, True)
    await query.answer("Saved.")
    public, admin_only = _menus(mode)
    await publish_commands(context.application, public, admin_only, ADMIN_IDS)
    await edit_in_place(query.message, context.bot, _editing_text(mode), reply_markup=_editing_keyboard(mode))


# ---- reactions: passed across, as the bot's own ----
# Somebody reacted to a bubble of a conversation.
async def relay_reaction(update: Update, context: ContextTypes.DEFAULT_TYPE):
    change = update.message_reaction
    if change is None or change.user is None or change.chat.type != "private":
        return
    reactor = change.user.id
    route = await asyncio.to_thread(get_reaction_route, change.chat.id, change.message_id)
    if route is None or reactor not in (route["owner_user_id"], route["follower_user_id"]):
        return
    # Somebody who reacts has plainly found out reactions exist.
    await _knows_reactions(context, reactor)
    if route["blocked"]:
        return
    other = (route["follower_user_id"] if reactor == route["owner_user_id"]
             else route["owner_user_id"])
    chosen, note = pick_reaction(change.old_reaction, change.new_reaction)
    try:
        await context.bot.set_message_reaction(
            chat_id=other, message_id=route["peer_message_id"], reaction=chosen)
    except Forbidden:
        return
    except BadRequest as exc:
        if "REACTION_INVALID" in str(exc).upper():
            # An emoji Telegram does not let a bot use after all.
            note = "reaction_not_passed"
        else:
            # The twin deleted, or a reaction already exactly as asked.
            logger.debug("Could not pass a reaction on: %s", exc)
            return
    if note and reaction_note_allowed(reactor):
        lang = await i18n.get_lang(reactor, context)
        await _show_briefly(context, change.chat.id, i18n.t(lang, note))


# Notes that are about to take themselves down, held so the tasks are not garbage-collected half-way through their
# sleep.
_taking_down: set = set()


# A silent message that deletes itself after REACTION_NOTE_SECONDS.
async def _show_briefly(context, chat_id: int, text: str) -> None:
    try:
        sent = await context.bot.send_message(chat_id=chat_id, text=text,
                                              disable_notification=True)
    except Exception:
        logger.debug("Could not show a reaction note", exc_info=True)
        return

    async def take_down():
        await asyncio.sleep(REACTION_NOTE_SECONDS)
        try:
            await context.bot.delete_message(chat_id=chat_id, message_id=sent.message_id)
        except Exception:
            logger.debug("Could not take a reaction note down", exc_info=True)

    task = asyncio.get_running_loop().create_task(take_down())
    _taking_down.add(task)
    task.add_done_callback(_taking_down.discard)


# The one-time note that reactions now travel, for people who were using the bot before they did.
KNOWS_REACTIONS_KEY = "knows_reactions"


# Mark this person as told, without telling them.
async def _knows_reactions(context, user_id: int) -> bool:
    if context.user_data.get(KNOWS_REACTIONS_KEY):
        return False
    try:
        owed = await asyncio.to_thread(claim_reactions_note, user_id)
    except Exception:
        logger.debug("Could not read whether a user knows about reactions", exc_info=True)
        return False
    context.user_data[KNOWS_REACTIONS_KEY] = True
    return owed


# After whatever somebody came to do: if they were here before reactions travelled, tell them once.
async def reactions_update_note(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user, chat = update.effective_user, update.effective_chat
    if user is None or chat is None or chat.type != "private":
        return
    if update.message is None and update.callback_query is None:
        return
    if context.user_data.get(KNOWS_REACTIONS_KEY) or FORCE_REPLY_KEY in context.user_data:
        return
    if not await _knows_reactions(context, user.id):
        return
    lang = await i18n.get_lang(user.id, context)
    try:
        await context.bot.send_message(chat_id=chat.id, text=i18n.t(lang, "reactions_update_note"))
    except Exception:
        logger.debug("Could not send the reactions note", exc_info=True)
        return


# Deliver this message into one named conversation, whichever side sent it.
async def _route_into(update: Update, context: ContextTypes.DEFAULT_TYPE,
                      conversation_id: int, conv: dict | None = None,
                      peer_anchor: int | None = None) -> None:
    user = update.effective_user
    if conv is None:
        conv = await asyncio.to_thread(get_conversation, conversation_id)
    if not conv or user.id not in (conv["owner_user_id"], conv["follower_user_id"]):
        lang = await i18n.get_lang(user.id, context)
        await update.message.reply_text(i18n.t(lang, "reply_stale"))
        return
    if conv["owner_user_id"] == user.id:
        return await _deliver_owner_reply(update, context, conversation_id,
                                          peer_anchor=peer_anchor)
    return await _deliver_follower_message(update, context, conv,
                                           peer_anchor=peer_anchor)


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.message
    user = update.effective_user
    chat_id = message.chat_id

    album = _album_route(message)
    if album is not None:
        return await _route_into(update, context, album)

    # Is this a reply landing on a tracked message?
    if message.reply_to_message:
        anchor_id = message.reply_to_message.message_id
        relay = await asyncio.to_thread(get_relay_row, chat_id, anchor_id)
        conversation_id = relay["conversation_id"] if relay else None
        if conversation_id:
            # Both chats carry relay rows now, so a matched row says *which* conversation, not which direction.
            conv = await asyncio.to_thread(get_conversation, conversation_id)
            if conv and user.id in (conv["owner_user_id"], conv["follower_user_id"]):
                # The bubble on the other side that this one is the same message as.
                return await _route_into(update, context, conversation_id, conv,
                                         peer_anchor=relay["peer_message_id"])
        lang = await i18n.get_lang(user.id, context)
        await message.reply_text(i18n.t(lang, "reply_stale"))
        return

    routing = await asyncio.to_thread(get_routing_context, user.id, chat_id)
    active, owned = routing["active"], routing["owned"]

    # The exemption is spent on the conversation.
    if (active and active.get("follower_first_msg_at") is None
            and routing["newest_is_active"]):
        return await _deliver_follower_message(update, context, active)

    if active or owned:
        lang = await i18n.get_lang(user.id, context)
        return await _refuse_unaddressed(update, context, lang, routing)

    lang = await i18n.get_lang(user.id, context)
    await message.reply_text(i18n.t(lang, "generic_nudge"))


async def unknown_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    lang = await i18n.get_lang(update.effective_user.id, context)
    await update.message.reply_text(i18n.t(lang, "unknown_command"))


async def _post_init(application):
    await tune_runtime(application)
    # Before the first getUpdates -- see lifecycle.py: two containers polling one token is 409 Conflict and split
    # updates, not a graceful overlap.
    await lifecycle.on_start(BOT.bus_id)
    public, admin_only = _menus(await asyncio.to_thread(_edits_mode, True))
    await lifecycle.optional("command menu", publish_commands(application, public, admin_only, ADMIN_IDS))
    await lifecycle.optional("profile text", publish_profile(application))


async def _post_stop(application):
    # Before flush_on_shutdown, which closes the pool lifecycle writes through.
    await lifecycle.on_stop(application)
    await flush_on_shutdown(application)

def main():
    if not BOT_TOKEN or not BOT_USERNAME:
        raise SystemExit("Set ABOT_TOKEN and ABOT_USERNAME environment variables first.")

    init_db()
    family_link.init_family_schema()
    builder = (
        ApplicationBuilder().token(BOT_TOKEN)
        .post_init(_post_init).post_stop(_post_stop)
    )
    builder = shared_features.per_user_updates(builder, "ABOT")
    state = lifecycle.persistence()
    if state is not None:
        builder = builder.persistence(state)
    app = builder.build()
    lifecycle.install(app, BOT.bus_id, ADMIN_IDS)
    app.add_error_handler(error_handler)
    attach_problem_reports(app)
    # ---- the handlers that run before everything else ----
    # One group each: python-telegram-bot runs one handler per group.
    app.add_handler(TypeHandler(Update, track_activity), group=-5)
    # Counted first, then throttled: somebody who floods is still somebody who was here, and /status is supposed to say
    # so.
    attach_flood_gate(app, ADMIN_IDS, group=-4)
    app.add_handler(TypeHandler(Update, bar_gate), group=-3)
    # Answered here and stopped here -- see edited_message.
    app.add_handler(MessageHandler(filters.UpdateType.EDITED_MESSAGE, edited_message), group=-2)
    # Replies of any kind reach it, so a photo sent as the answer to /feedback is asked about rather than relayed.
    app.add_handler(MessageHandler((filters.TEXT | filters.REPLY) & ~filters.COMMAND,
                                   awaited_text_received), group=-1)

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("help", help_command))
    app.add_handler(CommandHandler("fullhelp", fullhelp_command))
    app.add_handler(CommandHandler("feedback", feedback_command))
    app.add_handler(CommandHandler("cancel", cancel_command))
    app.add_handler(CommandHandler("link", link_command))
    app.add_handler(CommandHandler("newlink", newlink_command))
    app.add_handler(CommandHandler("pause", pause_command))
    app.add_handler(CommandHandler("resume", resume_command))
    app.add_handler(CommandHandler("conversations", conversations_command))
    app.add_handler(CommandHandler("which", which_command))
    app.add_handler(CommandHandler("archive", archive_command))
    app.add_handler(CommandHandler("blocked", blocked_command))
    app.add_handler(CommandHandler("stats", stats_command))
    app.add_handler(CommandHandler("export", export_command))
    app.add_handler(CommandHandler("dbdump", dbdump_command))
    app.add_handler(CommandHandler("messageas", messageas_command))
    app.add_handler(CommandHandler("status", status_command))
    app.add_handler(CommandHandler("editing", editing_command))
    app.add_handler(CallbackQueryHandler(editing_callback, pattern=r"^aq_edits:"))
    app.add_handler(CommandHandler("delete", delete_command))
    app.add_handler(CommandHandler("report", report_command))
    app.add_handler(CommandHandler("reports", reports_command))
    app.add_handler(CommandHandler("bans", bans_command))
    app.add_handler(CommandHandler("ban", ban_command))
    app.add_handler(CommandHandler("unban", unban_command))
    app.add_handler(CallbackQueryHandler(report_button_callback, pattern=r"^aq_rep:"))
    app.add_handler(CallbackQueryHandler(report_choice_callback, pattern=r"^aq_repok:[01]$"))
    app.add_handler(CallbackQueryHandler(report_cancel_callback, pattern=r"^aq_repno$"))
    app.add_handler(CallbackQueryHandler(bar_callback, pattern=report_cards.BUTTONS))
    app.add_handler(CallbackQueryHandler(report_card_callback, pattern=r"^aq_card:\d+$"))
    app.add_handler(CallbackQueryHandler(lift_bar_callback, pattern=r"^aq_lift:\d+$"))
    family_link.COMMANDS[report_cards.BAR] = _bus_bar
    family_link.COMMAND_HELP[report_cards.BAR] = "bar <ban|unban> <report> <d|r> -- bar a report's reported side or its reporter"

    # ---- language: /en, /uz, /rus -- pick at first /start, change anytime ----
    app.add_handler(CommandHandler("language", language_command))
    app.add_handler(CommandHandler("en", set_language_en))
    app.add_handler(CommandHandler("uz", set_language_uz))
    app.add_handler(CommandHandler("rus", set_language_rus))
    # ---- what the bot keeps, what it may be used for, and the erase button ----
    app.add_handler(CommandHandler("privacy", privacy_command))
    app.add_handler(CommandHandler("terms", terms_command))
    app.add_handler(CommandHandler("paysupport", paysupport_command))
    app.add_handler(CallbackQueryHandler(problem_report_callback, pattern=r"^rpt"))
    app.add_handler(CommandHandler("deletemydata", delete_my_data_command))
    app.add_handler(CallbackQueryHandler(delete_my_data_chosen, pattern="^" + ERASE_PREFIX))

    app.add_handler(CallbackQueryHandler(language_chosen, pattern=r"^setlang:"))
    app.add_handler(CallbackQueryHandler(help_toggle(build_help_text, None, HELP_PAGES), pattern=HELP_TOGGLE_PATTERN))
    app.add_handler(CallbackQueryHandler(help_page_button(HELP_PAGES), pattern=HELP_PAGE_PATTERN))
    app.add_handler(CallbackQueryHandler(cancel_choice_callback, pattern=r"^cancelpick:"))
    app.add_handler(CallbackQueryHandler(anonlink_toggle_callback, pattern=r"^anonlink:toggle$"))
    app.add_handler(CallbackQueryHandler(anonlink_newlink_callback, pattern=r"^anonlink:newlink$"))
    app.add_handler(CallbackQueryHandler(conversations_page_callback, pattern=r"^aq_convs:"))
    app.add_handler(CallbackQueryHandler(conversation_card_callback, pattern=r"^aq_conv:"))
    app.add_handler(CallbackQueryHandler(conversation_archive_callback, pattern=r"^aq_arch:"))
    app.add_handler(CallbackQueryHandler(archive_command_callback, pattern=r"^aq_archcmd:"))
    app.add_handler(CallbackQueryHandler(conversation_jump_callback, pattern=r"^aq_jump:"))
    app.add_handler(CallbackQueryHandler(reply_button_callback, pattern=r"^aq_reply:"))
    app.add_handler(CallbackQueryHandler(follow_cancel_callback, pattern=r"^aq_fcancel:"))
    app.add_handler(CallbackQueryHandler(block_callback, pattern=r"^aq_block:"))
    app.add_handler(CallbackQueryHandler(unblock_from_conversation_callback, pattern=r"^aq_unblockc:"))
    app.add_handler(CallbackQueryHandler(unblock_from_list_callback, pattern=r"^aq_unblockg:"))

    # ---- donations (Telegram Stars) -- this bot's only Stars usage ----
    app.add_handler(CommandHandler("balance", balance_command))
    app.add_handler(CommandHandler("donate", donate_command))
    app.add_handler(CallbackQueryHandler(donate_amount_chosen, pattern="^donate:"))
    app.add_handler(CallbackQueryHandler(donate_fiat_amount_chosen, pattern="^donatefiat:"))
    app.add_handler(CallbackQueryHandler(donate_custom_button_chosen, pattern="^donatecustom:"))
    app.add_handler(PreCheckoutQueryHandler(donation_precheckout_callback))
    app.add_handler(MessageHandler(filters.SUCCESSFUL_PAYMENT, donation_payment_callback))

    # A reaction on a bubble of a conversation goes to its twin.
    app.add_handler(MessageReactionHandler(
        relay_reaction, message_reaction_types=MessageReactionHandler.MESSAGE_REACTION_UPDATED))

    # Everything else non-command in a private chat is either an inbox holder's reply or a follower's question.
    app.add_handler(MessageHandler(filters.ChatType.PRIVATE & ~filters.COMMAND & ~filters.StatusUpdate.ALL, handle_message))
    # Registered last so every real command above gets first shot.
    app.add_handler(MessageHandler(filters.COMMAND, unknown_command))

    app.add_handler(TypeHandler(Update, reactions_update_note), group=1)

    family_link.attach(app, BOT.bus_id, BOT.title, START_TIME)
    attach_maintenance(app)

    logger.info("Bot starting (polling)...")
    # A 30 s long poll costs a third of the requests of the default 10 s.
    app.run_polling(**lifecycle.polling_kwargs(
        timeout=POLL_TIMEOUT,
        allowed_updates=[
            Update.MESSAGE, Update.EDITED_MESSAGE,
            Update.CALLBACK_QUERY, Update.PRE_CHECKOUT_QUERY,
            Update.MESSAGE_REACTION,
        ],
    ))


if __name__ == "__main__":
    main()
