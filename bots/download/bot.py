# DownloaderBot: the media behind a link, sent back.
import asyncio
import contextlib
import contextvars
import dataclasses
import math
import hashlib
import html
import logging
import os
import shutil
import uuid
import time
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime, timedelta, timezone
from io import BytesIO

# main.py gives each bot its settings; this only reads a .env if one is present.
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

from telegram import (
    BotCommand, InputMediaDocument, InputMediaPhoto, InputMediaVideo,
    LinkPreviewOptions, MessageEntity, Update, InlineKeyboardButton, InlineKeyboardMarkup,
)
from telegram.constants import ParseMode
from telegram.error import BadRequest, Forbidden

# No link preview under an error: yt-dlp's messages quote their documentation.
NO_PREVIEW = {"link_preview_options": LinkPreviewOptions(is_disabled=True)}
from telegram.ext import (
    ApplicationBuilder,
    ApplicationHandlerStop,
    ChatMemberHandler,
    ChosenInlineResultHandler,
    InlineQueryHandler,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    PreCheckoutQueryHandler,
    ContextTypes,
    TypeHandler,
    filters,
)

import cards
import channels
import db
import delivery_cache
import family_link
import free_limits
import groups
import i18n
import problems
import inline
import lifecycle
import names
import net
import platforms
import progress
import resolvers
import routewatch
import sent_files
import shared_features
import big_files
import large_files
import merge
import resources
import video
from live_message import LiveMessage, edit_in_place
from db import (
    init_db,
    get_caption_enabled,
    set_caption_enabled,
    get_lossless_enabled,
    set_lossless_enabled,
    get_large_files_enabled,
    set_large_files_enabled,
    take_free_large,
    take_another_free_large,
    give_back_free_large,
    free_large_left,
    free_large_mb_this_week,
    add_free_large_mb,
    had_large,
    note_had_large,
    get_user_language,
    set_user_language,
    dump_database_csv_zip,
    count_active_users_since,
    load_provider_health,
    save_provider_health,
    download_allowance,
    has_donated,
    record_download,
    uncount_download,
    sent_files_get,
    sent_files_put,
    sent_files_confirmed,
    sent_files_used,
    sent_files_drop,
    sent_files_drop_many,
    refreshed_at,
    mark_refreshed,
    get_group_settings,
    set_group_settings,
    forget_group,
    move_group_settings,
    channel_ids,
    get_copyright_note_off,
    set_copyright_note_off,
)
from shared_features import (
    bucket,
    build_cancel_text,
    note_account,
    note_active,
    note_job,
    note_stat,
    note_tap,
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
    refuse_new_work,
    attach_flood_gate,
    attach_maintenance,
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
    sibling_bots_blurb,
    sibling_bots_keyboard_row,
    maybe_donation_nudge,
    balance_command,
    donate_command,
    donate_amount_chosen,
    donate_fiat_amount_chosen,
    donate_custom_button_chosen,
    awaited_text_received,
    feedback_command,
    HELP_PAGE_PATTERN,
    HELP_TOGGLE_PATTERN,
    full_help_command,
    help_keyboard,
    help_page_button,
    help_page_name,
    help_page_text,
    help_toggle,
    wants_full_help,
    donation_precheckout_callback,
    donation_payment_callback,
    setup_logging,
    error_handler,
    track_activity,
    build_status_text,
)

setup_logging(__file__)
logger = logging.getLogger(__name__)

START_TIME = datetime.now(timezone.utc)

BOT_TOKEN = os.environ.get("DBOT_TOKEN")
BOT_USERNAME = (os.environ.get("DBOT_USERNAME") or "").strip().lstrip("@") or None


BOT = names.DOWNLOAD

# The key the stored file ids are filed under comes from the token (sent_files.py).
sent_files.configure(BOT_TOKEN)

# Operator-only admin tools (/messageas, /dbdump, /status).
ADMIN_IDS = {int(x) for x in os.environ.get("DBOT_ADMIN_ID", "").split(",") if x.strip()}


# An admin in user view (ManagerBot's /userview) is answered as anybody else is.
def _is_admin(user_id: int) -> bool:
    return user_id in ADMIN_IDS and not shared_features.in_user_view(user_id)


# How an operator-only command answers everybody else: exactly the way a misspelling does. Giving back the same sentence
# a typo gets makes the operator-only commands indistinguishable from commands that were never there.
async def _deny(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await unknown_command(update, context)


# Telegram's long-poll window -- see the note in main().
POLL_TIMEOUT = int(os.environ.get("POLL_TIMEOUT", "30"))


def downloads_at_once(job_memory_mb: "int | None", cpus: float) -> int:
    if job_memory_mb is None:
        return 3
    return max(3, min(8, job_memory_mb // 400, int(cpus * 2)))


def _max_concurrent_downloads() -> int:
    fixed = os.environ.get("DBOT_MAX_CONCURRENT_DOWNLOADS")
    if fixed:
        return max(1, int(fixed))
    return downloads_at_once(resources.job_memory_mb("download"), resources.cpu_limit())


MAX_CONCURRENT_DOWNLOADS = _max_concurrent_downloads()


# ---- How many downloads may be in flight at once ----
# Created lazily: it belongs to the running loop.
def log_capacity() -> None:
    job_memory = resources.job_memory_mb("download")
    logger.info("DownloaderBot runs up to %d downloads at once and %d album PDF(s) (%s MB for its work).",
                MAX_CONCURRENT_DOWNLOADS, merge.pdfs_at_once(), "unknown" if job_memory is None else job_memory)


_download_slots: asyncio.Semaphore | None = None


def _slots() -> asyncio.Semaphore:
    global _download_slots
    if _download_slots is None:
        _download_slots = asyncio.Semaphore(MAX_CONCURRENT_DOWNLOADS)
    return _download_slots


# The "is it still public?" question for a stored file id (resolvers.lookup, in _resend_by_file_id) downloads nothing
# and takes no download slot, but it asks the same routes the downloads use: a few at a time, so that many old posts
# sent at once cannot run those routes into their rate limits.
MAX_CONCURRENT_LOOKUPS = 2

_lookup_slots: asyncio.Semaphore | None = None


def _lookups() -> asyncio.Semaphore:
    global _lookup_slots
    if _lookup_slots is None:
        _lookup_slots = asyncio.Semaphore(MAX_CONCURRENT_LOOKUPS)
    return _lookup_slots


# ...and no more than MAX_PER_USER of them to any one person. This was one each, behind a Lock, and it was never the
# thing that made somebody wait.
MAX_PER_USER = max(1, int(os.environ.get("DBOT_MAX_PER_USER") or 2))

# Links one person may have waiting or in flight before a new one is refused.
MAX_PENDING_PER_USER = max(1, int(os.environ.get("DBOT_MAX_PENDING_PER_USER") or 5))

# The most the work directory may hold.
MIN_FREE_MB = int(os.environ.get("DBOT_MIN_FREE_MB") or 300)

LARGE_ROOM_MB = int(os.environ.get("DBOT_LARGE_ROOM_MB") or 1024)

# The last deliveries are kept a while (delivery_cache.py).
delivery_cache.configure(resolvers._WORK_DIR)


def _cache_floor_mb() -> int:
    return MIN_FREE_MB + MAX_CONCURRENT_DOWNLOADS * video.MAX_DOWNLOAD_MB


def _make_room(mb: int) -> None:
    delivery_cache.make_room(mb, MIN_FREE_MB)


def _disk_room(mb: int) -> bool:
    free = _free_mb()
    if free is None:
        return True
    return free - resources.reserved_disk_bytes() // (1024 * 1024) - mb >= MIN_FREE_MB


def _hold_disk(mb: int):
    return resources.reserve_disk("download", mb * 1024 * 1024)


MERGE_MAX_ITEMS = int(os.environ.get("DBOT_MERGE_MAX_ITEMS") or 20)
MERGE_MAX_MB = int(os.environ.get("DBOT_MERGE_MAX_MB") or 48)

_user_slots: "dict[int, asyncio.Semaphore]" = {}
_user_pending: "dict[int, int]" = {}

# The same link again while the first is still going (handle_link).
_in_flight: "dict[tuple[int, int, str, str], float]" = {}
IN_FLIGHT_MAX_SECONDS = 3600


def _already_in_flight(key) -> bool:
    marked = _in_flight.get(key)
    return marked is not None and time.monotonic() - marked < IN_FLIGHT_MAX_SECONDS


# Take a link's mark down, only if it is still the one this job made.
def _clear_in_flight(key, stamp) -> None:
    if _in_flight.get(key) == stamp:
        _in_flight.pop(key, None)


# The one answer to a link that is already being fetched: a 👌 on the copy.
async def _answer_duplicate(update: Update) -> None:
    try:
        await update.effective_message.set_reaction("👌")
    except Exception as exc:
        logger.debug("Couldn't react to a repeated link (%s)", type(exc).__name__)


@asynccontextmanager
async def _user_slot(user_id: int):
    slot = _user_slots.get(user_id)
    if slot is None:
        slot = _user_slots[user_id] = asyncio.Semaphore(MAX_PER_USER)
    try:
        async with slot:
            yield
    finally:
        # Dropped as soon as it is idle.
        if slot._value >= MAX_PER_USER and not slot._waiters:  # noqa: SLF001 - no public API
            _user_slots.pop(user_id, None)


def _user_slots_full(user_id: int) -> bool:
    slot = _user_slots.get(user_id)
    return slot is not None and slot.locked()


def _free_mb() -> "int | None":
    try:
        return shutil.disk_usage(resolvers._WORK_DIR).free // (1024 * 1024)  # noqa: SLF001
    except OSError:
        return None


# A link's job in progress, for /cancel.
class _Download:
    def __init__(self, task: "asyncio.Task | None"):
        self.task = task
        self.by_person = False
        self.sent = False
        self.status = None
        self.began = time.monotonic()

    def stoppable(self) -> bool:
        return not self.by_person and not self.sent and self.task is not None and not self.task.done()

    def stop(self) -> bool:
        if not self.stoppable():
            return False
        self.by_person = True
        self.task.cancel()
        return True


# person -> their downloads in progress, and the one the running task is
_downloads: "dict[int, list[_Download]]" = {}
_JOB: contextvars.ContextVar = contextvars.ContextVar("download_job", default=None)


# The job's status message, where a download says what it is doing: a new one, or `status` if there is one.
async def _open_status(update, context, text: str, status: "LiveMessage | None" = None) -> LiveMessage:
    if status is None:
        status = await LiveMessage.reply_to(update.effective_message, text)
    else:
        await status.set(context.bot, text)
    job = _JOB.get()
    if job is not None:
        job.status = status
    return status


# The delivery went out: /cancel has nothing left to stop.
def _delivered() -> None:
    job = _JOB.get()
    if job is not None:
        job.sent = True


# Stop this person's ordinary downloads: queued, fetching or being sent.
def cancel_downloads(user_id: int) -> int:
    large = {job.task for job in _large_jobs.get(user_id, [])}
    return sum(job.stop() for job in list(_downloads.get(user_id, [])) if job.task not in large)


# Run one link's whole download in a task of its own.
def _spawn_download(context, update, work, in_flight=None) -> None:
    user_id = update.effective_user.id
    _user_pending[user_id] = _user_pending.get(user_id, 0) + 1
    stamp = _in_flight.get(in_flight) if in_flight is not None else None

    async def run():
        job = _Download(asyncio.current_task())
        _JOB.set(job)
        _downloads.setdefault(user_id, []).append(job)
        try:
            await work()
        except asyncio.CancelledError:
            if not job.by_person:
                raise
            if hasattr(job.task, "uncancel"):
                job.task.uncancel()
            note_tap("download.cancelled")
            if job.status is not None:
                await job.status.delete(context.bot)
        finally:
            _downloads[user_id].remove(job)
            if not _downloads[user_id]:
                del _downloads[user_id]
            left = _user_pending.get(user_id, 1) - 1
            if left > 0:
                _user_pending[user_id] = left
            else:
                _user_pending.pop(user_id, None)
            if in_flight is not None:
                _clear_in_flight(in_flight, stamp)

    context.application.create_task(run(), update=update)


def build_help_text(lang: str, full: bool = False) -> str:
    if not full:
        text = i18n.t(lang, "help_brief", username=BOT_USERNAME or "this_bot").rstrip("\n")
    else:
        text = i18n.t(lang, "help_text", username=BOT_USERNAME or "this_bot").rstrip("\n")
    blurb = sibling_bots_blurb(BOT.key, lang)
    return text + "\n\n" + blurb if blurb else text


# ---- /help <name> and the buttons under /help: a page for each part with options ----
# The mechanism is in shared_features ("A page for each command").
def _large_free_line(lang: str) -> str:
    if not large_files.FREE_COUNT:
        return ""
    return " " + i18n.t(lang, "large_free_line", count=large_files.FREE_COUNT, max=large_files.LARGE_MAX_MB,
                        big=large_files.FREE_BIG_MB, keep=large_files.FREE_KEEP)


def _help_large_prices(lang: str, key: str) -> str:
    return i18n.t(lang, key, free_mb=large_files.FREE_MAX_MB, max=large_files.LARGE_MAX_MB,
                  first=large_files.first_price(), top=large_files.top_price())


def _help_page_download(lang: str) -> str:
    # Looked at when the page is shown: large_files.CONFIGURED can turn off at runtime.
    if db.DOWNLOADS_PER_DAY > 0 and db.DOWNLOADS_PER_HOUR > 0:
        quota = i18n.t(lang, "helppage_download_quota",
                       per_day=db.DOWNLOADS_PER_DAY, per_hour=db.DOWNLOADS_PER_HOUR,
                       donor_day=int(db.DOWNLOADS_PER_DAY * db.DONOR_MULTIPLIER),
                       donor_hour=int(db.DOWNLOADS_PER_HOUR * db.DONOR_MULTIPLIER))
    else:
        quota = i18n.t(lang, "helppage_download_quota_off")
    if large_files.CONFIGURED:
        large = i18n.t(lang, "helppage_download_large", max=large_files.LARGE_MAX_MB,
                       first=large_files.first_price(), top=large_files.top_price()) + _large_free_line(lang)
    else:
        large = i18n.t(lang, "helppage_download_large_off")
    return i18n.t(lang, "helppage_download", quota=quota, at_once=MAX_PER_USER, waiting=MAX_PENDING_PER_USER,
                  free_mb=large_files.FREE_MAX_MB, large=large,
                  limits=i18n.t(lang, "helppage_download_limits", height=free_limits.HEIGHT,
                                minutes=free_limits.MINUTES),
                  merge_items=MERGE_MAX_ITEMS, merge_mb=MERGE_MAX_MB)


def _help_page_settings(lang: str) -> str:
    large = _help_large_prices(lang, "helppage_settings_large") + _large_free_line(lang) + "\n" if large_files.CONFIGURED else ""
    return i18n.t(lang, "helppage_settings", username=BOT_USERNAME or "this_bot", large=large)


HELP_PAGES = {"download": _help_page_download, "settings": _help_page_settings}
HELP_ALIASES = {}
HELP_LABELS = {"download": "help_btn_download"}


# Public command menu (the "/" button in Telegram's chat UI).
BOT_COMMANDS = [
    BotCommand("start", "What this bot does, and how to start"),
    BotCommand("language", "Choose the language / Tilni tanlash / Выбрать язык"),
    BotCommand("settings", "Captions and file quality"),
    BotCommand("disclaimer", "The copyright note under files"),
    BotCommand("channels", "Channels: the video in each post with a link"),
    BotCommand("cancel", "Stop a download, or the current step"),
    BotCommand("refresh", "Fetch a post again (reply to its link)"),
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
    BotCommand("providers", "🔒 Which download route works, which is resting"),
    BotCommand("messageas", "🔒 messageas <user_id> <text> — DM as this bot"),
    BotCommand("dbdump", "🔒 This bot's tables as a zip of CSVs"),
]


# Works whether the update came from a command or a button tap.
async def _reply(update: Update, text: str, **kwargs):
    if update.message:
        return await LiveMessage.reply_to(update.message, text, **kwargs)
    return await edit_in_place(update.callback_query.message, update.get_bot(), text, **kwargs)


async def _continue_start(update: Update, context: ContextTypes.DEFAULT_TYPE, lang: str):
    await _reply(
        update,
        i18n.t(lang, "start_greeting") + build_help_text(lang),
        reply_markup=help_keyboard(lang, False, [sibling_bots_keyboard_row(BOT.key)], HELP_PAGES, HELP_LABELS),
    )


# /start prints the instructions.
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    lang = await asyncio.to_thread(get_user_language, update.effective_user.id)
    if lang is None:
        await update.message.reply_text(i18n.LANGUAGE_PROMPT, reply_markup=language_keyboard())
        return
    context.user_data["lang"] = lang
    await _continue_start(update, context, lang)


# Same trilingual greeting and same three buttons.
async def language_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    lang = await asyncio.to_thread(get_user_language, update.effective_user.id)
    # Keep the cached language warm even though the picker itself is trilingual.
    if lang:
        context.user_data["lang"] = lang
    await update.message.reply_text(i18n.LANGUAGE_PROMPT, reply_markup=language_keyboard(lang))


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    lang = await i18n.get_lang(update.effective_user.id, context)
    page = help_page_name(context, HELP_PAGES, HELP_ALIASES)
    if page:
        await update.message.reply_text(help_page_text(lang, HELP_PAGES, page),
                                        link_preview_options=shared_features.NO_PREVIEW)
        return
    full = wants_full_help(context)
    await update.message.reply_text(build_help_text(lang, full=full),
                                    reply_markup=help_keyboard(lang, full, (), HELP_PAGES, HELP_LABELS))


# What /cancel asks about here.
LARGE_CANCEL_KEY = "large"


async def _cancel_items(update: Update, context: ContextTypes.DEFAULT_TYPE, lang: str) -> list[CancelItem]:
    items = cancel_items(context, lang)
    if any(job.stoppable() for job in _large_jobs.get(update.effective_user.id, [])):
        items.append(CancelItem(LARGE_CANCEL_KEY, i18n.t(lang, "cancel_item_large"),
                                i18n.t(lang, "cancel_button_large")))
    return items


# Stop one item by key: this bot's own, or the shared ones'.
def _cancel_item(update, context, lang: str, key: str) -> "str | None":
    if key == LARGE_CANCEL_KEY:
        return i18n.t(lang, "cancel_item_large") if cancel_large(update.effective_user.id) else None
    return cancel_shared_item(context, lang, key)


async def cancel_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    lang = await i18n.get_lang(update.effective_user.id, context)
    count = cancel_downloads(update.effective_user.id)
    stopped = [i18n.t(lang, "cancel_item_download") + (f" ({count})" if count > 1 else "")] if count else []
    items = await _cancel_items(update, context, lang)
    if not items:
        await finish_cancel(update, context, lang, stopped, stored_only=bool(stopped))
        return
    if stopped:
        await update.effective_message.reply_text(build_cancel_text(lang, stopped))
    await ask_cancel_choice(update, context, items, lang)


# A tap on one of /cancel's buttons.
async def cancel_choice_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    lang = await i18n.get_lang(update.effective_user.id, context)
    key = cancel_choice_key(update)
    await query.answer()
    if key == CANCEL_PICK_NONE:
        await keep_going(update, context, lang)
        return
    if key == CANCEL_PICK_ALL:
        keys = [item.key for item in await _cancel_items(update, context, lang)]
    else:
        keys = [key]
    stopped = [label for label in (_cancel_item(update, context, lang, k) for k in keys) if label]
    await finish_cancel_choice(update, context, lang, stopped)


# The single path every language change goes through so all four end the same way.
async def _apply_language(update: Update, context: ContextTypes.DEFAULT_TYPE, lang: str):
    await asyncio.to_thread(set_user_language, update.effective_user.id, lang)
    context.user_data["lang"] = lang
    # The menu follows the choice too.
    await refresh_chat_menu(context, update.effective_user.id, lang)
    await _continue_start(update, context, lang)


async def _set_language(update: Update, context: ContextTypes.DEFAULT_TYPE, lang: str):
    await update.message.reply_text(i18n.t(lang, "language_set_confirmation"))
    await _apply_language(update, context, lang)


async def set_language_en(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _set_language(update, context, "en")


async def set_language_uz(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _set_language(update, context, "uz")


async def set_language_rus(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _set_language(update, context, "ru")


# A tap on the picker -- same effect as /en, /uz or /rus.
async def language_chosen(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    lang = query.data.split(":", 1)[1]
    await query.answer(i18n.t(lang, "language_set_confirmation"))
    await _apply_language(update, context, lang)


def _caption_keyboard(lang: str, enabled: bool) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(("✅ " if enabled else "") + i18n.t(lang, "caption_state_on"), callback_data="caption:on"),
                InlineKeyboardButton(("✅ " if not enabled else "") + i18n.t(lang, "caption_state_off"), callback_data="caption:off"),
            ]
        ]
    )


async def caption_toggle(update: Update, context: ContextTypes.DEFAULT_TYPE):
    # /caption on|off
    lang = await i18n.get_lang(update.effective_user.id, context)
    if not context.args or context.args[0].lower() not in ("on", "off"):
        current = await asyncio.to_thread(get_caption_enabled, update.effective_user.id)
        state = i18n.t(lang, "caption_state_on" if current else "caption_state_off")
        await update.message.reply_text(
            i18n.t(lang, "caption_status", state=state),
            reply_markup=_caption_keyboard(lang, current),
        )
        return
    enabled = context.args[0].lower() == "on"
    await asyncio.to_thread(set_caption_enabled, update.effective_user.id, enabled)
    state = i18n.t(lang, "caption_state_on" if enabled else "caption_state_off")
    await update.message.reply_text(i18n.t(lang, "caption_turned", state=state))


async def caption_toggle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    lang = await i18n.get_lang(update.effective_user.id, context)
    enabled = query.data.split(":", 1)[1] == "on"
    await asyncio.to_thread(set_caption_enabled, update.effective_user.id, enabled)
    state = i18n.t(lang, "caption_state_on" if enabled else "caption_state_off")
    await query.answer(i18n.t(lang, "caption_toggle_answer", state=state))
    await edit_in_place(query.message, context.bot, 
        i18n.t(lang, "caption_status", state=state),
        reply_markup=_caption_keyboard(lang, enabled),
    )


def _lossless_keyboard(lang: str, enabled: bool) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(("✅ " if enabled else "") + i18n.t(lang, "lossless_state_on"), callback_data="lossless:on"),
                InlineKeyboardButton(("✅ " if not enabled else "") + i18n.t(lang, "lossless_state_off"), callback_data="lossless:off"),
            ]
        ]
    )


# /lossless [on|off] -- send downloads as files instead of as media.
async def lossless_toggle(update: Update, context: ContextTypes.DEFAULT_TYPE):
    lang = await i18n.get_lang(update.effective_user.id, context)
    if not context.args or context.args[0].lower() not in ("on", "off"):
        current = await asyncio.to_thread(get_lossless_enabled, update.effective_user.id)
        state = i18n.t(lang, "lossless_state_on" if current else "lossless_state_off")
        await update.message.reply_text(
            i18n.t(lang, "lossless_status", state=state),
            reply_markup=_lossless_keyboard(lang, current),
        )
        return
    enabled = context.args[0].lower() == "on"
    await asyncio.to_thread(set_lossless_enabled, update.effective_user.id, enabled)
    state = i18n.t(lang, "lossless_state_on" if enabled else "lossless_state_off")
    await update.message.reply_text(i18n.t(lang, "lossless_turned", state=state))


async def lossless_toggle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    lang = await i18n.get_lang(update.effective_user.id, context)
    enabled = query.data.split(":", 1)[1] == "on"
    await asyncio.to_thread(set_lossless_enabled, update.effective_user.id, enabled)
    state = i18n.t(lang, "lossless_state_on" if enabled else "lossless_state_off")
    await query.answer(i18n.t(lang, "lossless_toggle_answer", state=state))
    await edit_in_place(query.message, context.bot, 
        i18n.t(lang, "lossless_status", state=state),
        reply_markup=_lossless_keyboard(lang, enabled),
    )


def _large_keyboard(lang: str, enabled: bool) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(("✅ " if enabled else "") + i18n.t(lang, "large_state_on"), callback_data="large:on"),
                InlineKeyboardButton(("✅ " if not enabled else "") + i18n.t(lang, "large_state_off"), callback_data="large:off"),
            ]
        ]
    )


async def _large_status(lang: str, enabled: bool, user_id: int) -> str:
    state = i18n.t(lang, "large_state_on" if enabled else "large_state_off")
    text = i18n.t(lang, "large_status", state=state, free=large_files.FREE_MAX_MB, per=large_files.first_price(),
                  top=large_files.top_price(),
                  max=large_files.LARGE_MAX_MB)
    if large_files.FREE_COUNT:
        left = await asyncio.to_thread(free_large_left, user_id, *_free_rule())
        text += "\n" + i18n.t(lang, "large_status_free", left=left, count=large_files.FREE_COUNT,
                              keep=large_files.FREE_KEEP)
    return text


# The large-files switch, from /settings. Off by default: these cost credit, and credit is never spent without a yes.
async def large_toggle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    lang = await i18n.get_lang(update.effective_user.id, context)
    choice = query.data.split(":", 1)[1]
    enabled = choice in ("on", "offer")
    await asyncio.to_thread(set_large_files_enabled, update.effective_user.id, enabled)
    state = i18n.t(lang, "large_state_on" if enabled else "large_state_off")
    await query.answer(i18n.t(lang, "large_toggle_answer", state=state))
    if choice == "offer":
        await edit_in_place(query.message, context.bot,
                            i18n.t(lang, "large_files_turned_on", per=large_files.first_price()))
        return
    await edit_in_place(query.message, context.bot, await _large_status(lang, enabled, update.effective_user.id),
                        reply_markup=_large_keyboard(lang, enabled))


# Both switches this bot has, on one screen, with their state on them.
async def settings_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    lang = await i18n.get_lang(update.effective_user.id, context)
    caption_on = await asyncio.to_thread(get_caption_enabled, update.effective_user.id)
    lossless_on = await asyncio.to_thread(get_lossless_enabled, update.effective_user.id)
    caption_state = i18n.t(lang, "caption_state_on" if caption_on else "caption_state_off")
    lossless_state = i18n.t(lang, "lossless_state_on" if lossless_on else "lossless_state_off")
    text = (i18n.t(lang, "settings_heading") + "\n\n"
            + i18n.t(lang, "caption_status", state=caption_state) + "\n\n"
            + i18n.t(lang, "lossless_status", state=lossless_state))
    rows = (_caption_keyboard(lang, caption_on).inline_keyboard
            + _lossless_keyboard(lang, lossless_on).inline_keyboard)
    note_on = await _note_wanted(update.effective_chat.id)
    text += "\n\n" + i18n.t(lang, "note_settings_line",
                             state=i18n.t(lang, "caption_state_on" if note_on else "caption_state_off"))
    rows += ((InlineKeyboardButton(i18n.t(lang, "note_settings_button"), callback_data=NOTE_PREFIX + "show"),),)
    # The third switch only where it can do anything: with the MTProto route set up (large_files.py).
    if large_files.CONFIGURED:
        large_on = await asyncio.to_thread(get_large_files_enabled, update.effective_user.id)
        text += "\n\n" + await _large_status(lang, large_on, update.effective_user.id)
        rows += _large_keyboard(lang, large_on).inline_keyboard
    keyboard = InlineKeyboardMarkup(rows)
    await update.message.reply_text(text, reply_markup=keyboard)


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
    await update.message.reply_document(document=BytesIO(data), filename=f"downloaderbot_db_{stamp}.zip")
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
    await update.message.reply_text(
        build_status_text(START_TIME, users_hour, users_since_start) + "\n" + _cache_status_line()
        + "\n" + _sent_files_status_line())


def _cache_status_line() -> str:
    stats = delivery_cache.stats()
    if not stats["enabled"]:
        return "Delivery cache: off"
    return (f"Delivery cache: {stats['entries']} kept ({stats['bytes'] / (1024 * 1024):.1f} MB), "
            f"{stats['hits']} hits / {stats['misses']} misses since start")


def _sent_files_status_line() -> str:
    stats = sent_files.stats()
    if not stats["enabled"]:
        return "Sent-file store: off"
    return (f"Sent-file store: rows read {stats['hit']} fresh / {stats['stale']} stale / {stats['miss']} none "
            f"({stats['remembered']} from memory); "
            f"lookups {stats['present']} present / {stats['missing']} missing / {stats['unknown']} unknown; "
            f"{stats['invalid']} invalid ids, {stats['stored']} stored since start")


# How often the in-memory provider scores are written to Postgres.
PROVIDER_HEALTH_FLUSH_SECONDS = int(
    os.environ.get("DBOT_PROVIDER_FLUSH_SECONDS", "60"))


async def _flush_provider_health(_context=None) -> None:
    dirty = resolvers.take_dirty()
    if not dirty:
        return
    rows = [(name, h.ok, h.failed, h.streak, h.last_ok, h.last_fail, h.last_error)
            for name, h in dirty.items()]
    try:
        await asyncio.to_thread(save_provider_health, rows)
    except Exception:
        # Scores are advice, not user data.
        logger.warning("couldn't save provider health", exc_info=True)


# How long one route gets during a bus probe.
PROBE_TIMEOUT_S = float(os.environ.get("DBOT_PROBE_TIMEOUT", "12"))


# `probe [url|platform ...]` over the family bus.
async def _bus_probe(context, args):
    fetch = True
    urls: dict[str, str] = {}
    for arg in args:
        if arg in ("--nofetch", "nofetch"):
            fetch = False
            continue
        if arg in resolvers.SAMPLES:
            urls[arg] = resolvers.SAMPLES[arg]
            continue
        detected = platforms.detect_platform(arg)
        if detected:
            urls[detected[0]] = detected[1]
    results = await resolvers.probe_all(urls or None, fetch=fetch,
                                        timeout=PROBE_TIMEOUT_S)
    header = ("Download routes, asked from inside this container "
              f"({os.environ.get('RAILWAY_ENVIRONMENT') or 'local'}). "
              "Scores untouched.\n")
    return header + resolvers.format_probe(results), None, None


# `routewatch` over the family bus: the daily check, now.
async def _bus_routewatch(context, args):
    return await routewatch.run(force=True, reply_within=routewatch.REPLY_WITHIN_S), None, None


# /providers -- which download route is working and which is not.
async def providers_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _is_admin(update.effective_user.id):
        return await _deny(update, context)
    await update.message.reply_text(_providers_text(), **NO_PREVIEW)


async def _bus_providers(context, args):
    return _providers_text(), None, None


def _providers_text() -> str:
    now = time.time()
    lines = []
    for platform, chain in resolvers.PROVIDERS.items():
        lines.append(f"\n{platform}:")
        for name, _fn in chain:
            h = resolvers.health(name)
            if h.ok == 0 and h.failed == 0:
                lines.append(f"  \u2022 {name} -- not tried yet")
                continue
            if h.streak == 0 and h.ok:
                mark, note = "\u2705", f"last ok {_ago(now - (h.last_ok or now))} ago"
            elif h.cooling_until > now:
                mark = "\u274c"
                note = (f"{h.streak} in a row, resting "
                        f"{_ago(h.cooling_until - now)}: "
                        f"{resolvers.tidy_error(h.last_error)}")
            else:
                mark = "\u26a0\ufe0f"
                note = f"{h.streak} in a row: {resolvers.tidy_error(h.last_error)}"
            lines.append(f"  {mark} {name} -- {h.ok} ok / {h.failed} failed, {note}")
    return "Download routes, best first per platform:" + "\n".join(lines)


def _ago(seconds: float) -> str:
    seconds = max(0, int(seconds))
    if seconds < 90:
        return f"{seconds}s"
    if seconds < 5400:
        return f"{seconds // 60}m"
    if seconds < 172800:
        return f"{seconds // 3600}h"
    return f"{seconds // 86400}d"


REDELIVER_PREFIX = "redo:"
REDELIVER_MEMORY = 5
# ---- "the other way round", on a button ----
# The buttons under a delivery: the other quality, the sound, a file, details.
MERGE_PREFIX = "merge:"


_EXACT_MARK, _CAP_MARK, _SOUND_MARK = "#q", "#upto", "#sound"
_BEST_MARK, _BEST_PAID_MARK = "#best", "#bestpaid"
# Last on the link the file-id store files a post under, when it was fetched within the free limits (free_limits.py).
# Never on a link anybody is given back: the buttons and the kept delivery have the plain one.
_FREE_MARK = "#free"


def _with_best(url: str, paid: bool = False) -> str:
    return url + (_BEST_PAID_MARK if paid else _BEST_MARK)


def _split_best(url: str) -> "tuple[str, bool, bool]":
    url = url.removesuffix(_FREE_MARK)
    for mark, paid in ((_BEST_PAID_MARK, True), (_BEST_MARK, False)):
        if url.endswith(mark):
            return url[:-len(mark)], True, paid
    return url, False, False


# ---- Best available ----
# (TikTok's routes already send the best file TikTok lists; what looks soft is TikTok's own bitrate, or Telegram playing
# a lower quality of a video in the chat.
def _with_group_quality(url: str, quality) -> str:
    if quality == video.BEST:
        return _with_best(url)
    return _with_height(url, quality, exact=False) if quality else url


def _with_height(url: str, height: int, exact: bool = True) -> str:
    return f"{url}{_EXACT_MARK if exact else _CAP_MARK}{int(height)}"


def _with_sound(url: str) -> str:
    return url + _SOUND_MARK


# ---- The quality picker ----
# - **Where.** A private chat, for the sites in `resolvers.PICK_PLATFORMS` (the one whose routes can list a video's
# versions).
def _split_choice(url: str) -> "tuple[str, int | None, bool, bool]":
    url = _split_best(url)[0]
    sound = url.endswith(_SOUND_MARK)
    if sound:
        url = url[:-len(_SOUND_MARK)]
    for mark, exact in ((_CAP_MARK, False), (_EXACT_MARK, True)):
        base, found, height = url.rpartition(mark)
        if found and height.isdigit():
            return base, int(height), exact, sound
    return url, None, False, sound


# ---- A chosen quality travels inside the link ----
# ("<link>", 720, True) from "<link>#q720", ("<link>", 480, False) from "<link>#upto480".
def _split_height(url: str) -> "tuple[str, int | None, bool]":
    base, height, exact, _ = _split_choice(url)
    return base, height, exact


# ---- The free limits (free_limits.py) ----
# A database that cannot say limits nobody.
async def _limited(user_id: int) -> bool:
    if _is_admin(user_id):
        return False
    try:
        return not (await asyncio.to_thread(has_donated, user_id)
                    or await asyncio.to_thread(family_link.has_paid, user_id))
    except Exception as exc:
        logger.warning("Whether somebody has donated could not be read (%s)", type(exc).__name__)
        return False


# How many downloads this person has left (db.download_allowance).
def _allowance_of(user_id: int) -> dict:
    allowance = download_allowance(user_id)
    if not allowance["allowed"] and not allowance.get("donor"):
        try:
            if family_link.has_paid(user_id):
                return download_allowance(user_id, premium=True)
        except Exception as exc:
            logger.warning("Whether somebody has donated could not be read (%s)", type(exc).__name__)
    return allowance


# Whether any of these files is a video over the free length: for the routes that do not say how long a video is before
# it is here.
async def _too_long_here(items, paths) -> bool:
    probing = video.ProbeRun()
    for item, path in zip(items, paths):
        if item.kind == "video" and not probing.exhausted:
            shape = await video.probe(path, probing)
            if shape is not None and free_limits.too_long(shape.duration):
                return True
    return False


# People whose kept delivery (delivery_cache.py) was fetched within the free limits.
_kept_limited: "set[int]" = set()


# ---- The progress bar ----
# While a file comes, and while a large one goes to Telegram, the status message is redrawn with a bar. A task of its
# own does it, so the work never waits for a redraw; a redraw that fails is only a redraw.
@contextlib.asynccontextmanager
async def _shown(context, status, lang: str, key: str, note: str = ""):
    moving = progress.Moving()
    if status is None or _GROUP.get() is not None:
        yield moving
        return

    async def redraw():
        shown = None
        while True:
            await asyncio.sleep(progress.EVERY_S)
            done, total = moving.numbers()
            text = _progress_text(lang, key, done, total, time.monotonic() - moving.began)
            if not done or text == shown:
                continue
            before = status.message_id
            try:
                await status.set(context.bot, text + (f"\n\n{note}" if note else ""))
                shown = text
                if status.message_id != before:
                    # The person wrote something, so the bar went below it: the frozen copy goes.
                    await context.bot.delete_message(chat_id=status.chat_id, message_id=before)
            except Exception:
                logger.debug("The progress could not be shown", exc_info=True)

    drawing = asyncio.ensure_future(redraw())
    try:
        yield moving
    finally:
        drawing.cancel()
        await asyncio.gather(drawing, return_exceptions=True)


def _progress_text(lang: str, key: str, done: int, total: int, elapsed: float) -> str:
    here = f"{done / large_files.MB:.1f}"
    if not total:
        return i18n.t(lang, key) + "\n" + i18n.t(lang, "progress_so_far", done=here)
    sizes = i18n.t(lang, "progress_sizes", done=here, total=f"{total / large_files.MB:.1f}")
    left = progress.time_left(done, total, elapsed)
    if left is not None:
        sizes += " · " + i18n.t(lang, "progress_left", left=progress.clock(left))
    return "\n".join((i18n.t(lang, key), progress.progress_bar(done / total), sizes))


# The settings of the group chat a download is for (groups.py).
_GROUP: contextvars.ContextVar = contextvars.ContextVar("group_settings", default=None)


def _remember_delivery(context, platform: str, url: str, lossless: bool) -> "str | None":
    if _GROUP.get() is not None:
        return None
    memory = context.user_data.setdefault("redeliver", {})
    while len(memory) >= REDELIVER_MEMORY:
        memory.pop(next(iter(memory)))
    token = uuid.uuid4().hex[:10]
    # "at" is when it was delivered, to count how long people take to tap the button (REDO_DELAY_BUCKETS).
    memory[token] = {"platform": platform, "url": url, "lossless": lossless, "at": time.time()}
    if _split_best(url)[1]:
        memory[token]["spent"] = ["redo"]
    return token


# ---- What a download costs, in numbers ----
# Where the running job's file goes: "private", "group", "channel" or "inline".
_PLACE: contextvars.ContextVar = contextvars.ContextVar("download_place", default=None)
# the edges of the buckets: megabytes of a delivery, seconds until it is there, minutes of a video, its height
SURVEY_MB = (1, 5, 20, 48, 200, 1000)
SURVEY_SECONDS = (5, 15, 30, 60, 180)
SURVEY_MINUTES = (1, 3, 10, 30, 60)
SURVEY_HEIGHTS = (360, 480, 720, 1080, 1440)


def _place() -> str:
    return _PLACE.get() or ("private" if _GROUP.get() is None else "group")


def _kb(paths) -> int:
    return sum(os.path.getsize(path) for path in paths if path and os.path.exists(path)) // 1024


# Fetched from a site, whether or not it is then delivered.
def _note_fetched(user_id: "int | None", kb: int) -> None:
    note_stat("kb_in", _place(), kb)
    note_account(user_id, "kb_in", kb)


# Delivered: `how` is "fetched".
def _note_sent(user_id: "int | None", how: str, kb: int = 0) -> None:
    note_stat("sent_by", f"{_place()}:{how}")
    note_account(user_id, "downloads")
    if kb:
        note_stat("kb_out", _place(), kb)
        note_account(user_id, "kb_out", kb)
        note_stat("file_mb", bucket(kb / 1024, SURVEY_MB))
    job = _JOB.get()
    if job is not None and how == "fetched":
        note_stat("took_s", bucket(time.monotonic() - job.began, SURVEY_SECONDS))


# How long after the delivery the redo button was tapped, as the counts name it: [from, to) in seconds.
REDO_DELAY_BUCKETS = (
    (60, "lt1m"), (120, "1-2m"), (300, "2-5m"), (900, "5-15m"), (3600, "15-60m"),
)


def _redo_delay_key(remembered: dict) -> str:
    at = remembered.get("at")
    if isinstance(at, bool) or not isinstance(at, (int, float)):
        return "redo.after.unknown"
    seconds = time.time() - at
    for limit, name in REDO_DELAY_BUCKETS:
        if seconds < limit:
            return f"redo.after.{name}"
    return "redo.after.gt60m"


# True the first time `action` ("redo", "pdf" or "zip") is taken from this delivery, False every time after.
def _spend_action(remembered: dict, action: str) -> bool:
    spent = remembered.setdefault("spent", [])
    if not isinstance(spent, list):
        spent = remembered["spent"] = ["redo"]
    if action in spent:
        return False
    spent.append(action)
    return True


# Give `action` back: the tap that spent it came to nothing (the person was out of downloads).
def _unspend_action(remembered: dict, action: str) -> None:
    spent = remembered.get("spent", [])
    if isinstance(spent, list) and action in spent:
        spent.remove(action)


# The keyboard of a delivered album as it stands now.
def _remembered_kb(lang: str, token: str, remembered: dict):
    return _nudge_kb(lang, token, remembered.get("lossless", False),
                     photos=remembered.get("photos", 0), items=remembered.get("items", 0),
                     spent=remembered.get("spent") if isinstance(remembered.get("spent"), (list, tuple))
                     else ("redo",) if remembered.get("spent") else (),
                     details=remembered.get("details"))


def _details_row(lang: str, details: "str | None") -> list:
    if not details or video.parse_details(details) is None:
        return []
    return [InlineKeyboardButton(i18n.t(lang, "details_button"), callback_data=details)]


def _nudge_kb(lang: str | None = None, token: str | None = None,
              lossless: bool = False, photos: int = 0,
              items: int = 0, spent=(), details: "str | None" = None) -> InlineKeyboardMarkup | None:
    # Point at ConvertBot too -- e.g. someone might want just the audio, or a gif, out of what they just downloaded.
    rows = []
    if lang is not None and _details_row(lang, details):
        rows.append(_details_row(lang, details))
    if lang is not None and token is not None:
        # The label says what tapping it *gives*, not which mode is on.
        if "redo" not in spent:
            rows.append([InlineKeyboardButton(
                i18n.t(lang, "redeliver_as_compressed" if lossless else "redeliver_as_file"),
                callback_data=f"{REDELIVER_PREFIX}{token}")])
        # An album, in one file.
        merge_row = []
        if photos >= merge.MIN_PDF_PHOTOS and "pdf" not in spent:
            merge_row.append(InlineKeyboardButton("📄 PDF", callback_data=f"{MERGE_PREFIX}pdf:{token}"))
        if items >= merge.MIN_ZIP_ITEMS and "zip" not in spent:
            merge_row.append(InlineKeyboardButton("🗜 ZIP", callback_data=f"{MERGE_PREFIX}zip:{token}"))
        if merge_row:
            rows.append(merge_row)
    kb_row = sibling_bots_keyboard_row(BOT.key, only="convert")
    if kb_row:
        rows.append(kb_row)
    return InlineKeyboardMarkup(rows) if rows else None


async def _take_button_off(query, lang: str, token: str, remembered: dict) -> None:
    try:
        await query.edit_message_reply_markup(reply_markup=_remembered_kb(lang, token, remembered))
    except Exception:
        logger.debug("Couldn't change the delivery's buttons", exc_info=True)


# The button under a finished download.
async def redeliver_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    lang = await i18n.get_lang(update.effective_user.id, context)
    token = query.data[len(REDELIVER_PREFIX):]
    remembered = context.user_data.get("redeliver", {}).get(token)
    if not remembered or not _spend_action(remembered, "redo"):
        # Counts only (note_tap): an old button, or one already used.
        note_tap("redo.spent" if remembered else "redo.expired")
        await query.answer(i18n.t(lang, "redeliver_expired"), show_alert=True)
        return
    await query.answer()
    note_tap("redo.to_compressed" if remembered.get("lossless") else "redo.to_file")
    note_tap(_redo_delay_key(remembered))
    # This link is now the person's latest, whatever else they were looking at.
    delivery_cache.note_link(update.effective_user.id, remembered["platform"], remembered["url"])
    # The button is spent (above, before any await: a double tap is two updates in flight, and the markup below is only
    # edited once Telegram answers): tapping it twice would download the same file twice against the same allowance, and
    # the second tap is always a mis-tap.
    await _take_button_off(query, lang, token, remembered)

    allowance = await asyncio.to_thread(_allowance_of, update.effective_user.id)
    if not allowance["allowed"]:
        # Nothing was started, so nothing is spent: the button comes back.
        _unspend_action(remembered, "redo")
        await _take_button_off(query, lang, token, remembered)
        await query.message.reply_text(_allowance_message(lang, allowance))
        return
    await asyncio.to_thread(record_download, update.effective_user.id, remembered["platform"])

    async def work():
        platform, url = remembered["platform"], remembered["url"]
        if platform in ("reddit", "twitter") and not delivery_cache.has(update.effective_user.id, platform, url):
            handler = _handle_reddit if platform == "reddit" else _handle_twitter
            await handler(update, context, url, lossless=not remembered["lossless"])
            return
        await _resolve_and_send(
            update, context, platform, url,
            lossless_override=not remembered["lossless"], from_redo=True,
        )

    _spawn_download(context, update, work)


def _details_text(lang: str, found: dict) -> str:
    def rate(kbps: int) -> str:
        if kbps >= 1000:
            return i18n.t(lang, "details_mbps", rate=f"{kbps / 1000:.1f}")
        return i18n.t(lang, "details_kbps", rate=kbps)

    lines = []
    if found["size"]:
        fps = f" · {found['fps']} fps" if found["fps"] not in ("", "0") else ""
        lines.append(f"📐 {found['size']}{fps}")
    if found["video_codec"]:
        lines.append(f"🎞 {found['video_codec'].upper()}"
                     + (f" · {rate(found['video_kbps'])}" if found["video_kbps"] else ""))
    lines.append(f"🔊 {found['audio_codec'].upper()}" + (f" · {rate(found['audio_kbps'])}" if found["audio_kbps"] else "")
                 if found["audio_codec"] else i18n.t(lang, "details_no_sound"))
    if found["format"] or found["kb"]:
        mb = found["kb"] / 1024
        size = i18n.t(lang, "quality_size", mb=f"{mb:.1f}" if mb < 10 else f"{mb:.0f}")
        lines.append("📦 " + " · ".join(part for part in ((found["format"] or "").upper(), size) if part))
    return "\n".join(lines)


async def details_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    lang = await i18n.get_lang(update.effective_user.id, context)
    found = video.parse_details(query.data or "")
    if found is None:
        await query.answer()
        return
    note_tap("details")
    await query.answer(_details_text(lang, found)[:200], show_alert=True)


# ---- an album as one file ----
# 📄 PDF and 🗜 ZIP, on the line that follows a delivered album.
class _MergeStop(Exception):
    def __init__(self, key: str):
        super().__init__(key)
        self.key = key


def _merge_text(lang: str, key: str) -> str:
    # Every merge message gets every number any of them might mention.
    return i18n.t(lang, key, items=MERGE_MAX_ITEMS, mb=MERGE_MAX_MB, mp=merge.MAX_MEGAPIXELS)


def _file_digest(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _without_duplicates(items: list, paths: list) -> "tuple[list, list]":
    seen: set = set()
    kept_items, kept_paths = [], []
    for item, path in zip(items, paths):
        digest = _file_digest(path)
        if digest in seen:
            _remove_files([path])
            continue
        seen.add(digest)
        kept_items.append(item)
        kept_paths.append(path)
    if len(kept_paths) < len(paths):
        logger.info("dropped %d file(s) that came twice", len(paths) - len(kept_paths))
    return kept_items, kept_paths


def _remove_files(paths) -> None:
    for path in paths:
        try:
            if path and os.path.exists(path):
                os.remove(path)
        except OSError:
            logger.warning("couldn't remove %s", path)


# The 📄 PDF and 🗜 ZIP buttons under a delivered album.
async def merge_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    lang = await i18n.get_lang(update.effective_user.id, context)
    kind, _, token = query.data[len(MERGE_PREFIX):].partition(":")
    # This action is spent here, by the first tap, before any await.
    remembered = context.user_data.get("redeliver", {}).get(token) if kind in ("pdf", "zip") else None
    if not remembered or not _spend_action(remembered, kind):
        if not remembered:
            note_tap("merge.expired")
        await query.answer(i18n.t(lang, "redeliver_expired"), show_alert=True)
        return
    await query.answer()
    await _take_button_off(query, lang, token, remembered)

    allowance = await asyncio.to_thread(_allowance_of, update.effective_user.id)
    if not allowance["allowed"]:
        # Nothing was started, so nothing is spent: the button comes back.
        _unspend_action(remembered, kind)
        await _take_button_off(query, lang, token, remembered)
        await query.message.reply_text(_allowance_message(lang, allowance))
        return
    # Counted here, before anything is fetched, on purpose.
    await asyncio.to_thread(record_download, update.effective_user.id, remembered["platform"])

    async def work():
        await _merge_and_send(update, context, kind, remembered["platform"], remembered["url"])

    _spawn_download(context, update, work)


# Fetch the post again, build one PDF (its photos) or one ZIP (all of it), send it as a document, delete everything.
async def _merge_and_send(update: Update, context: ContextTypes.DEFAULT_TYPE,
                          kind: str, platform: str, url: str) -> bool:
    lang = await i18n.get_lang(update.effective_user.id, context)
    user_id, chat_id = update.effective_user.id, update.effective_chat.id
    message = update.effective_message
    refusal = await refuse_new_work(lang, user_id, chat_id)
    if refusal:
        await message.reply_text(refusal)
        return False

    status = await _open_status(update, context, i18n.t(lang, "fetching"))
    if _slots().locked() or _user_slots_full(user_id):
        await status.set(context.bot, i18n.t(lang, "queued"))

    paths: list[str] = []
    resolved = None
    # Under the work directory like every download, with a name nobody can guess or collide with.
    out_path = os.path.join(resolvers._WORK_DIR, f"{uuid.uuid4().hex}.{kind}")  # noqa: SLF001
    async with _user_slot(user_id), _slots(), lifecycle.busy(
            chat_id, i18n.t(lang, "restarting_send_again")):
        # The inputs and the output it builds: kept deliveries give way first.
        _make_room(MERGE_MAX_MB * 2)
        if not _disk_room(MERGE_MAX_MB * 2):
            await status.set(context.bot, i18n.t(lang, "download_short_on_space"))
            return False
        held = _hold_disk(MERGE_MAX_MB * 2)
        cached = delivery_cache.take(user_id, platform, url)
        try:
            if cached is not None:
                kept = [(item, path) for item, path in cached.items if kind != "pdf" or item.kind == "photo"]
                wanted, sources = [item for item, _ in kept], [path for _, path in kept]
                if sum(os.path.getsize(path) for path in sources) > MERGE_MAX_MB * 1024 * 1024:
                    raise _MergeStop("merge_too_big")
            else:
                try:
                    resolved = await resolvers.resolve(platform, _split_height(url)[0])
                except resolvers.NothingWorked as exc:
                    logger.info("no route worked for %s (merge): %s", platform, exc)
                    if exc.kind not in ("missing", "too_big"):
                        note_job(False)
                    raise _MergeStop({
                        "missing": "download_missing",
                        "blocked": "download_blocked",
                        "too_big": "merge_too_big",
                    }.get(exc.kind, "download_all_routes_failed"))
                wanted = [item for item in resolved.items if item.kind == "photo"] \
                    if kind == "pdf" else list(resolved.items)
            if kind == "pdf" and len(wanted) < merge.MIN_PDF_PHOTOS:
                raise _MergeStop("merge_no_photos")
            if len(wanted) > MERGE_MAX_ITEMS:
                raise _MergeStop("merge_too_big")

            if cached is None:
                await status.set(context.bot, i18n.t(lang, "downloading"))
                total = 0
                for item in wanted:
                    paths.append(await resolvers.download(item))
                    total += os.path.getsize(paths[-1])
                    if total > MERGE_MAX_MB * 1024 * 1024:
                        raise _MergeStop("merge_too_big")
                wanted, paths[:] = await asyncio.to_thread(_without_duplicates, wanted, list(paths))
                sources = paths

            if kind == "pdf":
                # One at a time across the whole process (merge.pdf_gate): a decode is a few hundred MB.
                try:
                    await merge.build_pdf_queued(sources, out_path)
                except (merge.NothingToMerge, merge.NotAPhoto):
                    # build_pdf leaves out what is not a still photograph, as this leaves out a video.
                    raise _MergeStop("merge_no_photos")
            else:
                await asyncio.to_thread(merge.build_zip, sources, out_path)
            if os.path.getsize(out_path) > large_files.BOT_API_SEND_BYTES:
                # Possible for a PDF (a PNG that is smaller than the JPEG it becomes); the Bot API would refuse it, so
                # say so first.
                raise _MergeStop("merge_too_big")

            caption = _media_caption(lang, await asyncio.to_thread(get_caption_enabled, user_id),
                                     await _note_wanted(chat_id))
            with open(out_path, "rb") as handle:
                # As a document, and with the content-type sniffing off.
                await message.reply_document(
                    handle, filename=merge.file_name(kind, out_path),
                    caption=caption, parse_mode=ParseMode.HTML, read_timeout=120, write_timeout=120,
                    disable_content_type_detection=True,
                )
            _delivered()
            await status.delete(context.bot)
            note_job(True)
            _note_sent(user_id, "fetched", _kb([out_path]))
            note_stat("link_extra", f"album_{kind}")
        except _MergeStop as stop:
            await status.set(context.bot, _merge_text(lang, stop.key), **NO_PREVIEW)
            return False
        except net.TooLarge:
            await status.set(context.bot, _merge_text(lang, "merge_too_big"), **NO_PREVIEW)
            return False
        except merge.PictureTooLarge as exc:
            logger.info("merge refused a picture: %s", exc)
            await status.set(context.bot, _merge_text(lang, "merge_picture_too_big"), **NO_PREVIEW)
            return False
        except net.FetchError as exc:
            note_job(False)
            await status.set(context.bot, str(exc) or i18n.t(lang, "download_all_routes_failed"), **NO_PREVIEW)
            return False
        except Exception:
            note_job(False)
            logger.exception("Merging %s (%s) failed", platform, kind)
            await status.set(context.bot, _merge_text(lang, "merge_failed"), **NO_PREVIEW)
            return False
        finally:
            if cached is not None:
                delivery_cache.release(cached)
            resources.release_disk(held)
            _remove_files(paths + [item.path for item in (resolved.items if resolved else [])]
                          + [out_path])

    await _after_send(update, context, lang)
    return True


async def _after_send(update: Update, context: ContextTypes.DEFAULT_TYPE, lang: str):
    if _GROUP.get() is not None:
        # a donation nudge is for the person, never for a whole group
        return
    nudge = await maybe_donation_nudge(
        update.effective_user.id, lang, context, update.effective_chat.id)
    if nudge:
        await update.effective_message.reply_text(nudge)


# Name a file after what it actually is.
def _image_extension(data: bytes) -> str:
    if data.startswith(b"\x89PNG"):
        return "png"
    if data.startswith(b"GIF8"):
        return "gif"
    if data[:2] == b"\xff\xd8":
        return "jpg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return "bin"


# An image, with the same "the other way round" button the media path puts under a video.
async def _reply_image_with_button(update, context, data: bytes, stem: str, lang: str,
                                   platform: str, url: str,
                                   lossless: bool | None = None):
    group = _GROUP.get()
    if lossless is None:
        lossless = (group["as_file"] if group is not None
                    else await asyncio.to_thread(get_lossless_enabled, update.effective_user.id))
    token = _remember_delivery(context, platform, url, lossless)
    sent = await _reply_image(update, data, stem,
                              reply_markup=None if group is not None else _nudge_kb(lang, token, lossless),
                              lossless=lossless,
                              caption=await _caption_for(update, lang))
    _delivered()
    _note_fetched(update.effective_user.id, len(data) // 1024)
    _note_sent(update.effective_user.id, "fetched", len(data) // 1024)
    filename = f"{stem}.{_image_extension(data)}"
    await asyncio.to_thread(delivery_cache.keep_bytes, update.effective_user.id, platform, url,
                            resolvers.MediaItem("photo", filename=filename), data, filename,
                            _cache_floor_mb())
    return sent


# Where the copyright note sends a rights holder: this bot's terms in LEGAL.md, whose top line is the operator contact.
# main.py gives every bot its own TERMS_URL.
COPYRIGHT_URL = (os.environ.get("TERMS_URL") or "").strip()


def _copyright_note(lang: str) -> str:
    return (i18n.t(lang, "copyright_note", url=html.escape(COPYRIGHT_URL, quote=True)) if COPYRIGHT_URL
            else i18n.t(lang, "copyright_note_plain"))


# What goes under every file the bot sends of its own.
def _media_caption(lang: str, credit: bool, note: bool = True) -> "str | None":
    parts = [_copyright_note(lang)] if note else []
    if credit:
        parts.append(html.escape(i18n.t(lang, "download_credit_caption", username=BOT_USERNAME)))
    return "\n\n".join(parts) or None


# Whether files sent in this chat carry the copyright note: yes unless the chat turned it off.
async def _note_wanted(chat_id: int) -> bool:
    try:
        return await asyncio.to_thread(get_copyright_note_off, chat_id) is None
    except Exception:
        logger.debug("Could not read whether this chat turned the note off", exc_info=True)
        return True


# The caption for a download in this update's chat.
async def _caption_for(update, lang: str) -> "str | None":
    return _media_caption(lang, await _credit_wanted(update.effective_user.id),
                          await _note_wanted(update.effective_chat.id))


NOTE_PREFIX = "note:"


# In a private chat the person decides; in a group only an admin does, or an anonymous admin writing as the group.
async def _may_change_note(bot, chat, user, sender_chat=None) -> bool:
    if chat.type not in GROUP_TYPES:
        return True
    if sender_chat is not None and sender_chat.id == chat.id:
        return True
    if user is None:
        return False
    return await _is_group_admin(bot, chat.id, user.id)


async def _note_screen(chat, lang: str, may_change: bool):
    off_since = await asyncio.to_thread(get_copyright_note_off, chat.id)
    group = chat.type in GROUP_TYPES
    if off_since is None:
        text = i18n.t(lang, "note_on_group" if group else "note_on", note=_copyright_note(lang))
        rows = [[InlineKeyboardButton(i18n.t(lang, "note_button_off"), callback_data=NOTE_PREFIX + "off"),
                 InlineKeyboardButton(i18n.t(lang, "note_button_keep"), callback_data=NOTE_PREFIX + "keep")]]
    else:
        text = i18n.t(lang, "note_off_group" if group else "note_off", since=html.escape(off_since[:10]))
        rows = [[InlineKeyboardButton(i18n.t(lang, "note_button_on"), callback_data=NOTE_PREFIX + "on")]]
    if not may_change:
        return text + "\n\n" + i18n.t(lang, "note_admins_only"), None
    return text, InlineKeyboardMarkup(rows)


# /disclaimer, in a private chat and (through group_router) in a group.
async def disclaimer_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user, chat, message = update.effective_user, update.effective_chat, update.effective_message
    lang = await i18n.get_lang(user.id, context) if user is not None else "en"
    may_change = await _may_change_note(context.bot, chat, user, getattr(message, "sender_chat", None))
    text, markup = await _note_screen(chat, lang, may_change)
    await context.bot.send_message(chat.id, text, parse_mode=ParseMode.HTML, reply_markup=markup, **NO_PREVIEW)


# The buttons: "Yes" records the chat, who confirmed it and when (copyright_note_off), "No" takes the buttons away.
async def note_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query, user = update.callback_query, update.effective_user
    chat = query.message.chat
    lang = await i18n.get_lang(user.id, context)
    choice = query.data[len(NOTE_PREFIX):]
    if choice != "show" and not await _may_change_note(context.bot, chat, user):
        await query.answer(i18n.t(lang, "note_admins_only"), show_alert=True)
        return
    if choice == "keep":
        await query.answer(i18n.t(lang, "note_kept"))
        with contextlib.suppress(BadRequest):
            await query.edit_message_reply_markup(reply_markup=None)
        return
    if choice in ("off", "on"):
        await asyncio.to_thread(set_copyright_note_off, chat.id, user.id, choice == "off")
        await query.answer(i18n.t(lang, "note_turned_off" if choice == "off" else "note_turned_on"))
    else:
        await query.answer()
    text, markup = await _note_screen(chat, lang, True)
    await edit_in_place(query.message, context.bot, text, parse_mode=ParseMode.HTML, reply_markup=markup,
                        **NO_PREVIEW)


# One image back, compressed as a photo or verbatim as a file.
async def _reply_image(update: Update, data: bytes, stem: str, reply_markup=None,
                       lossless: bool | None = None, caption: "str | None" = None):
    if lossless is None:
        lossless = await asyncio.to_thread(get_lossless_enabled, update.effective_user.id)
    if lossless:
        return await update.effective_message.reply_document(
            document=BytesIO(data),
            filename=merge.file_name("photo", f"{stem}.{_image_extension(data)}"),
            reply_markup=reply_markup, caption=caption, parse_mode=ParseMode.HTML,
            disable_content_type_detection=True,
        )
    return await update.effective_message.reply_photo(
        BytesIO(data), reply_markup=reply_markup, caption=caption, parse_mode=ParseMode.HTML)


# What goes to Telegram for one file.
@contextmanager
def _media_source(item, path):
    stored = getattr(item, "file_id", None)
    if stored:
        yield stored
    else:
        with open(path, "rb") as handle:
            yield handle


# The file id Telegram gave the message `sent`, or None when it does not carry the kind of file the form expects.
def _file_id_of(sent, kind: str, lossless: bool) -> "str | None":
    try:
        if lossless:
            attached = sent.document
        elif kind in ("video", "animation"):
            attached = sent.video or getattr(sent, "animation", None)
        elif kind == "audio":
            attached = sent.audio
        else:
            photos = sent.photo
            attached = photos[-1] if photos else None
        file_id = attached.file_id if attached is not None else None
    except (AttributeError, IndexError, TypeError):
        return None
    return file_id if isinstance(file_id, str) and file_id else None


# ---- The ℹ️ Details button ----
# - **Nothing is stored.** The numbers travel in the button's own callback data
# (`dt:1920x1080:30:2500:h264:128:aac:mp4:10240`, at most 64 bytes); the tap answers with an alert.


# Put what was resolved into the chat.
async def _send_media(update, context, items_with_paths, lang,
                      lossless: bool | None = None, redeliver_token: str | None = None,
                      probing: "video.ProbeRun | None" = None,
                      title: "str | None" = None, duration: "int | None" = None) -> "list[tuple[str, str]] | None":
    group = _GROUP.get()
    caption = await _caption_for(update, lang)
    if lossless is None:
        lossless = (group["as_file"] if group is not None
                    else await asyncio.to_thread(get_lossless_enabled, update.effective_user.id))
    if probing is None:
        probing = video.ProbeRun()

    # What each file is called, whatever its route called it.
    def named(item, path, n: int = 0) -> str:
        return merge.file_name(item.kind, path, n)

    async def shape_of(path: str) -> dict:
        if probing.exhausted:
            return {}
        shape = await video.probe(path, probing)
        if shape is None:
            return {}
        fields = {"width": shape.width, "height": shape.height}
        note_stat("video_p", bucket(min(shape.width, shape.height), SURVEY_HEIGHTS))
        if shape.duration is not None:
            fields["duration"] = shape.duration
            note_stat("video_min", bucket(shape.duration / 60, SURVEY_MINUTES))
        return fields

    photos = sum(1 for item, _ in items_with_paths if item.kind == "photo")
    remembered = context.user_data.get("redeliver", {}).get(redeliver_token)
    if remembered is not None:
        remembered["photos"], remembered["items"] = photos, len(items_with_paths)
    # No buttons in a group chat: they act on the sender's own memory of the delivery.
    keyboard = (None if group is not None
                else _remembered_kb(lang, redeliver_token, remembered) if remembered is not None
                else _nudge_kb(lang, redeliver_token, lossless, photos=photos, items=len(items_with_paths)))
    # See _reply_image: this is also reached from the redeliver button.
    message = update.effective_message

    if len(items_with_paths) == 1:
        item, path = items_with_paths[0]
        shape = (await shape_of(path) if item.kind == "video" and not lossless
                 and not getattr(item, "file_id", None) else {})
        if group is None and item.kind in ("video", "audio") and not getattr(item, "file_id", None) \
                and not probing.exhausted:
            found = await video.details(path, probing)
            if found:
                if remembered is not None:
                    remembered["details"] = found
                    keyboard = _remembered_kb(lang, redeliver_token, remembered)
                else:
                    keyboard = _nudge_kb(lang, redeliver_token, lossless, photos=photos,
                                         items=len(items_with_paths), details=found)
        # Streamed from disk by python-telegram-bot rather than read into memory here first.
        with _media_source(item, path) as f:
            if lossless:
                sent = await message.reply_document(
                    f, filename=named(item, path),
                    caption=caption, parse_mode=ParseMode.HTML, reply_markup=keyboard,
                    read_timeout=120, write_timeout=120,
                    disable_content_type_detection=True,
                )
            elif item.kind == "video":
                sent = await message.reply_video(
                    f, filename=named(item, path),
                    caption=caption, parse_mode=ParseMode.HTML, reply_markup=keyboard,
                    read_timeout=120, write_timeout=120,
                    **shape,
                )
            elif item.kind == "animation":
                # only ever a stored file id (sent_files.KINDS)
                sent = await message.reply_animation(
                    f, caption=caption, parse_mode=ParseMode.HTML, reply_markup=keyboard,
                    read_timeout=120, write_timeout=120,
                )
            elif item.kind == "audio":
                sent = await message.reply_audio(
                    f, caption=caption, parse_mode=ParseMode.HTML, reply_markup=keyboard, title=(title or None) and title[:64],
                    filename=merge.file_name("audio", path, title=title), duration=duration or None,
                    read_timeout=120, write_timeout=120,
                )
            else:
                sent = await message.reply_photo(
                    f, caption=caption, parse_mode=ParseMode.HTML, reply_markup=keyboard,
                    read_timeout=120, write_timeout=120,
                )
        file_id = _file_id_of(sent, item.kind, lossless)
        # A video without sound is an animation to Telegram, and is sent again as one.
        silent = not lossless and item.kind == "video" and getattr(sent, "video", None) is None
        _delivered()
        return [("animation" if silent else item.kind, file_id)] if file_id else None

    # An album.
    sent_ids: "list[tuple[str, str]] | None" = []
    for chunk_start in range(0, len(items_with_paths), 10):
        chunk = items_with_paths[chunk_start:chunk_start + 10]
        shapes = [await shape_of(path) if item.kind == "video" and not lossless
                  and not getattr(item, "file_id", None) else {}
                  for item, path in chunk]
        handles = [getattr(item, "file_id", None) or open(path, "rb") for item, path in chunk]
        try:
            group = []
            for n, ((item, path), handle) in enumerate(zip(chunk, handles)):
                cap = caption if (chunk_start == 0 and n == 0) else None
                if lossless:
                    group.append(InputMediaDocument(
                        handle, filename=named(item, path, chunk_start + n + 1),
                        caption=cap, parse_mode=ParseMode.HTML, disable_content_type_detection=True))
                elif item.kind == "video":
                    group.append(InputMediaVideo(handle, filename=named(item, path, chunk_start + n + 1),
                                                 caption=cap, parse_mode=ParseMode.HTML, **shapes[n]))
                else:
                    group.append(InputMediaPhoto(handle, caption=cap, parse_mode=ParseMode.HTML))
            sent_group = await message.reply_media_group(
                group, read_timeout=120, write_timeout=120)
        finally:
            for handle in handles:
                if not isinstance(handle, str):
                    handle.close()
        try:
            sent_group = list(sent_group)
        except TypeError:
            sent_group = []
        # An animation's id cannot go into another album: such an album is not stored.
        file_ids = [None if getattr(sent, "animation", None) else _file_id_of(sent, item.kind, lossless)
                    for (item, _), sent in zip(chunk, sent_group)]
        if sent_ids is not None and len(sent_group) == len(chunk) and all(file_ids):
            sent_ids += [(item.kind, file_id) for (item, _), file_id in zip(chunk, file_ids)]
        else:
            sent_ids = None
    _delivered()
    if keyboard is not None:
        await message.reply_text(
            i18n.t(lang, "album_delivered", count=len(items_with_paths)),
            reply_markup=keyboard)
    return sent_ids


# The link the store files a post under.
async def _post_link(platform: str, url: str) -> str:
    if not sent_files.enabled():
        return url
    link, hash_mark, mark = url.partition("#")
    return await platforms.full_link(platform, link) + hash_mark + mark


# After a delivery from bytes: keep the file ids Telegram gave (sent_files.py), so the next person who sends this post
# gets it without a download. Never raises: a failed write is a line in the log and nothing else, and never touches the
# delivery.
async def _store_sent_files(user_id: int, platform: str, url: str, lossless: bool, sent,
                            large_bytes: "int | None" = None) -> None:
    if not sent_files.usable(user_id) or not sent:
        return
    try:
        items = sent_files.encode_items(sent)
        if items is None:
            return
        key = sent_files.post_key(platform, url, lossless)
        await asyncio.to_thread(sent_files_put, key, items, large_bytes)
        sent_files.remember(key, items, sent_files._clock(), sent_files._clock().date(), large_bytes)
        sent_files.note("stored")
    except Exception as exc:
        logger.warning("The sent-file store could not be written (%s)", type(exc).__name__)


# The row filed under this key, from the memory of recent ones or the database; None without one.
async def _stored_row(key):
    # A post many people send within minutes is read from the database once (sent_files.recall).
    row = sent_files.recall(key)
    if row is not None:
        sent_files.note("remembered")
        return row
    row = await asyncio.to_thread(sent_files_get, key)
    if row is not None:
        sent_files.remember(key, *row)
    return row


async def _forget_sent_files(key) -> None:
    sent_files.forget(key)
    try:
        await asyncio.to_thread(sent_files_drop, key)
    except Exception as exc:
        logger.warning("The sent-file store could not drop a row (%s)", type(exc).__name__)


# Send this post again from the file ids stored when it was last delivered (sent_files.py).
async def _resend_by_file_id(update, context, lang, status, platform: str, url: str,
                             lossless_override: "bool | None", sent_url: "str | None" = None,
                             seen_public: bool = False, beyond: bool = False) -> "bool | None":
    user_id = update.effective_user.id
    if not sent_files.usable(user_id):
        return None
    try:
        if lossless_override is None:
            lossless = await asyncio.to_thread(get_lossless_enabled, user_id)
        else:
            lossless = lossless_override
        key = sent_files.post_key(platform, url, lossless)
        row = await _stored_row(key)
        if row is None and lossless and lossless_override is None:
            # A large video goes as a video whatever the person's setting (_send_large), so that is how it is filed.
            other = sent_files.post_key(platform, url, False)
            found = await _stored_row(other)
            if found is not None and found[3]:
                key, row, lossless = other, found, False
    except Exception as exc:
        # A database that hiccups costs a normal fetch, never a failed delivery.
        logger.warning("The sent-file store could not be read (%s)", type(exc).__name__)
        sent_files.note("miss")
        return None
    pairs = sent_files.decode_items(row[0]) if row and (row[3] or not beyond) else None
    if pairs is None:
        sent_files.note("miss")
        return None
    fresh = sent_files.is_fresh(row[1])
    sent_files.note("hit" if fresh else "stale")

    async with lifecycle.busy(update.effective_chat.id, i18n.t(lang, "restarting_send_again")):
        if not fresh and not seen_public:
            try:
                async with _lookups():
                    verdict = await resolvers.lookup(platform, _split_height(url)[0])
            except Exception as exc:
                logger.warning("The post could not be looked up (%s)", type(exc).__name__)
                verdict = "unknown"
            sent_files.note(verdict if verdict in ("present", "missing") else "unknown")
            if verdict == "missing":
                await _forget_sent_files(key)
                return None
            if verdict != "present":
                return None
        size, terms = row[3], None
        if size and (beyond or size > large_files.FREE_MAX_MB * large_files.MB):
            if await _had_before(user_id, platform, url):
                terms = _LargeTerms(False, again=True)
                terms.mb = max(1, round(size / large_files.MB))
                _REPEAT.set(True)
        if terms is None and size and (beyond or size > large_files.FREE_MAX_MB * large_files.MB):
            terms = await _large_terms(context, status, lang, update.effective_chat.id, user_id, size=size,
                                       beyond=size <= large_files.FREE_MAX_MB * large_files.MB)
            if terms is None:
                return False
        # One that costs something is stopped like any large download.
        job = None
        if terms is not None and not terms.again:
            job = _Download(asyncio.current_task())
            _large_jobs.setdefault(user_id, []).append(job)
        token = _remember_delivery(context, platform, sent_url or url, lossless)
        try:
            await _send_media(update, context, [(file, None) for file in sent_files.stored_files(pairs)], lang,
                              lossless=lossless, redeliver_token=token)
            if job is not None:
                job.sent = True
            if terms is not None:
                terms.settled = True
                note_stat("link_extra", "large_file_again")
                await status.set(context.bot, terms.receipt(lang))
                await _note_had(user_id, platform, url)
            else:
                await status.delete(context.bot)
            note_job(True)
            note_stat("link_site", platform)
            _note_sent(user_id, "stored")
        except asyncio.CancelledError:
            if job is None or not job.by_person:
                await _large_undo(user_id, terms)
                raise
            terms.settled = True
            if hasattr(job.task, "uncancel"):
                job.task.uncancel()
            note_tap("large.cancelled")
            await status.set(context.bot, await _large_stopped(lang, user_id, terms))
            return False
        except Exception as exc:
            await _large_undo(user_id, terms)
            if isinstance(exc, BadRequest):
                await _forget_sent_files(key)
            if sent_files.is_invalid_file_id(exc):
                sent_files.note("invalid")
                logger.info("A stored file id was refused (%s)", type(exc).__name__)
                context.user_data.get("redeliver", {}).pop(token, None)
                return None
            note_job(False)
            # The kind of failure only, in the log and to the person: the text of an error from these ids could carry
            # one.
            logger.warning("Delivering %s from the stored file ids failed (%s)", platform,
                           type(exc).__name__)
            await status.set(context.bot,
                             i18n.t(lang, "download_failed", error=type(exc).__name__),
                             **NO_PREVIEW)
            return False
        finally:
            if job is not None:
                _large_jobs[user_id].remove(job)
                if not _large_jobs[user_id]:
                    del _large_jobs[user_id]
    try:
        # Used today.
        if not fresh:
            await asyncio.to_thread(sent_files_confirmed, key)
            sent_files.note_used(key, confirmed_at=sent_files._clock())
        elif not sent_files.used_today(key):
            await asyncio.to_thread(sent_files_used, key)
            sent_files.note_used(key)
    except Exception as exc:
        logger.warning("The sent-file store could not be updated (%s)", type(exc).__name__)
    return True


# The whole download path: pick a route that is working, fetch, send.
async def _resolve_and_send(update: Update, context: ContextTypes.DEFAULT_TYPE,
                            platform: str, url: str, status=None,
                            quiet_if_missing: bool = False,
                            lossless_override: bool | None = None,
                            from_redo: bool = False,
                            title: "str | None" = None, duration: "int | None" = None,
                            seen_public: bool = False) -> "bool | None":
    lang = await i18n.get_lang(update.effective_user.id, context)
    _, best, best_paid = _split_best(url)
    fetch_url, height, exact, sound = _split_choice(url)
    limited = not sound and await _limited(update.effective_user.id)
    beyond = limited and (best_paid or (exact and (height or 0) > free_limits.HEIGHT)
                          or free_limits.too_long(duration))
    if sound:
        lossless_override = False
    if best:
        lossless_override = True
    group = _GROUP.get()
    if lossless_override is None and group is not None:
        lossless_override = group["as_file"]
    # A download outlasts the shutdown grace period, so starting one now would end in silence.
    refusal = await refuse_new_work(
        lang, update.effective_user.id, update.effective_chat.id
    )
    if refusal:
        if status is None:
            await update.effective_message.reply_text(refusal)
        else:
            await status.set(context.bot, refusal)
        return False

    status = await _open_status(update, context, i18n.t(lang, "fetching"), status)

    refreshing = _REFRESH.get() is not None
    # What the store files the post under: the post, not the share link that leads to it.
    plain_post = url if sound else await _post_link(platform, url)
    post_url = plain_post + _FREE_MARK if limited and not beyond else plain_post
    resent = None if sound or refreshing else await _resend_by_file_id(
        update, context, lang, status, platform, post_url, lossless_override, sent_url=url,
        seen_public=seen_public, **({"beyond": True} if beyond else {}))
    # A large copy somebody else had: sent at once to a person who has had it before (it takes nothing).
    large_copy = not sound and not refreshing and post_url != plain_post
    if resent is None and large_copy and await _had_before(update.effective_user.id, platform, plain_post):
        resent = await _resend_by_file_id(
            update, context, lang, status, platform, plain_post, lossless_override, sent_url=url,
            seen_public=seen_public, beyond=True)
    if resent is not None:
        if resent:
            await _uncount_repeat(update.effective_user.id)
            await _after_send(update, context, lang)
        return resent

    cached = None if sound or refreshing else delivery_cache.take(update.effective_user.id, platform, url)
    if cached is not None and not limited and update.effective_user.id in _kept_limited:
        delivery_cache.release(cached)
        delivery_cache.drop(update.effective_user.id)
        cached = None
    if from_redo and delivery_cache.usable(update.effective_user.id):
        note_tap("redo.cache.hit" if cached is not None else "redo.cache.miss")
    if cached is not None:
        async with lifecycle.busy(update.effective_chat.id, i18n.t(lang, "restarting_send_again")):
            try:
                if lossless_override is None:
                    delivered_lossless = await asyncio.to_thread(
                        get_lossless_enabled, update.effective_user.id)
                else:
                    delivered_lossless = lossless_override
                token = _remember_delivery(context, platform, url, delivered_lossless)
                sent = await _send_media(update, context, list(cached.items), lang,
                                         lossless=delivered_lossless, redeliver_token=token)
                await status.delete(context.bot)
                note_job(True)
                note_stat("link_site", platform)
                _note_sent(update.effective_user.id, "kept", _kb(path for _, path in cached.items))
                await _uncount_repeat(update.effective_user.id)
                await _store_sent_files(update.effective_user.id, platform, post_url, delivered_lossless, sent)
            except Exception as exc:
                note_job(False)
                # The kind of failure only, in the log and to the person: the text of an error from these files would
                # carry their path.
                logger.warning("Delivering %s from the kept files failed (%s)", platform,
                               type(exc).__name__)
                await status.set(context.bot,
                                 i18n.t(lang, "download_failed", error=type(exc).__name__),
                                 **NO_PREVIEW)
                return False
            finally:
                delivery_cache.release(cached)
        await _after_send(update, context, lang)
        return True

    async def as_large(**how) -> bool:
        if large_copy:
            sent = await _resend_by_file_id(update, context, lang, status, platform, plain_post, lossless_override,
                                            sent_url=url, seen_public=True, beyond=True)
            if sent is not None:
                if sent:
                    await _after_send(update, context, lang)
                return sent
        return await _large_download(update, context, status, lang, platform, url, plain_post, duration=duration, **how)

    if _slots().locked() or _user_slots_full(update.effective_user.id):
        await status.set(context.bot, i18n.t(lang, "queued"))

    paths: list[str] = []
    async with _user_slot(update.effective_user.id), _slots(), lifecycle.busy(
            update.effective_chat.id, i18n.t(lang, "restarting_send_again")):
        if not _disk_room(video.MAX_DOWNLOAD_MB):
            await status.set(context.bot, i18n.t(lang, "download_short_on_space"))
            return False
        if beyond or (best_paid and large_files.CONFIGURED):
            return await _large_download(update, context, status, lang, platform, url, plain_post, beyond=beyond,
                                         duration=duration)
        try:
            async with _shown(context, status, lang, "progress_downloading") as moving:
                told = net.MOVING.set(moving)
                try:
                    resolved = await resolvers.resolve(platform, fetch_url, height=height, exact=exact, sound=sound,
                                                       best=best, **({"free": True} if limited else {}))
                finally:
                    net.MOVING.reset(told)
        except resolvers.NothingWorked as exc:
            logger.info("no route worked for %s: %s", platform, exc)
            note_stat("failed", f"{platform}:{exc.kind}")
            if exc.kind == "missing" and quiet_if_missing:
                return None
            if exc.kind == "too_long":
                return await as_large(beyond=True)
            if exc.kind == "too_big" and large_files.CONFIGURED and not sound:
                return await as_large()
            if exc.kind not in ("missing", "too_big"):
                note_job(False)
            key = {
                "missing": "download_missing",
                "blocked": "download_blocked",
                "too_big": "download_too_big",
            }.get(exc.kind, "download_all_routes_failed")
            await status.set(context.bot, i18n.t(lang, key), **NO_PREVIEW)
            return None if quiet_if_missing and exc.kind != "too_big" else False

        held = _hold_disk(video.MAX_DOWNLOAD_MB)
        try:
            await status.set(context.bot, i18n.t(lang, "downloading"))
            items = resolved.items
            async with _shown(context, status, lang, "progress_downloading") as moving:
                told = net.MOVING.set(moving)
                try:
                    for item in items:
                        paths.append(await resolvers.download(item))
                finally:
                    net.MOVING.reset(told)
            _note_fetched(update.effective_user.id, _kb(paths))
            if len(paths) > 1:
                items, paths[:] = await asyncio.to_thread(_without_duplicates, items, list(paths))
            if limited and await _too_long_here(items, paths):
                _remove_files(paths)
                paths.clear()
                return await as_large(beyond=True)
            if lossless_override is None:
                delivered_lossless = await asyncio.to_thread(
                    get_lossless_enabled, update.effective_user.id)
            else:
                delivered_lossless = lossless_override
            token = None if sound else _remember_delivery(context, platform, url, delivered_lossless)
            sent = await _send_media(update, context, list(zip(items, paths)), lang,
                                     lossless=delivered_lossless, redeliver_token=token,
                                     title=title or getattr(resolved, "title", None), duration=duration)
            await status.delete(context.bot)
            note_job(True)
            await _refreshed(update.effective_user.id)
            note_stat("link_site", platform)
            for item in items:
                note_stat("link_media", f"{platform}:{getattr(item, 'kind', None) or 'other'}")
            _note_sent(update.effective_user.id, "fetched", _kb(paths))
            if not sound:
                kept = delivery_cache.keep(update.effective_user.id, platform, url,
                                           list(zip(items, paths)), _cache_floor_mb())
                if delivery_cache.usable(update.effective_user.id):
                    note_tap("cache.kept" if kept else "cache.not_kept")
                if kept:
                    paths.clear()
                    (_kept_limited.add if limited else _kept_limited.discard)(update.effective_user.id)
                await _store_sent_files(update.effective_user.id, platform, post_url, delivered_lossless, sent)
        except net.TooLarge as exc:
            if not large_files.CONFIGURED or sound:
                await status.set(context.bot, str(exc) or i18n.t(lang, "download_all_routes_failed"), **NO_PREVIEW)
                return False
            for path in paths:
                if path and os.path.exists(path):
                    os.remove(path)
            paths.clear()
            return await as_large()
        except net.FetchError as exc:
            note_job(False)
            note_stat("failed", f"{platform}:fetch")
            await status.set(context.bot, str(exc) or i18n.t(lang, "download_all_routes_failed"), **NO_PREVIEW)
            return False
        except Exception as exc:
            note_job(False)
            logger.exception("Delivering %s via %s failed", platform, resolved.provider)
            await status.set(context.bot, i18n.t(lang, "download_failed", error=exc),
                             **NO_PREVIEW)
            return False
        finally:
            resources.release_disk(held)
            for path in paths:
                try:
                    if path and os.path.exists(path):
                        os.remove(path)
                except OSError:
                    logger.warning("couldn't remove %s", path)

    await _after_send(update, context, lang)
    return True


async def _large_download(update, context, status, lang, platform: str, url: str,
                          post_url: "str | None" = None, beyond: bool = False,
                          duration: "int | None" = None) -> bool:
    chat_id, user_id = update.effective_chat.id, update.effective_user.id
    if await _ask_again(context, status, lang, chat_id, user_id, platform, url, post_url or url, duration):
        return False
    terms = await _large_terms(context, status, lang, chat_id, user_id, **({"beyond": True} if beyond else {}))
    if terms is None:
        return False
    try:
        return await _large_fetch_and_send(update, context, status, lang, platform, url, post_url or url, terms,
                                           beyond)
    finally:
        # Only a free one is still open here: the ⚡ of a paid one are given back where it stopped.
        if terms.free:
            await _large_undo(user_id, terms)


# How one large download is paid for.
class _LargeTerms:
    def __init__(self, free: bool, left: int = 0, again: bool = False):
        self.free, self.left, self.again = free, left, again
        self.mb = self.price = self.after = 0
        self.settled = False
        # how many free ones it took: two when it is that large (_take_another)
        self.count = 1

    def receipt(self, lang: str) -> str:
        if self.again:
            return i18n.t(lang, "large_files_sent_again", mb=self.mb)
        if self.free and self.count > 1:
            return i18n.t(lang, "large_files_sent_free_big", mb=self.mb, big=large_files.FREE_BIG_MB, left=self.left)
        if self.free:
            return i18n.t(lang, "large_files_sent_free", mb=self.mb, left=self.left)
        return i18n.t(lang, "large_files_charged", mb=self.mb, price=self.price, balance=self.after)


# How many free ones a week, and how many at a time: what the database counts by.
def _free_rule() -> "tuple[int, int]":
    return large_files.FREE_COUNT, large_files.FREE_KEEP


# Run a database call that takes something (`take`; None: nothing was taken) to its end even when a shutdown lands in
# the middle of it, and then give back what it took (`undo`).
async def _taken(take, *args, undo):
    taking = asyncio.ensure_future(asyncio.to_thread(take, *args))
    try:
        return await asyncio.shield(taking)
    except asyncio.CancelledError:
        took = await taking
        if took is not None:
            await asyncio.to_thread(undo, took)
        raise


async def _take_another(user_id: int, terms: "_LargeTerms", size: int) -> None:
    if size > large_files.FREE_BIG_MB * large_files.MB:
        left = await asyncio.to_thread(take_another_free_large, user_id, *_free_rule())
        terms.count, terms.left = 2, max(0, left)


# ---- The same link sent again ----
# A database that cannot say counts as "not before".
async def _had_before(user_id: int, platform: str, post_url: str) -> bool:
    if not sent_files.usable(user_id):
        return False
    try:
        return await asyncio.to_thread(had_large, user_id, sent_files.had_key(platform, post_url))
    except Exception as exc:
        logger.warning("Whether a large file was had before could not be read (%s)", type(exc).__name__)
        return False


async def _note_had(user_id: int, platform: str, post_url: str) -> None:
    if not sent_files.usable(user_id):
        return
    try:
        await asyncio.to_thread(note_had_large, user_id, sent_files.had_key(platform, post_url))
    except Exception as exc:
        logger.warning("A large file somebody has had could not be noted (%s)", type(exc).__name__)


AGAIN_PREFIX = "again:"
_AGREED: contextvars.ContextVar = contextvars.ContextVar("agreed_to_pay_again", default=False)


async def _ask_again(context, status, lang, chat_id: int, user_id: int, platform: str, url: str, post_url: str,
                     duration: "int | None") -> bool:
    refreshing = _REFRESH.get() is not None
    if _AGREED.get() or not large_files.available(chat_id) or not (
            refreshing or await _had_before(user_id, platform, post_url)):
        return False
    left = await asyncio.to_thread(free_large_left, user_id, *_free_rule()) if large_files.FREE_COUNT else 0
    if left and await asyncio.to_thread(free_large_mb_this_week) < large_files.FREE_WEEK_MB:
        text = i18n.t(lang, "again_free", left=left)
    elif await asyncio.to_thread(get_large_files_enabled, user_id):
        text = i18n.t(lang, "again_paid", per=large_files.first_price())
    else:
        return False
    token = _remember_card(context, "again", {"platform": platform, "url": url, "duration": duration,
                                              "refresh": refreshing})
    await status.set(context.bot, text, reply_markup=InlineKeyboardMarkup([[
        InlineKeyboardButton(i18n.t(lang, "again_go"), callback_data=f"{AGAIN_PREFIX}go:{token}"),
        InlineKeyboardButton(i18n.t(lang, "again_no"), callback_data=f"{AGAIN_PREFIX}no:{token}")]]))
    note_tap("again.asked")
    return True


async def again_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    user_id, chat_id = update.effective_user.id, update.effective_chat.id
    lang = await i18n.get_lang(user_id, context)
    answer, _, token = (query.data or "")[len(AGAIN_PREFIX):].partition(":")
    # Taken out by the first tap: a second one of a double tap finds nothing.
    remembered = context.user_data.get("again", {}).pop(token, None)
    if remembered is None:
        await query.answer(i18n.t(lang, "quality_expired"), show_alert=True)
        return
    await query.answer()
    if answer != "go":
        await edit_in_place(query.message, context.bot, i18n.t(lang, "again_kept"))
        return
    refusal = await refuse_new_work(lang, user_id, chat_id)
    if refusal is None and _user_pending.get(user_id, 0) >= MAX_PENDING_PER_USER:
        refusal = i18n.t(lang, "download_queue_full", count=MAX_PENDING_PER_USER)
    if refusal:
        await edit_in_place(query.message, context.bot, refusal)
        return
    note_tap("again.agreed")
    platform, url = remembered["platform"], remembered["url"]

    async def deliver():
        _AGREED.set(True)
        await _resolve_and_send(update, context, platform, url, status=LiveMessage.adopt(query.message),
                                duration=remembered.get("duration"))

    async def work():
        refresh = await _refresh_if_due(platform, url) if remembered.get("refresh") else None
        await _refreshing(update, refresh, deliver)

    _spawn_download(context, update, work)


# A repeated link answered from what is kept uses nothing up.
_REPEAT: contextvars.ContextVar = contextvars.ContextVar("link_sent_again", default=False)


async def _uncount_repeat(user_id: int) -> None:
    if not _REPEAT.get():
        return
    try:
        await asyncio.to_thread(uncount_download, user_id)
    except Exception as exc:
        logger.warning("A repeated link could not be taken off the count (%s)", type(exc).__name__)


# Whether this person can have a large file here, and on what terms; None when not, and they have been told why.
async def _large_terms(context, status, lang, chat_id: int, user_id: int,
                       size: "int | None" = None, beyond: bool = False) -> "_LargeTerms | None":
    free, per = large_files.FREE_MAX_MB, large_files.first_price()
    over = (i18n.t(lang, "free_limits_over", height=free_limits.HEIGHT, minutes=free_limits.MINUTES)
            if beyond else "")
    if not large_files.available(chat_id):
        await status.set(context.bot, over or i18n.t(lang, "large_files_private_only", free=free), **NO_PREVIEW)
        return None
    mb = max(1, round(size / large_files.MB)) if size else 0
    week_note = ""
    if large_files.FREE_COUNT:
        # The week's limit is about what this server sends: a stored file sent by its id costs nothing.
        if size or await asyncio.to_thread(free_large_mb_this_week) < large_files.FREE_WEEK_MB:
            left = await _taken(take_free_large, user_id, *_free_rule(),
                                undo=lambda _left: give_back_free_large(user_id, *_free_rule()))
            if left is not None:
                terms = _LargeTerms(True, left)
                terms.mb = mb
                if size:
                    await _take_another(user_id, terms, size)
                return terms
        elif await asyncio.to_thread(free_large_left, user_id, *_free_rule()):
            week_note = i18n.t(lang, "large_files_free_week") + "\n\n"
    if not await asyncio.to_thread(get_large_files_enabled, user_id):
        offer = InlineKeyboardMarkup([[InlineKeyboardButton(
            i18n.t(lang, "large_files_turn_on_button"), callback_data="large:offer")]])
        text = (over + "\n\n" + i18n.t(lang, "free_limits_or_credit", per=per) if beyond
                else i18n.t(lang, "large_files_off", free=free, per=per))
        await status.set(context.bot, week_note + text, reply_markup=offer)
        return None
    terms = _LargeTerms(False)
    if size:
        terms.mb, terms.price = mb, large_files.price_for(size)
        after = await _taken(family_link.spend_stars, user_id, terms.price, "spend", f"large download, {mb} MB",
                             undo=lambda _after: family_link.move_stars(user_id, terms.price, "refund",
                                                                        "large download not delivered"))
        if after is None:
            balance = await asyncio.to_thread(family_link.star_balance, user_id)
            await status.set(context.bot, week_note + i18n.t(lang, "large_files_short", mb=mb, price=terms.price,
                                                            balance=balance))
            return None
        terms.after = after
        return terms
    balance = await asyncio.to_thread(family_link.star_balance, user_id)
    if balance < per:
        text = (over + "\n\n" + i18n.t(lang, "free_limits_no_credit", per=per, balance=balance) if beyond
                else i18n.t(lang, "large_files_no_credit", free=free, per=per, balance=balance))
        await status.set(context.bot, week_note + text)
        return None
    return terms


# Give back what an undelivered large file took: the free one, or the ⚡. Shielded, so that a shutdown does not cut it
# short; never raises.
async def _large_undo(user_id: int, terms: "_LargeTerms | None") -> None:
    if terms is None or terms.settled:
        return
    terms.settled = True
    try:
        if terms.free:
            await asyncio.shield(asyncio.to_thread(give_back_free_large, user_id, *_free_rule(), terms.count))
        elif terms.price:
            await asyncio.shield(asyncio.to_thread(family_link.move_stars, user_id, terms.price, "refund",
                                                   "large download not delivered"))
    except Exception:
        logger.exception("What an undelivered large file took could not be given back")


# What a person's own /cancel costs (_large_download), and the line that says it.
async def _large_stopped(lang: str, user_id: int, terms: _LargeTerms) -> str:
    terms.settled = True
    if terms.free:
        return i18n.t(lang, "large_files_cancelled_free", left=terms.left)
    if not terms.price:
        price = large_files.first_price()
        after = await asyncio.to_thread(family_link.spend_stars, user_id, price, "spend",
                                        "large download cancelled")
        if after is None:
            return i18n.t(lang, "large_files_cancelled")
        terms.price, terms.after = price, after
    return i18n.t(lang, "large_files_cancelled_charged", price=terms.price, balance=terms.after)


async def _large_fetch_and_send(update, context, status, lang, platform: str, url: str, post_url: str,
                                terms: _LargeTerms, beyond: bool = False) -> bool:
    user_id = update.effective_user.id
    free, per = large_files.FREE_MAX_MB, large_files.first_price()
    # About to fetch up to LARGE_MAX_MB: kept deliveries give way first.
    _make_room(large_files.LARGE_MAX_MB)
    room = min(large_files.LARGE_MAX_MB, LARGE_ROOM_MB)
    if not _disk_room(room):
        await status.set(context.bot, i18n.t(lang, "download_short_on_space"))
        return False
    # What /cancel costs, said while it can still be weighed.
    warning = (i18n.t(lang, "large_files_cancel_note_free") if terms.free
               else i18n.t(lang, "large_files_cancel_note", per=per))
    text = (i18n.t(lang, "free_limits_fetching", height=free_limits.HEIGHT, minutes=free_limits.MINUTES) if beyond
            else i18n.t(lang, "large_files_fetching", free=free))
    text += " " + (i18n.t(lang, "large_files_this_one_free", left=terms.left) if terms.free
                   else i18n.t(lang, "large_files_this_one_paid", per=per))
    await status.set(context.bot, text + "\n\n" + warning)
    paths: list[str] = []
    held = _hold_disk(room)
    fetch_url, height, exact = _split_height(url)
    best = _split_best(url)[1]
    details = None
    job = _Download(asyncio.current_task())
    _large_jobs.setdefault(user_id, []).append(job)
    # ⚡ taken and not yet delivered: what a stop gives back.
    owed = 0
    try:
        try:
            async with _shown(context, status, lang, "progress_downloading", warning) as moving:
                told = net.MOVING.set(moving)
                try:
                    resolved = await resolvers.resolve(platform, fetch_url, max_mb=large_files.LARGE_MAX_MB,
                                                       height=height, exact=exact, best=best)
                    for item in resolved.items:
                        paths.append(await resolvers.download(item, max_mb=large_files.LARGE_MAX_MB))
                finally:
                    net.MOVING.reset(told)
        except (resolvers.NothingWorked, net.TooLarge) as exc:
            too_big = isinstance(exc, net.TooLarge) or exc.kind == "too_big"
            if not too_big:
                note_job(False)
            await status.set(context.bot, i18n.t(lang, "large_files_too_big", max=large_files.LARGE_MAX_MB,
                                                 minutes=video.MAX_DURATION_S // 60)
                             if too_big else i18n.t(lang, "download_all_routes_failed"), **NO_PREVIEW)
            return False
        except net.FetchError as exc:
            note_job(False)
            await status.set(context.bot, str(exc) or i18n.t(lang, "download_all_routes_failed"), **NO_PREVIEW)
            return False

        size = sum(os.path.getsize(path) for path in paths)
        _note_fetched(user_id, size // 1024)
        if best and not beyond and size <= large_files.FREE_MAX_MB * large_files.MB:
            _, stored = await _send_large(update, context, list(zip(resolved.items, paths)), lang, status,
                                          as_file=True)
            job.sent = True
            await status.delete(context.bot)
            note_job(True)
            await _refreshed(update.effective_user.id)
            note_stat("link_site", platform)
            _note_sent(user_id, "fetched", size // 1024)
            # Within the free limit after all: no free large download is used for it.
            await _store_large(user_id, platform, post_url, stored)
            return True
        mb = terms.mb = max(1, round(size / large_files.MB))
        if terms.free:
            return await _large_send_free(update, context, status, lang, platform, post_url, terms, job,
                                          list(zip(resolved.items, paths)), size, best)
        price = large_files.price_for(size)
        # A stop that lands while the charge is being written waits for it, so that what was taken is known and given
        # back.
        spending = asyncio.ensure_future(asyncio.to_thread(family_link.spend_stars, user_id, price, "spend",
                                                           f"large download, {mb} MB"))
        try:
            after = await asyncio.shield(spending)
        except asyncio.CancelledError:
            after = await spending
            if after is not None:
                owed = terms.price = price
                terms.after = after
            raise
        if after is None:
            balance = await asyncio.to_thread(family_link.star_balance, user_id)
            await status.set(context.bot, i18n.t(lang, "large_files_short", mb=mb, price=price, balance=balance))
            return False
        owed = terms.price = price
        terms.after = after
        try:
            await status.set(context.bot, i18n.t(lang, "large_files_sending", mb=mb))
            details, stored = await _send_large(update, context, list(zip(resolved.items, paths)), lang, status,
                                                as_file=best, cancel_note=warning)
        except Exception:
            logger.exception("A large download of %s MB could not be sent", mb)
            note_job(False)
            owed = 0
            back = await asyncio.to_thread(family_link.move_stars, user_id, price, "refund",
                                           "large download not delivered")
            await status.set(context.bot, i18n.t(lang, "large_files_send_failed", price=price, balance=back))
            return False
        owed = 0
        job.sent = True
        note_job(True)
        await _refreshed(user_id)
        note_stat("link_site", platform)
        note_stat("link_extra", "large_file")
        _note_sent(user_id, "fetched", size // 1024)
        await _store_large(user_id, platform, post_url, stored, size)
        await _note_had(user_id, platform, post_url)
        row = _details_row(lang, details)
        await status.set(context.bot, terms.receipt(lang),
                         **({"reply_markup": InlineKeyboardMarkup([row])} if row else {}))
        return True
    except asyncio.CancelledError:
        if not job.by_person:
            if owed:
                await asyncio.shield(asyncio.to_thread(
                    family_link.move_stars, user_id, owed, "refund", "large download cancelled"))
            raise
        # before anything else can fail: _large_download's `finally` would give the free one back
        terms.settled = True
        # Stopped by /cancel: the task goes on to its end as if the job had finished.
        task = asyncio.current_task()
        if task is not None and hasattr(task, "uncancel"):
            task.uncancel()
        note_tap("large.cancelled")
        await status.set(context.bot, await _large_stopped(lang, user_id, terms))
        return False
    finally:
        jobs = _large_jobs.get(user_id, [])
        if job in jobs:
            jobs.remove(job)
        if not jobs:
            _large_jobs.pop(user_id, None)
        resources.release_disk(held)
        for path in paths:
            try:
                if path and os.path.exists(path):
                    os.remove(path)
            except OSError:
                logger.warning("couldn't remove %s", path)


# The last part of a free one: counted against the week, sent, nothing charged.
async def _large_send_free(update, context, status, lang, platform: str, post_url: str, terms: _LargeTerms,
                           job: _Download, items, size: int, best: bool) -> bool:
    user_id = update.effective_user.id
    try:
        await asyncio.to_thread(add_free_large_mb, terms.mb)
    except Exception:
        logger.warning("The week's free large downloads could not be counted", exc_info=True)
    await _take_another(user_id, terms, size)
    try:
        await status.set(context.bot, i18n.t(lang, "large_files_sending", mb=terms.mb))
        details, stored = await _send_large(update, context, items, lang, status, as_file=best,
                                            cancel_note=i18n.t(lang, "large_files_cancel_note_free"))
    except Exception:
        logger.exception("A large download of %s MB could not be sent", terms.mb)
        note_job(False)
        await status.set(context.bot, i18n.t(lang, "large_files_send_failed_free"))
        return False
    job.sent = terms.settled = True
    note_job(True)
    await _refreshed(user_id)
    note_stat("link_site", platform)
    note_stat("link_extra", "large_file_free")
    _note_sent(user_id, "fetched", size // 1024)
    await _store_large(user_id, platform, post_url, stored, size)
    await _note_had(user_id, platform, post_url)
    row = _details_row(lang, details)
    await status.set(context.bot, terms.receipt(lang),
                     **({"reply_markup": InlineKeyboardMarkup([row])} if row else {}))
    return True


# person -> their large downloads in progress
_large_jobs: "dict[int, list[_Download]]" = {}


# Stop this person's large downloads.
def cancel_large(user_id: int) -> int:
    return sum(job.stop() for job in list(_large_jobs.get(user_id, [])))


async def _store_large(user_id: int, platform: str, url: str, stored, size: "int | None" = None) -> None:
    if stored is None:
        return
    lossless, sent = stored
    await _store_sent_files(user_id, platform, url, lossless, sent, size)


# The "via @bot" line: the group's setting in a group chat, the person's own elsewhere.
async def _credit_wanted(user_id: int) -> bool:
    group = _GROUP.get()
    if group is not None:
        return group["credit"]
    return await asyncio.to_thread(get_caption_enabled, user_id)


# Returns the ℹ️ Details string (or None), and what the file-id store can keep of the delivery.
async def _send_large(update, context, items_with_paths, lang, status=None,
                      as_file: bool = False, cancel_note: str = "") -> "tuple[str | None, tuple[bool, list] | None]":
    caption = await _caption_for(update, lang)
    probing = video.ProbeRun()
    details = None
    stored = None
    single = len(items_with_paths) == 1

    async def waiting() -> None:
        if status is not None:
            await status.set(context.bot, i18n.t(lang, "transfer_waiting"))

    for number, (item, path) in enumerate(items_with_paths, 1):
        if os.path.getsize(path) > large_files.BOT_API_SEND_BYTES:
            total = os.path.getsize(path)
            shape = await video.probe(path, probing) if item.kind == "video" and not as_file else None
            if single and item.kind in ("video", "audio"):
                details = await video.details(path, probing)
            async with _shown(context, status, lang, "progress_sending", cancel_note) as moving:
                moving.expect(total)
                sent = await big_files.send_document(update.effective_chat.id, path,
                                                     merge.file_name(item.kind, path, 0 if single else number), caption,
                                                     progress=lambda done, _of, moving=moving:
                                                         moving.note(path, done, total),
                                                     waiting=waiting, html=True,
                                                     video=None if shape is None else {
                                                         "duration": shape.duration or 0, "width": shape.width,
                                                         "height": shape.height})
            if single and sent and item.kind in sent_files.KINDS:
                stored = (sent[0] == "document", [(item.kind, sent[1])])
        else:
            lossless = as_file or await asyncio.to_thread(get_lossless_enabled, update.effective_user.id)
            sent = await _send_media(update, context, [(item, path)], lang, probing=probing, lossless=lossless)
            if single and sent:
                stored = (lossless, sent)
    return details, stored


async def _handle_reddit(update: Update, context: ContextTypes.DEFAULT_TYPE, url: str,
                         lossless: bool | None = None):
    lang = await i18n.get_lang(update.effective_user.id, context)
    status = await _open_status(update, context, i18n.t(lang, "fetching"))
    try:
        post = await platforms.fetch_reddit_post(url)
    except Exception as exc:
        await status.set(context.bot, i18n.t(lang, "reddit_fetch_failed", error=exc))
        return

    if platforms.reddit_is_media(post):
        direct_img = platforms.reddit_direct_image_url(post)
        if direct_img:
            try:
                image = await net.fetch_bytes(direct_img)
                await _reply_image_with_button(
                    update, context, image, "reddit", lang, "reddit", url, lossless)
                await status.delete(context.bot)
                await _after_send(update, context, lang)
                return
            except Exception:
                logger.exception("Reddit direct image fetch failed -- falling back")
        # The post has just been read: it is there, unless Reddit says it was taken down.
        await _resolve_and_send(update, context, "reddit", url, status=status, lossless_override=lossless,
                                seen_public=not post.get("removed_by_category"))
        return

    # Text or link post -- render a card instead of just dumping the title.
    title = post.get("title", "")
    selftext = post.get("selftext", "")
    body = title if not selftext else title + "\n\n" + selftext
    subreddit = "r/" + post.get("subreddit", "?")
    author = "u/" + post.get("author", "?")
    score = post.get("score")
    meta = f"{score:,} upvotes" if isinstance(score, int) else ""

    png = await asyncio.to_thread(cards.render_card, "reddit", subreddit, author, body, meta)
    # The cards go through the same switch as the downloads.
    await _reply_image_with_button(
        update, context, png, "reddit_post", lang, "reddit", url, lossless)
    await status.delete(context.bot)
    await _after_send(update, context, lang)


async def _handle_twitter(update: Update, context: ContextTypes.DEFAULT_TYPE, url: str,
                          lossless: bool | None = None):
    lang = await i18n.get_lang(update.effective_user.id, context)
    status = await _open_status(update, context, i18n.t(lang, "fetching"))
    # None only: a refusal, a question or the word on a stopped download is the answer, not a card.
    if await _resolve_and_send(update, context, "twitter", url, status=status,
                               quiet_if_missing=True, lossless_override=lossless) is not None:
        return

    tweet = await platforms.fetch_tweet_syndication(url)
    if tweet:
        # Card meta label ("likes") stays English.
        user = tweet.get("user") or {}
        handle = user.get("screen_name")
        source = f"@{handle}" if handle else "Twitter/X"
        author = user.get("name", "")
        likes = tweet.get("favorite_count")
        meta = f"{likes:,} likes" if isinstance(likes, int) else ""
        png = await asyncio.to_thread(
            cards.render_card, "twitter", source, author, tweet.get("text", ""), meta)
        await _reply_image_with_button(
            update, context, png, "tweet", lang, "twitter", url, lossless)
        await status.delete(context.bot)
        await _after_send(update, context, lang)
        return

    # X blocked the fetch entirely.
    await status.set(context.bot, i18n.t(lang, "twitter_fetch_failed_link", url=url))


# What somebody who has run out is told.
def _allowance_message(lang: str, allowance: dict) -> str:
    key = ("quota_hour" if allowance["scope"] == "hour" else "quota_day")
    text = i18n.t(lang, key, used=allowance[allowance["scope"]],
                  limit=allowance[f"{allowance['scope']}_max"],
                  minutes=allowance["wait_min"])
    if not allowance["donor"]:
        text += "\n\n" + i18n.t(lang, "quota_donor_hint")
    return text + problems.code_line("DL-QUOTA-HOUR" if allowance["scope"] == "hour" else "DL-QUOTA-DAY")


# ---- /refresh ----
# /refresh, sent as a reply to a link, fetches it again. A group never sees it: group_router answers groups.
REFRESH_EVERY_S = 24 * 60 * 60
_REFRESH: contextvars.ContextVar = contextvars.ContextVar("refresh", default=None)
# posts being refreshed right now, by refresh key
_refreshing_now: set = set()


class _Refresh:
    def __init__(self, platform: str, url: str):
        self.platform, self.url = platform, url
        self.key = sent_files.refresh_key(platform, url)
        self.done = False


# The quality marks a stored row can carry, for sent_files.variant_keys. Sound is never stored.
def _variant_marks() -> list:
    heights = sorted(set(resolvers.COBALT_HEIGHTS) | {q for q in groups.QUALITIES if isinstance(q, int) and q > 0})
    marks = [_BEST_MARK, _BEST_PAID_MARK]
    marks += [f"{_CAP_MARK}{h}" for h in heights] + [f"{_EXACT_MARK}{h}" for h in heights]
    return marks + [mark + _FREE_MARK for mark in ("", *marks)]


# Seconds until this post may be refreshed again; 0 when it may be now.
async def _refresh_wait(key) -> int:
    if key in _refreshing_now:
        return REFRESH_EVERY_S
    try:
        last = await asyncio.to_thread(refreshed_at, key)
    except Exception as exc:
        logger.warning("When the post was last refreshed could not be read (%s)", type(exc).__name__)
        return 0
    if last is None:
        return 0
    left = REFRESH_EVERY_S - (datetime.now(timezone.utc) - last).total_seconds()
    return max(0, int(left))


# A _Refresh for this post if it may be refreshed now, else None (the job then runs as usual).
async def _refresh_if_due(platform: str, url: str) -> "_Refresh | None":
    refresh = _Refresh(platform, url)
    return refresh if not await _refresh_wait(refresh.key) else None


# Run one delivery (`deliver`) as a refresh.
async def _refreshing(update, refresh: "_Refresh | None", deliver) -> None:
    if refresh is None or refresh.key in _refreshing_now:
        await deliver()
        return
    _refreshing_now.add(refresh.key)
    token = _REFRESH.set(refresh)
    try:
        note_tap("refresh.started")
        await deliver()
    finally:
        _REFRESH.reset(token)
        _refreshing_now.discard(refresh.key)
        if refresh.done:
            note_tap("refresh.delivered")
            try:
                await asyncio.to_thread(mark_refreshed, refresh.key)
            except Exception as exc:
                logger.warning("The refresh could not be noted (%s)", type(exc).__name__)


# Called where a fetched delivery has gone out, before it is stored.
async def _refreshed(user_id: int) -> None:
    refresh = _REFRESH.get()
    if refresh is None or refresh.done:
        return
    refresh.done = True
    keys = sent_files.variant_keys(refresh.platform, refresh.url, _variant_marks())
    for key in keys:
        sent_files.forget(key)
    try:
        await asyncio.to_thread(sent_files_drop_many, keys)
    except Exception as exc:
        logger.warning("The stored copies of a refreshed post could not be dropped (%s)", type(exc).__name__)
    delivery_cache.drop(user_id)


# The (platform, link) a message names, for /refresh.
def _refresh_target(context, message) -> "tuple[str, str] | None":
    if message is None:
        return None
    markup = getattr(message, "reply_markup", None)
    for row in getattr(markup, "inline_keyboard", None) or ():
        for button in row:
            data = getattr(button, "callback_data", None)
            if isinstance(data, str) and data.startswith(REDELIVER_PREFIX):
                remembered = context.user_data.get("redeliver", {}).get(data[len(REDELIVER_PREFIX):])
                if remembered and remembered.get("platform") and remembered.get("url"):
                    return remembered["platform"], remembered["url"]
    texts = [message.text or "", message.caption or ""]
    for entity in list(message.entities or ()) + list(message.caption_entities or ()):
        if getattr(entity, "url", None):
            texts.append(entity.url)
    return platforms.detect_platform("\n".join(text for text in texts if text))


async def refresh_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.effective_message
    if message is None or update.effective_chat is None or update.effective_chat.type != "private":
        return
    lang = await i18n.get_lang(update.effective_user.id, context)
    found = _refresh_target(context, message.reply_to_message)
    if found is None:
        note_tap("refresh.how")
        await message.reply_text(i18n.t(lang, "refresh_how"))
        return
    platform, url = found
    refresh = _Refresh(platform, await _post_link(platform, url))
    wait = await _refresh_wait(refresh.key)
    if wait:
        note_tap("refresh.too_soon")
        await message.reply_text(i18n.t(lang, "refresh_too_soon", hours=max(1, math.ceil(wait / 3600))))
        await _start_link(update, context, platform, url)
        return
    await _start_link(update, context, platform, url, refresh=refresh)


async def handle_link(update: Update, context: ContextTypes.DEFAULT_TYPE):
    detected = platforms.detect_platform(update.message.text or update.message.caption or "")
    if not detected:
        return
    platform, url = detected
    # A group's quality cap (groups.py), on the platforms that go straight down the download path.
    group = _GROUP.get()
    if group is not None and platform not in ("reddit", "twitter"):
        url = _with_group_quality(url, group["quality"])
    await _start_link(update, context, platform, url)


# Everything a link goes through once it is known.
async def _start_link(update: Update, context: ContextTypes.DEFAULT_TYPE, platform: str, url: str,
                      refresh: "_Refresh | None" = None) -> None:
    # Before every check below, so that a link refused for any reason still counts as the latest one.
    found = delivery_cache.note_link(update.effective_user.id, platform, url)
    if found == delivery_cache.NOTED_AGAIN_CACHED:
        # counts only: how often the same link comes back
        note_tap("link.again.cached")
    elif found == delivery_cache.NOTED_AGAIN_NOT_CACHED:
        note_tap("link.again.not_cached")
    again = refresh is None and found in (delivery_cache.NOTED_AGAIN_CACHED, delivery_cache.NOTED_AGAIN_NOT_CACHED)

    # The same person, in the same chat.
    key = (update.effective_chat.id, update.effective_user.id, platform, url)
    if _already_in_flight(key):
        await _answer_duplicate(update)
        return
    stamp = _in_flight[key] = time.monotonic()
    spawned = False
    try:
        # Asked once, here, for every platform.
        lang = await i18n.get_lang(update.effective_user.id, context)
        refusal = await refuse_new_work(lang, update.effective_user.id, update.effective_chat.id)
        if refusal:
            await update.message.reply_text(refusal)
            return

        # A share of the day, per person.
        if _user_pending.get(update.effective_user.id, 0) >= MAX_PENDING_PER_USER:
            await update.message.reply_text(
                i18n.t(lang, "download_queue_full", count=MAX_PENDING_PER_USER))
            return
        allowance = await asyncio.to_thread(_allowance_of, update.effective_user.id)
        if not allowance["allowed"]:
            await update.message.reply_text(_allowance_message(lang, allowance))
            return
        # A link that already carries a quality (/refresh of a delivery picked from a card) is fetched in that quality.
        picking = platform in resolvers.PICK_PLATFORMS and _GROUP.get() is None and "#" not in url
        if not picking:
            await asyncio.to_thread(record_download, update.effective_user.id, platform)
        # Where links come from: numbers only, to see what a group's share of the cost is.
        note_stat("link_place", "private" if _GROUP.get() is None else "group")

        async def deliver():
            if platform == "reddit":
                await _handle_reddit(update, context, url)
            elif platform == "twitter":
                await _handle_twitter(update, context, url)
            elif picking:
                await _offer_choices(update, context, platform, url, refresh=refresh is not None)
            else:
                await _resolve_and_send(update, context, platform, url)

        async def work():
            _REPEAT.set(again and not picking)
            await _refreshing(update, refresh, deliver)

        _spawn_download(context, update, work, in_flight=key)
        spawned = True
    finally:
        # Every way out that did not start the job takes the mark back.
        if not spawned:
            _clear_in_flight(key, stamp)


PICK_PREFIX = "pick:"
PICK_MEMORY = 5
PICK_AUDIO = "a"
PICK_BEST = "b"


# The link, the title and length, and the qualities a card offered, under a short token the buttons carry.
def _remember_pick(context, platform: str, url: str, found: "resolvers.Choices", refresh: bool = False) -> str:
    card = {"platform": platform, "url": url, "title": (found.title or "")[:200], "duration": found.duration,
            "qualities": [quality for quality, _, _ in found.qualities], "audio": bool(found.audio),
            "best": found.best is not None, "best_free": bool(found.best and found.best[3])}
    if refresh:
        # Shown for /refresh: the quality picked is fetched again (pick_callback).
        card["refresh"] = True
    return _remember_card(context, "picks", card)


# Keep what a message with buttons is about, under a token the buttons carry; the oldest of PICK_MEMORY goes.
def _remember_card(context, kind: str, card: dict) -> str:
    memory = context.user_data.setdefault(kind, {})
    while len(memory) >= PICK_MEMORY:
        memory.pop(next(iter(memory)))
    token = uuid.uuid4().hex[:10]
    memory[token] = {**card, "at": time.time()}
    return token


def _size_label(lang: str, size: int) -> str:
    mb = size / large_files.MB
    return i18n.t(lang, "quality_size", mb=f"{mb:.1f}" if mb < 10 else f"{mb:.0f}")


# The card's Best button: the quality, with the frame rate after it when over 30, and the size.
def _best_label(lang: str, best: "tuple[int, int, int, bool]") -> str:
    quality, fps, size, free = best
    shown = f"{quality}p{fps if fps > 30 else ''}"
    return i18n.t(lang, "quality_best_button", quality=shown, size=_size_label(lang, size)) + ("" if free else " ⚡")


def _pick_kb(lang: str, token: str, found: "resolvers.Choices") -> InlineKeyboardMarkup:
    buttons = [InlineKeyboardButton(f"{'🎬' if free else '⚡'} {quality}p · {_size_label(lang, size)}",
                                    callback_data=f"{PICK_PREFIX}{token}:{quality}")
               for quality, size, free in found.qualities]
    rows = [buttons[n:n + 2] for n in range(0, len(buttons), 2)]
    if found.best is not None:
        rows.insert(0, [InlineKeyboardButton(_best_label(lang, found.best),
                                             callback_data=f"{PICK_PREFIX}{token}:{PICK_BEST}")])
    if found.audio:
        rows.append([InlineKeyboardButton(f"{i18n.t(lang, 'quality_audio')} · {_size_label(lang, found.audio)}",
                                          callback_data=f"{PICK_PREFIX}{token}:{PICK_AUDIO}")])
    convert = sibling_bots_keyboard_row(BOT.key, only="convert")
    if convert:
        rows.append([InlineKeyboardButton(i18n.t(lang, "quality_more_button"), url=convert[0].url)])
    return InlineKeyboardMarkup(rows)


# The card for somebody without a donation (free_limits.py).
def _within_free(found: "resolvers.Choices") -> "resolvers.Choices":
    long = free_limits.too_long(found.duration)
    best = found.best
    sharper = [each for each in found.qualities if each[0] > free_limits.HEIGHT]
    if best is None and sharper:
        quality, size, _ = max(sharper)
        best = (quality, 0, size, False)
    if best is not None:
        best = (*best[:3], best[3] and best[0] <= free_limits.HEIGHT and not long)
    qualities = sorted(((quality, size, free and not long) for quality, size, free in found.qualities
                        if quality <= free_limits.HEIGHT), reverse=True)
    if not large_files.CONFIGURED:
        qualities = [each for each in qualities if each[2]]
        best = best if best is not None and best[3] else None
    return dataclasses.replace(found, qualities=qualities, best=best)


def _pick_caption(lang: str, found: "resolvers.Choices", limited: bool = False) -> str:
    lines = []
    if found.title:
        lines.append("🎞 " + found.title[:300])
    if found.duration:
        minutes, seconds = divmod(int(found.duration), 60)
        hours, minutes = divmod(minutes, 60)
        lines.append("⏱ " + (f"{hours}:{minutes:02d}:{seconds:02d}" if hours else f"{minutes}:{seconds:02d}"))
    tail = []
    if found.best is not None:
        tail.append(i18n.t(lang, "quality_best_note"))
    if any(not free for _, _, free in found.qualities) or (found.best is not None and not found.best[3]):
        note = (i18n.t(lang, "quality_limited_note", free=video.MAX_DOWNLOAD_MB, height=free_limits.HEIGHT,
                       minutes=free_limits.MINUTES) if limited
                else i18n.t(lang, "quality_paid_note", free=video.MAX_DOWNLOAD_MB))
        tail.append(note + _large_free_line(lang))
    tail.append(i18n.t(lang, "quality_choose_or_sound" if found.audio else "quality_choose"))
    return "\n".join(lines) + ("\n\n" if lines else "") + "\n\n".join(tail)


# List the versions (`resolvers.choices`), then send the card or, when nothing is worth a choice.
async def _offer_choices(update: Update, context: ContextTypes.DEFAULT_TYPE, platform: str, url: str,
                         refresh: bool = False) -> None:
    lang = await i18n.get_lang(update.effective_user.id, context)
    status = await _open_status(update, context, i18n.t(lang, "fetching"))
    paid_bytes = large_files.LARGE_MAX_MB * large_files.MB if large_files.CONFIGURED else 0
    async with _lookups():
        found = await resolvers.choices(platform, url, paid_bytes)
    if found is None:
        note_tap("pick.not_listed")
        await asyncio.to_thread(record_download, update.effective_user.id, platform)
        await _resolve_and_send(update, context, platform, url, status=status)
        return
    limited = await _limited(update.effective_user.id)
    if limited:
        found = _within_free(found)
    token = _remember_pick(context, platform, url, found, refresh=refresh)
    caption, keyboard = _pick_caption(lang, found, limited), _pick_kb(lang, token, found)
    message = update.effective_message
    card = None
    if found.thumbnail:
        try:
            card = await message.reply_photo(found.thumbnail, caption=caption, reply_markup=keyboard)
        except Exception as exc:
            logger.info("The picker's picture was not sent (%s)", type(exc).__name__)
    if card is None:
        await message.reply_text(caption, reply_markup=keyboard, **NO_PREVIEW)
    await status.delete(context.bot)
    note_tap("pick.offered")


def _parse_pick(data: str) -> "tuple[str, object] | None":
    token, _, wanted = data[len(PICK_PREFIX):].partition(":")
    if wanted == PICK_AUDIO:
        return token, resolvers.AUDIO
    if wanted == PICK_BEST:
        return token, resolvers.BEST
    return (token, int(wanted)) if wanted.isdigit() else None


async def pick_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    user_id, chat_id = update.effective_user.id, update.effective_chat.id
    lang = await i18n.get_lang(user_id, context)
    parsed = _parse_pick(query.data or "")
    remembered = context.user_data.get("picks", {}).get(parsed[0]) if parsed else None
    choice = parsed[1] if parsed else None
    sound = choice == resolvers.AUDIO
    best = choice == resolvers.BEST
    if not remembered or (sound and not remembered.get("audio")) or (best and not remembered.get("best")) or (
            not sound and not best and choice not in remembered.get("qualities", ())):
        note_tap("pick.expired")
        await query.answer(i18n.t(lang, "quality_expired"), show_alert=True)
        return
    platform = remembered["platform"]
    url = (_with_sound(remembered["url"]) if sound
           else _with_best(remembered["url"], paid=not remembered.get("best_free")) if best
           else _with_height(remembered["url"], choice))
    key = (chat_id, user_id, platform, url)
    if _already_in_flight(key):
        await query.answer("👌")
        return
    await query.answer()
    refusal = await refuse_new_work(lang, user_id, chat_id)
    if refusal:
        await query.message.reply_text(refusal)
        return
    if _user_pending.get(user_id, 0) >= MAX_PENDING_PER_USER:
        await query.message.reply_text(i18n.t(lang, "download_queue_full", count=MAX_PENDING_PER_USER))
        return
    allowance = await asyncio.to_thread(_allowance_of, user_id)
    if not allowance["allowed"]:
        await query.message.reply_text(_allowance_message(lang, allowance))
        return
    await asyncio.to_thread(record_download, user_id, platform)
    note_tap("pick.audio" if sound else "pick.best" if best else f"pick.{choice}p")
    again = not sound and delivery_cache.note_link(user_id, platform, url) in (
        delivery_cache.NOTED_AGAIN_CACHED, delivery_cache.NOTED_AGAIN_NOT_CACHED)
    stamp = _in_flight[key] = time.monotonic()
    spawned = False
    try:

        async def deliver():
            await _resolve_and_send(update, context, platform, url, title=remembered.get("title"),
                                    duration=remembered.get("duration"))

        async def work():
            _REPEAT.set(again)
            refresh = None
            if remembered.get("refresh") and not sound:
                refresh = await _refresh_if_due(platform, url)
            await _refreshing(update, refresh, deliver)

        _spawn_download(context, update, work, in_flight=key)
        spawned = True
    finally:
        if not spawned:
            _clear_in_flight(key, stamp)


# ---- Inline mode (inline.py says what it is and why it works this way) ----
# The post, when it was sent before and may be sent again without asking anybody.
async def _inline_kept(user_id: int, lang: str, platform: str, url: str):
    if not sent_files.usable(user_id):
        return None
    post = await _post_link(platform, url)
    if await _limited(user_id):
        post += _FREE_MARK
    row = await _stored_row(sent_files.post_key(platform, post, False))
    if row is None or row[3] or not sent_files.is_fresh(row[1]):
        return None
    return inline.kept_result(lang, sent_files.decode_items(row[0]), _media_caption(lang, False))


# Every site for premium users (anybody who has donated); inline.PREMIUM_ONLY for nobody else.
async def _inline_allowed(user_id: int, platform: str) -> bool:
    return platform not in inline.PREMIUM_ONLY or not await _limited(user_id)


async def inline_query(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.inline_query
    user = query.from_user
    lang = await asyncio.to_thread(shared_features._notice_language, user.id, user.language_code)
    detected = platforms.detect_platform(query.query)
    results, button = [], None
    if detected is None:
        button = inline.hint(lang, "inline_hint")
    elif not await _inline_allowed(user.id, detected[0]):
        button = inline.hint(lang, "inline_not_here")
    elif not (await asyncio.to_thread(_allowance_of, user.id))["allowed"]:
        button = inline.hint(lang, "inline_limit")
    else:
        platform, url = detected
        kept = None
        try:
            kept = await asyncio.wait_for(_inline_kept(user.id, lang, platform, url), inline.LOOK_SECONDS)
        except Exception as exc:
            logger.info("Whether a post was sent before could not be read for an inline query (%s)", type(exc).__name__)
        results = [kept or inline.line_result(lang, url, BOT_USERNAME)]
    try:
        await query.answer(results, cache_time=inline.CACHE_SECONDS, is_personal=True, button=button)
    except BadRequest as exc:
        # The person typed on, or the answer took too long: there is a newer query.
        logger.debug("An inline query was not answered (%s)", exc)


# A result was picked.
async def inline_chosen(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chosen = update.chosen_inline_result
    user, message_id = chosen.from_user, chosen.inline_message_id
    detected = platforms.detect_platform(chosen.query)
    if detected is None or not await _inline_allowed(user.id, detected[0]):
        return
    platform, url = detected
    if chosen.result_id == inline.KEPT:
        await asyncio.to_thread(record_download, user.id, platform)
        note_job(True)
        note_stat("link_site", platform)
        note_stat("link_place", "inline")
        _PLACE.set("inline")
        _note_sent(user.id, "stored")
        return
    if not message_id:
        return
    lang = await asyncio.to_thread(shared_features._notice_language, user.id, user.language_code)
    if (lifecycle.is_paused() or lifecycle.is_draining() or _user_pending.get(user.id, 0) >= MAX_PENDING_PER_USER
            or not (await asyncio.to_thread(_allowance_of, user.id))["allowed"]):
        await _inline_link_only(context.bot, message_id, url)
        return
    await asyncio.to_thread(record_download, user.id, platform)
    note_stat("link_place", "inline")

    async def work():
        await _counted_channel_job(_inline_job(context.bot, user.id, lang, message_id, platform, url))

    _spawn_download(context, update, work)


# A message sent through inline mode carries its link.
async def own_inline_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    raise ApplicationHandlerStop


async def _inline_link_only(bot, message_id: str, url: str) -> None:
    try:
        await bot.edit_message_text(url, inline_message_id=message_id)
    except Exception as exc:
        logger.info("An inline line could not be turned into its link (%s)", type(exc).__name__)


async def _inline_job(bot, user_id: int, lang: str, message_id: str, platform: str, url: str) -> None:
    delivered = False
    try:
        delivered = await _inline_fetch(bot, user_id, lang, message_id, platform, url)
    except (resolvers.NothingWorked, net.FetchError, net.TooLarge) as exc:
        kind = getattr(exc, "kind", None)
        logger.info("An inline link stays a link: %s, %s (%s)", platform, type(exc).__name__, kind)
        if kind not in ("missing", "too_big", "too_long") and not isinstance(exc, net.TooLarge):
            note_job(False)
    except Exception:
        note_job(False)
        logger.exception("An inline download failed")
    finally:
        # A shutdown in the middle too: "Downloading…" must not stay for good in somebody's chat.
        if not delivered:
            await asyncio.shield(_inline_link_only(bot, message_id, url))


# Fetch the first file of the post, upload it to the store chat, put it into the line.
async def _inline_fetch(bot, user_id: int, lang: str, message_id: str, platform: str, url: str) -> bool:
    store = inline.store_chat(ADMIN_IDS)
    if store is None:
        logger.warning("Inline mode has no chat to upload to: set DBOT_INLINE_CHAT")
        return False
    limited = await _limited(user_id)
    _PLACE.set("inline")
    path = None
    async with _user_slot(user_id), _slots():
        if not _disk_room(video.MAX_DOWNLOAD_MB):
            return False
        held = _hold_disk(video.MAX_DOWNLOAD_MB)
        try:
            resolved = await resolvers.resolve(platform, url, **({"free": True} if limited else {}))
            item, count = resolved.items[0], len(resolved.items)
            path = await resolvers.download(item)
            _note_fetched(user_id, _kb([path]))
            if limited and await _too_long_here([item], [path]):
                return False
            caption = _media_caption(lang, False)
            if count > 1:
                caption += "\n\n" + html.escape(i18n.t(lang, "inline_album", count=count, username=BOT_USERNAME))
            shape = await _video_shape(path, video.ProbeRun()) if item.kind == "video" else {}
            common = {"disable_notification": True, "read_timeout": 120, "write_timeout": 120}
            with open(path, "rb") as handle:
                sent = (await bot.send_video(store, handle, filename=merge.file_name("video", path),
                                             supports_streaming=True, **shape, **common)
                        if item.kind == "video" else await bot.send_photo(store, handle, **common))
            try:
                file_id = _file_id_of(sent, item.kind, False)
                if file_id is None:
                    return False
                # A video without sound is an animation to Telegram.
                kind = "animation" if item.kind == "video" and getattr(sent, "video", None) is None else item.kind
                await bot.edit_message_media(inline.media(kind, file_id, caption), inline_message_id=message_id)
                _delivered()
            finally:
                try:
                    await asyncio.shield(bot.delete_message(store, sent.message_id))
                except Exception as exc:
                    logger.warning("An inline upload could not be deleted from the store chat (%s)", type(exc).__name__)
            note_job(True)
            note_stat("link_site", platform)
            note_stat("link_media", f"{platform}:{item.kind}")
            _note_sent(user_id, "fetched", _kb([path]))
            if count == 1:
                post = await _post_link(platform, url) + (_FREE_MARK if limited else "")
                await _store_sent_files(user_id, platform, post, False, [(kind, file_id)])
            return True
        finally:
            resources.release_disk(held)
            _remove_files([path] if path else [])


GROUP_TYPES = ("group", "supergroup")
GROUP_COMMANDS = [
    BotCommand("settings", "What gets downloaded here, and how"),
    BotCommand("help", "How the bot works in a group"),
    BotCommand("disclaimer", "The copyright note under files (admins)"),
]


async def _group_settings(chat_id: int) -> dict:
    return groups.normalize(await asyncio.to_thread(get_group_settings, chat_id))


# ---- Group chats ----
# Added to a group, the bot downloads the links people post there and sends what it gets to the chat.
def _group_command(message) -> "str | None":
    text = (message.text or "") if message is not None else ""
    if not text.startswith("/"):
        return None
    name, _, addressee = text.split()[0][1:].partition("@")
    if addressee and (not BOT_USERNAME or addressee.lower() != BOT_USERNAME.lower()):
        return ""
    return name.lower()


# Whether the links people post here reach the bot.
async def _sees_group_messages(bot, chat_id: int) -> bool:
    if getattr(bot, "can_read_all_group_messages", False):
        return True
    try:
        member = await bot.get_chat_member(chat_id, bot.id)
    except Exception:
        return True
    return member.status in ("administrator", "creator")


async def _is_group_admin(bot, chat_id: int, user_id: int) -> bool:
    try:
        member = await bot.get_chat_member(chat_id, user_id)
    except Exception:
        return False
    return member.status in ("administrator", "creator")


# The greeting when the bot is added, and the answer to /start and /help in a group.
async def _group_hello(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    lang = await i18n.get_lang(user.id, context) if user is not None else "en"
    chat_id = update.effective_chat.id
    text = i18n.t(lang, "group_hello")
    if not await _sees_group_messages(context.bot, chat_id):
        text += "\n\n" + i18n.t(lang, "group_cant_see")
    await context.bot.send_message(chat_id, text, **NO_PREVIEW)


def _group_settings_view(lang: str, settings: dict) -> "tuple[str, InlineKeyboardMarkup]":
    def button(label: str, action: str) -> InlineKeyboardButton:
        return InlineKeyboardButton(label, callback_data=groups.PREFIX + action)

    names = {"instagram": "Instagram", "tiktok": "TikTok", "twitter": "X", "pinterest": "Pinterest",
             "reddit": "Reddit", platforms.UNADVERTISED: i18n.t(lang, "group_other_videos")}
    rows = [[button(i18n.t(lang, "group_on" if settings["on"] else "group_paused"), "on")]]
    sites = [button(("✅ " if site in settings["platforms"] else "▫️ ") + names[site], f"p:{site}")
             for site in groups.PLATFORMS]
    rows += [sites[i:i + 2] for i in range(0, len(sites), 2)]
    rows.append([button(("• " if settings["quality"] == video.BEST else "")
                        + i18n.t(lang, "group_quality_best_available"), f"q:{video.BEST}")])
    rows.append([button(("• " if settings["quality"] == q else "")
                        + (i18n.t(lang, "group_quality_best") if q == 0 else f"{q}p"), f"q:{q}")
                 for q in groups.QUALITIES if q != video.BEST])
    rows.append([button(i18n.t(lang, "group_as_file" if settings["as_file"] else "group_as_video"), "as_file")])
    rows.append([button(i18n.t(lang, "group_credit_on" if settings["credit"] else "group_credit_off"), "credit")])
    rows.append([button(i18n.t(lang, {"adder": "group_who_adder", "anyone": "group_anyone",
                                      "admins": "group_admins_only"}[settings["who"]]), "admins")])
    return i18n.t(lang, "group_settings_text", free=video.MAX_DOWNLOAD_MB, height=free_limits.HEIGHT,
                  minutes=free_limits.MINUTES), InlineKeyboardMarkup(rows)


async def group_settings_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    lang = await i18n.get_lang(update.effective_user.id, context)
    text, markup = _group_settings_view(lang, await _group_settings(update.effective_chat.id))
    await update.effective_message.reply_text(text, reply_markup=markup)


# What somebody is to a group, for groups.refusal: an admin of it, whoever added the bot, or neither.
async def _group_role(bot, chat_id: int, user_id: int, settings: dict) -> str:
    if await _is_group_admin(bot, chat_id, user_id):
        return groups.ADMIN
    return groups.ADDER if settings["added_by"] == user_id else groups.MEMBER


# A tap on a group's settings.
async def group_settings_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    chat = update.effective_chat
    lang = await i18n.get_lang(update.effective_user.id, context)
    parsed = groups.parse(query.data or "")
    if parsed is None or chat is None or chat.type not in GROUP_TYPES:
        await query.answer()
        return
    action, value = parsed
    settings = await _group_settings(chat.id)
    role = await _group_role(context.bot, chat.id, update.effective_user.id, settings)
    refused = groups.refusal(settings, action, value, role)
    if refused:
        await query.answer(i18n.t(lang, {"admins": "group_admins_alert", "adder": "group_adder_alert",
                                         "locked": "group_locked_alert"}[refused]), show_alert=True)
        return
    changed = groups.apply(settings, action, value, role)
    if changed is None:
        await query.answer()
        return
    note_active(context, update.effective_user)
    await asyncio.to_thread(set_group_settings, chat.id, changed)
    await query.answer(i18n.t(lang, "group_saved"))
    text, markup = _group_settings_view(lang, changed)
    try:
        await query.edit_message_text(text, reply_markup=markup)
    except BadRequest as exc:
        if "not modified" not in str(exc).lower():
            raise


# Every message from a group chat: /settings, /start and /help, links.
async def group_router(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message, chat, user = update.effective_message, update.effective_chat, update.effective_user
    try:
        command = _group_command(message)
        if message is not None and message.migrate_from_chat_id:
            # The group became a supergroup, which has an id of its own: its settings come along.
            await asyncio.to_thread(move_group_settings, message.migrate_from_chat_id, chat.id)
        elif command == "settings" and user is not None:
            # Counted as having used the bot only for what they send to it.
            note_active(context, user)
            await group_settings_command(update, context)
        elif command in ("start", "help"):
            if user is not None:
                note_active(context, user)
            await _group_hello(update, context)
        elif command == "disclaimer":
            await disclaimer_command(update, context)
        elif command is None and user is not None:
            text = (message.text or message.caption or "") if message is not None else ""
            detected = platforms.detect_platform(text) if text else None
            if detected is not None:
                settings = await _group_settings(chat.id)
                if settings["on"] and detected[0] in settings["platforms"]:
                    note_active(context, user)
                    token = _GROUP.set(settings)
                    try:
                        await handle_link(update, context)
                    finally:
                        _GROUP.reset(token)
    except Exception as exc:
        error = exc

        async def report():
            raise error

        context.application.create_task(report(), update=update)
    raise ApplicationHandlerStop


# Whoever added the bot may change its settings there (groups.py), so who it was is kept with them.
async def _remember_adder(chat_id: int, user) -> None:
    if user is None or user.is_bot:
        return
    raw = await asyncio.to_thread(get_group_settings, chat_id)
    await asyncio.to_thread(set_group_settings, chat_id,
                            dict(raw if isinstance(raw, dict) else {}, added_by=user.id))


# Added to a group: say hello and what it needs.
async def bot_membership_changed(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    change = update.my_chat_member
    if change is not None and change.chat.type == "channel":
        await _channel_membership_changed(update, context)
        return
    if change is None or change.chat.type not in GROUP_TYPES:
        return
    before, now = change.old_chat_member.status, change.new_chat_member.status
    if now in ("left", "kicked"):
        await asyncio.to_thread(forget_group, change.chat.id)
    elif before in ("left", "kicked"):
        await _remember_adder(change.chat.id, change.from_user)
        await _group_hello(update, context)


CHANNEL_RIGHT_TEXTS = {"edit": "channel_right_edit", "post": "channel_right_post",
                       "delete": "channel_right_delete"}
# ---- Channels ----
# An admin of a channel, the bot puts what a link holds into the post itself (channels.py says how, and why that way).
CHANNELS_LISTED = 50


# The channel's settings, and whether they are stored (False: the defaults, never saved).
async def _channel_settings(chat_id: int) -> "tuple[dict, bool]":
    raw = await asyncio.to_thread(get_group_settings, chat_id)
    return channels.normalize(raw), channels.is_channel(raw)


# (edit, post, delete): what the bot may do with the channel's posts; all False when Telegram cannot say.
async def _bot_rights(bot, chat_id: int) -> "tuple[bool, bool, bool]":
    try:
        member = await bot.get_chat_member(chat_id, bot.id)
    except Exception:
        return False, False, False
    if member.status != "administrator":
        return False, False, False
    return (bool(getattr(member, "can_edit_messages", False)),
            bool(getattr(member, "can_post_messages", False)),
            bool(getattr(member, "can_delete_messages", False)))


async def _is_channel_admin(bot, chat_id: int, user_id: int) -> bool:
    try:
        member = await bot.get_chat_member(chat_id, user_id)
    except Exception:
        return False
    return member.status in ("administrator", "creator")


async def _channel_title(bot, chat_id: int) -> str:
    try:
        return (await bot.get_chat(chat_id)).title or str(chat_id)
    except Exception:
        return str(chat_id)


# (platform, link) for a post the bot may put media into.
def _link_post(post) -> "tuple[str, str] | None":
    if post is None or not post.text or getattr(post, "forward_origin", None) is not None:
        return None
    return platforms.detect_platform(post.text)


# Every update from a channel.
async def channel_router(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    post = update.channel_post
    try:
        detected = _link_post(post)
        if detected is not None:
            settings, stored = await _channel_settings(post.chat_id)
            if not stored:
                await asyncio.to_thread(set_group_settings, post.chat_id, settings)
            if settings["on"] and detected[0] in settings["platforms"]:
                context.application.create_task(
                    _counted_channel_job(_channel_job(context.bot, post, detected[0], detected[1], settings)),
                    update=update)
    except Exception as exc:
        error = exc

        async def report():
            raise error

        context.application.create_task(report(), update=update)
    raise ApplicationHandlerStop


# Channel posts and inline messages being fetched now.
_channel_jobs = 0


async def _counted_channel_job(job) -> None:
    global _channel_jobs
    _channel_jobs += 1
    try:
        await job
    finally:
        _channel_jobs -= 1


# One link post: what the link holds, within the free size, put into the post or posted anew (_put_into_channel).
async def _channel_job(bot, post, platform: str, url: str, settings: dict) -> None:
    if lifecycle.is_draining():
        return
    if platform not in ("reddit", "twitter"):
        url = _with_group_quality(url, settings["quality"])
    best = _split_best(url)[1]
    if best:
        settings = dict(settings, as_file=True)
    fetch_url, height, exact = _split_height(url)
    # Nobody is behind a post, so it is whoever added the bot whose donation counts (free_limits.py).
    limited = settings["added_by"] is not None and await _limited(settings["added_by"])
    paths: list = []
    async with _slots():
        if not _disk_room(video.MAX_DOWNLOAD_MB):
            logger.warning("A channel post was left as it is: the disk is short of space")
            return
        try:
            resolved = await resolvers.resolve(platform, fetch_url, height=height, exact=exact, best=best,
                                               **({"free": True} if limited else {}))
        except resolvers.NothingWorked as exc:
            logger.info("A channel post was left as it is: no route worked for %s (%s)", platform, exc.kind)
            if exc.kind not in ("missing", "too_big", "too_long"):
                note_job(False)
            return
        held = _hold_disk(video.MAX_DOWNLOAD_MB)
        try:
            items = list(resolved.items)
            for item in items:
                paths.append(await resolvers.download(item))
            _PLACE.set("channel")
            _note_fetched(None, _kb(paths))
            if len(paths) > 1:
                items, paths[:] = await asyncio.to_thread(_without_duplicates, items, list(paths))
            if limited and await _too_long_here(items, paths):
                logger.info("A channel post was left as it is: over the free length")
                return
            if await _put_into_channel(bot, post, list(zip(items, paths)), settings):
                note_job(True)
                note_stat("link_site", platform)
                note_stat("link_extra", "channel_post")
                _note_sent(None, "fetched", _kb(paths))
        except (net.TooLarge, net.FetchError) as exc:
            logger.info("A channel post was left as it is: %s", type(exc).__name__)
        except Exception:
            note_job(False)
            raise
        finally:
            resources.release_disk(held)
            _remove_files(paths)


async def _video_shape(path: str, probing) -> dict:
    if probing.exhausted:
        return {}
    shape = await video.probe(path, probing)
    if shape is None:
        return {}
    fields = {"width": shape.width, "height": shape.height}
    if shape.duration is not None:
        fields["duration"] = shape.duration
    return fields


# One file, as the post's new media or as a member of an album.
def _channel_media(item, handle, path: str, as_file: bool, caption=None, entities=None, shape=None, n: int = 0):
    if as_file:
        return InputMediaDocument(handle, caption=caption, caption_entities=entities,
                                  filename=merge.file_name(item.kind, path, n),
                                  disable_content_type_detection=True)
    if item.kind == "video":
        return InputMediaVideo(handle, filename=merge.file_name(item.kind, path, n), caption=caption,
                               caption_entities=entities, supports_streaming=True, **(shape or {}))
    return InputMediaPhoto(handle, caption=caption, caption_entities=entities)


# One file posted on its own (an album needs two or more), silently.
async def _post_one(bot, chat_id: int, item, handle, path: str, as_file: bool, caption, entities,
                    shape: dict) -> None:
    common = {"caption": caption, "caption_entities": entities, "disable_notification": True,
              "read_timeout": 120, "write_timeout": 120}
    if as_file:
        await bot.send_document(chat_id, handle, filename=merge.file_name(item.kind, path),
                                disable_content_type_detection=True, **common)
    elif item.kind == "video":
        await bot.send_video(chat_id, handle, filename=merge.file_name(item.kind, path), supports_streaming=True,
                             **shape, **common)
    else:
        await bot.send_photo(chat_id, handle, **common)


# What channels.plan says: the media edited into the post ("edit"), or posted anew, silently, under the post's text.
async def _put_into_channel(bot, post, items_with_paths, settings: dict) -> "str | None":
    credit = None
    if settings["credit"] and BOT_USERNAME:
        credit = i18n.t(settings["lang"], "download_credit_caption", username=BOT_USERNAME)
    caption = channels.caption_for(post.text, credit)
    # The post's own formatting and links stay.
    entities = list(post.entities or ())
    if caption != post.text:
        mention = "@" + BOT_USERNAME
        at = caption.rindex(mention)
        entities.append(MessageEntity(MessageEntity.MENTION, channels.utf16_length(caption[:at]),
                                      channels.utf16_length(mention)))
    can_edit, can_post, can_delete = await _bot_rights(bot, post.chat_id)
    choice = channels.plan(len(items_with_paths), caption, can_edit, can_post, can_delete,
                           settings["repost"])
    if choice is None:
        logger.info("A channel post was left as it is: %d file(s), a %d-character caption, rights "
                    "edit=%s post=%s delete=%s, repost %s", len(items_with_paths),
                    channels.utf16_length(caption), can_edit, can_post, can_delete,
                    "on" if settings["repost"] else "off")
        return None
    as_file, probing = settings["as_file"], video.ProbeRun()
    with contextlib.ExitStack() as files:
        # (item, path, open file, video shape, caption, entities): the caption on the first file only.
        parts = []
        for n, (item, path) in enumerate(items_with_paths):
            shape = await _video_shape(path, probing) if item.kind == "video" and not as_file else {}
            parts.append((item, path, files.enter_context(open(path, "rb")), shape,
                          caption if n == 0 else None, (entities or None) if n == 0 else None))
        if choice == "edit":
            item, path, handle, shape, text, marks = parts[0]
            await bot.edit_message_media(chat_id=post.chat_id, message_id=post.message_id,
                                         media=_channel_media(item, handle, path, as_file, text, marks, shape),
                                         read_timeout=120, write_timeout=120)
            return "edit"
        for start in range(0, len(parts), channels.ALBUM_MAX):
            chunk = parts[start:start + channels.ALBUM_MAX]
            if len(chunk) == 1:
                item, path, handle, shape, text, marks = chunk[0]
                await _post_one(bot, post.chat_id, item, handle, path, as_file, text, marks, shape)
            else:
                album = [_channel_media(item, handle, path, as_file, text, marks, shape, start + n)
                         for n, (item, path, handle, shape, text, marks) in enumerate(chunk, 1)]
                await bot.send_media_group(post.chat_id, album, disable_notification=True,
                                           read_timeout=120, write_timeout=120)
    await bot.delete_message(post.chat_id, post.message_id)
    return "repost"


def _channel_view(lang: str, chat_id: int, title: str, settings: dict,
                  rights: "tuple[bool, bool, bool]") -> "tuple[str, InlineKeyboardMarkup]":
    def button(label: str, action: str, value: str = "") -> InlineKeyboardButton:
        return InlineKeyboardButton(label, callback_data=channels.data(chat_id, action, value))

    names = {"instagram": "Instagram", "tiktok": "TikTok", "twitter": "X", "pinterest": "Pinterest",
             "reddit": "Reddit", platforms.UNADVERTISED: i18n.t(lang, "group_other_videos")}
    rows = [[button(i18n.t(lang, "group_on" if settings["on"] else "group_paused"), "on")]]
    sites = [button(("✅ " if site in settings["platforms"] else "▫️ ") + names[site], "p", site)
             for site in channels.PLATFORMS]
    rows += [sites[i:i + 2] for i in range(0, len(sites), 2)]
    rows.append([button(("• " if settings["quality"] == video.BEST else "")
                        + i18n.t(lang, "group_quality_best_available"), "q", video.BEST)])
    rows.append([button(("• " if settings["quality"] == q else "")
                        + (i18n.t(lang, "group_quality_best") if q == 0 else f"{q}p"), "q", str(q))
                 for q in channels.QUALITIES if q != video.BEST])
    rows.append([button(i18n.t(lang, "group_as_file" if settings["as_file"] else "group_as_video"), "as_file")])
    rows.append([button(i18n.t(lang, "group_credit_on" if settings["credit"] else "group_credit_off"), "credit")])
    rows.append([button(i18n.t(lang, "channel_repost_on" if settings["repost"] else "channel_repost_off"),
                        "repost")])
    text = i18n.t(lang, "channel_settings_text", title=title, free=video.MAX_DOWNLOAD_MB,
                  height=free_limits.HEIGHT, minutes=free_limits.MINUTES)
    missing = channels.missing_rights(*rights, settings["repost"])
    if missing:
        text += "\n\n" + i18n.t(lang, "channel_needs_rights",
                                  rights=", ".join(i18n.t(lang, CHANNEL_RIGHT_TEXTS[m]) for m in missing))
    return text, InlineKeyboardMarkup(rows)


async def _channel_screen(bot, lang: str, chat_id: int, settings: dict,
                          title: "str | None" = None) -> "tuple[str, InlineKeyboardMarkup]":
    title = title or await _channel_title(bot, chat_id)
    return _channel_view(lang, chat_id, title, settings, await _bot_rights(bot, chat_id))


# Added to a channel (a bot can only be added to one as an admin), its rights there changed, or removed.
async def _channel_membership_changed(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    change = update.my_chat_member
    chat_id, now = change.chat.id, change.new_chat_member.status
    if now in ("left", "kicked"):
        await asyncio.to_thread(forget_group, chat_id)
        return
    if now != "administrator":
        return
    who = change.from_user
    lang = await i18n.get_lang(who.id, context) if who is not None else "en"
    settings, stored = await _channel_settings(chat_id)
    if not stored:
        settings["lang"] = lang if lang in channels.LANGS else "en"
        if who is not None and not who.is_bot and change.old_chat_member.status in ("left", "kicked"):
            settings["added_by"] = who.id
        await asyncio.to_thread(set_group_settings, chat_id, settings)
    if who is None or who.is_bot:
        return
    text, markup = await _channel_screen(context.bot, lang, chat_id, settings, change.chat.title)
    if change.old_chat_member.status in ("left", "kicked"):
        text = i18n.t(lang, "channel_hello", title=change.chat.title or chat_id) + "\n\n" + text
    try:
        await context.bot.send_message(who.id, text, reply_markup=markup)
    except Forbidden:
        logger.info("Added to a channel by somebody who never started the bot: /channels is there for them")


# /channels in a private chat: the settings of the channels the bot is in that this person runs.
async def channels_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat, user = update.effective_chat, update.effective_user
    if chat is None or chat.type != "private" or user is None:
        return
    lang = await i18n.get_lang(user.id, context)
    ids = (await asyncio.to_thread(channel_ids))[:CHANNELS_LISTED]
    runs = await asyncio.gather(*(_is_channel_admin(context.bot, cid, user.id) for cid in ids))
    theirs = [cid for cid, yes in zip(ids, runs) if yes]
    if not theirs:
        await update.effective_message.reply_text(i18n.t(lang, "channels_none"))
        return
    if len(theirs) == 1:
        settings, _ = await _channel_settings(theirs[0])
        text, markup = await _channel_screen(context.bot, lang, theirs[0], settings)
        await update.effective_message.reply_text(text, reply_markup=markup)
        return
    titles = await asyncio.gather(*(_channel_title(context.bot, cid) for cid in theirs))
    rows = [[InlineKeyboardButton(title, callback_data=channels.data(cid, "open"))]
            for cid, title in zip(theirs, titles)]
    await update.effective_message.reply_text(i18n.t(lang, "channels_pick"),
                                              reply_markup=InlineKeyboardMarkup(rows))


# A tap on a channel's settings, in a private chat.
async def channel_settings_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query, user, chat = update.callback_query, update.effective_user, update.effective_chat
    parsed = channels.parse(query.data or "")
    if parsed is None or user is None or chat is None or chat.type != "private":
        await query.answer()
        return
    lang = await i18n.get_lang(user.id, context)
    chat_id, action, value = parsed
    settings, stored = await _channel_settings(chat_id)
    if not stored:
        await query.answer(i18n.t(lang, "channel_gone"), show_alert=True)
        return
    if not await _is_channel_admin(context.bot, chat_id, user.id):
        await query.answer(i18n.t(lang, "channel_admins_alert"), show_alert=True)
        return
    if action == "open":
        await query.answer()
    else:
        changed = channels.apply(settings, action, value)
        if changed is None:
            await query.answer()
            return
        note_active(context, user)
        await asyncio.to_thread(set_group_settings, chat_id, changed)
        settings = changed
        await query.answer(i18n.t(lang, "group_saved"))
    text, markup = await _channel_screen(context.bot, lang, chat_id, settings)
    try:
        await query.edit_message_text(text, reply_markup=markup)
    except BadRequest as exc:
        if "not modified" not in str(exc).lower():
            raise


# Catches anything that isn't a recognized link and isn't a known command.
async def unrecognized_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    lang = await i18n.get_lang(update.effective_user.id, context)
    await update.message.reply_text(i18n.t(lang, "unrecognized_message"))


async def unknown_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    lang = await i18n.get_lang(update.effective_user.id, context)
    await update.message.reply_text(i18n.t(lang, "unknown_command"))


async def _delete_my_data_chosen(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if query is not None and query.data == ERASE_PREFIX + "yes":
        delivery_cache.forget_user(update.effective_user.id)
        context.user_data.pop("redeliver", None)
        context.user_data.pop("picks", None)
        context.user_data.pop("again", None)
    return await delete_my_data_chosen(update, context)


async def _post_init(application):
    await tune_runtime(application)
    # Which download routes were working when this container's predecessor stopped.
    try:
        resolvers.load(await asyncio.to_thread(load_provider_health))
    except Exception:
        logger.warning("couldn't load provider health -- starting from scratch",
                       exc_info=True)
    if application.job_queue is not None:
        application.job_queue.run_repeating(
            _flush_provider_health,
            interval=PROVIDER_HEALTH_FLUSH_SECONDS,
            first=PROVIDER_HEALTH_FLUSH_SECONDS,
        )
    lifecycle.optional_now("daily route check", routewatch.schedule, application)
    await lifecycle.on_start(BOT.bus_id)
    lifecycle.optional_now("clearing the delivery cache", delivery_cache.wipe)
    if application.job_queue is not None:
        application.job_queue.run_repeating(
            _sweep_delivery_cache, interval=DELIVERY_CACHE_SWEEP_SECONDS,
            first=DELIVERY_CACHE_SWEEP_SECONDS)
    await lifecycle.optional("command menu", publish_commands(application, BOT_COMMANDS, ADMIN_COMMANDS, ADMIN_IDS,
                                                               group=GROUP_COMMANDS))
    await lifecycle.optional("profile text", publish_profile(application))
    if big_files.CONFIGURED:
        task = asyncio.get_running_loop().create_task(_check_big_files())
        _background.add(task)
        task.add_done_callback(_background.discard)


# How often a kept delivery that has run out of time is found and deleted.
DELIVERY_CACHE_SWEEP_SECONDS = 15


async def _sweep_delivery_cache(_context=None) -> None:
    try:
        delivery_cache.sweep()
    except Exception as exc:
        logger.warning("The delivery cache sweep failed (%s)", type(exc).__name__)


async def _check_big_files() -> None:
    if await big_files.verify() or big_files.VERIFIED is not False:
        return
    logger.warning("Large files are off: %s.", big_files.describe())
    family_link.report_event_soon("warning", "big_files", f"DownloaderBot: {big_files.describe()}.")


_background: set = set()


async def _post_stop(application):
    # Before the pool closes: this is the one write that would otherwise lose a whole flush interval of "this route just
    # started failing".
    await _flush_provider_health()
    await net.close_client()
    await big_files.close()
    # Before flush_on_shutdown, which closes the pool lifecycle writes through.
    await lifecycle.on_stop(application)
    await flush_on_shutdown(application)


def main():
    if not BOT_TOKEN or not BOT_USERNAME:
        raise SystemExit("Set DBOT_TOKEN and DBOT_USERNAME environment variables first.")

    init_db()
    family_link.init_family_schema()
    log_capacity()
    builder = (
        ApplicationBuilder().token(BOT_TOKEN)
        .post_init(_post_init).post_stop(_post_stop)
    )
    builder = shared_features.per_user_updates(builder, "DBOT")
    state = lifecycle.persistence()
    if state is not None:
        builder = builder.persistence(state)
    app = builder.build()
    lifecycle.install(app, BOT.bus_id, ADMIN_IDS)
    lifecycle.add_work_source("channel post(s) or inline message(s)", lambda: _channel_jobs)
    app.add_error_handler(error_handler)
    attach_problem_reports(app)
    # ---- the handlers that run before everything else ----
    # One group each: python-telegram-bot runs one handler per group.
    app.add_handler(MessageHandler(filters.ViaBot(username=BOT_USERNAME), own_inline_message), group=-5)
    app.add_handler(TypeHandler(Update, track_activity), group=-4)
    # Counted first, then throttled: somebody who floods is still somebody who was here, and /status is supposed to say
    # so.
    attach_flood_gate(app, ADMIN_IDS, exempt=lambda update: update.inline_query is not None)
    app.add_handler(MessageHandler(filters.ChatType.CHANNEL, channel_router), group=-1)
    app.add_handler(MessageHandler(filters.ChatType.GROUPS, group_router), group=-1)
    app.add_handler(MessageHandler((filters.TEXT | filters.REPLY) & ~filters.COMMAND,
                                   awaited_text_received), group=-1)
    app.add_handler(ChatMemberHandler(bot_membership_changed, ChatMemberHandler.MY_CHAT_MEMBER))
    app.add_handler(CallbackQueryHandler(group_settings_callback, pattern="^" + groups.PREFIX))
    app.add_handler(CallbackQueryHandler(channel_settings_callback, pattern="^" + channels.PREFIX))
    app.add_handler(CallbackQueryHandler(pick_callback, pattern="^" + PICK_PREFIX))
    app.add_handler(CallbackQueryHandler(again_callback, pattern="^" + AGAIN_PREFIX))
    if inline.ENABLED:
        app.add_handler(InlineQueryHandler(inline_query))
        app.add_handler(ChosenInlineResultHandler(inline_chosen))

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("help", help_command))
    app.add_handler(CommandHandler("fullhelp", full_help_command(build_help_text, None, HELP_PAGES, HELP_LABELS)))
    app.add_handler(CallbackQueryHandler(help_toggle(build_help_text, None, HELP_PAGES, HELP_LABELS),
                                         pattern=HELP_TOGGLE_PATTERN))
    app.add_handler(CallbackQueryHandler(help_page_button(HELP_PAGES), pattern=HELP_PAGE_PATTERN))
    app.add_handler(CommandHandler("feedback", feedback_command))
    app.add_handler(CommandHandler("cancel", cancel_command))
    app.add_handler(CommandHandler("refresh", refresh_command))
    app.add_handler(CommandHandler("settings", settings_command))
    app.add_handler(CommandHandler("channels", channels_command))
    app.add_handler(CommandHandler("caption", caption_toggle))
    app.add_handler(CommandHandler("disclaimer", disclaimer_command))
    app.add_handler(CallbackQueryHandler(note_callback, pattern="^" + NOTE_PREFIX))
    app.add_handler(CommandHandler("lossless", lossless_toggle))
    app.add_handler(CommandHandler("dbdump", dbdump_command))
    app.add_handler(CommandHandler("messageas", messageas_command))
    app.add_handler(CommandHandler("status", status_command))
    app.add_handler(CommandHandler("providers", providers_command))
    app.add_handler(CallbackQueryHandler(caption_toggle_callback, pattern="^caption:"))
    app.add_handler(CallbackQueryHandler(lossless_toggle_callback, pattern="^lossless:"))
    app.add_handler(CallbackQueryHandler(large_toggle_callback, pattern="^large:"))
    app.add_handler(CallbackQueryHandler(redeliver_callback, pattern="^redo:"))
    app.add_handler(CallbackQueryHandler(details_callback, pattern=r"^dt:"))
    app.add_handler(CallbackQueryHandler(merge_callback, pattern="^merge:"))
    app.add_handler(CallbackQueryHandler(cancel_choice_callback, pattern="^cancelpick:"))
    app.add_handler(CallbackQueryHandler(language_chosen, pattern="^setlang:"))
    app.add_handler(CommandHandler("language", language_command))

    # ---- language: /en, /uz, /rus -- pick at first /start, change anytime ----
    app.add_handler(CommandHandler("en", set_language_en))
    app.add_handler(CommandHandler("uz", set_language_uz))
    app.add_handler(CommandHandler("rus", set_language_rus))
    # ---- what the bot keeps, what it may be used for, and the erase button ----
    app.add_handler(CommandHandler("privacy", privacy_command))
    app.add_handler(CommandHandler("terms", terms_command))
    app.add_handler(CommandHandler("paysupport", paysupport_command))
    app.add_handler(CallbackQueryHandler(problem_report_callback, pattern=r"^rpt"))
    app.add_handler(CommandHandler("deletemydata", delete_my_data_command))
    app.add_handler(CallbackQueryHandler(_delete_my_data_chosen, pattern="^" + ERASE_PREFIX))
    app.add_handler(MessageHandler(filters.TEXT & filters.Regex(platforms.ANY_LINK_RE), handle_link))

    # ---- donations (Telegram Stars) -- this bot's only Stars usage ----
    app.add_handler(CommandHandler("balance", balance_command))
    app.add_handler(CommandHandler("donate", donate_command))
    app.add_handler(CallbackQueryHandler(donate_amount_chosen, pattern="^donate:"))
    app.add_handler(CallbackQueryHandler(donate_fiat_amount_chosen, pattern="^donatefiat:"))
    app.add_handler(CallbackQueryHandler(donate_custom_button_chosen, pattern="^donatecustom:"))
    app.add_handler(PreCheckoutQueryHandler(donation_precheckout_callback))
    app.add_handler(MessageHandler(filters.SUCCESSFUL_PAYMENT, donation_payment_callback))

    app.add_handler(MessageHandler(filters.COMMAND, unknown_command))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, unrecognized_message))

    family_link.attach(app, BOT.bus_id, BOT.title, START_TIME)
    family_link.COMMANDS["probe"] = _bus_probe
    family_link.COMMAND_HELP["probe"] = (
        "probe [platform|url ...] -- try every download route from in here")
    family_link.COMMANDS["routewatch"] = _bus_routewatch
    family_link.COMMAND_HELP["routewatch"] = (
        "the daily route check, now: which platforms have a way in, and is yt-dlp current")
    family_link.COMMANDS["providers"] = _bus_providers
    family_link.COMMAND_HELP["providers"] = (
        "which download route is working and which is resting")
    attach_maintenance(app)

    logger.info("Bot starting (polling)...")
    # A 30 s long poll costs a third of the requests of the default 10 s.
    app.run_polling(**lifecycle.polling_kwargs(
        timeout=POLL_TIMEOUT,
        allowed_updates=[Update.MESSAGE, Update.CALLBACK_QUERY, Update.PRE_CHECKOUT_QUERY,
                         Update.MY_CHAT_MEMBER, Update.INLINE_QUERY, Update.CHOSEN_INLINE_RESULT],
    ))


if __name__ == "__main__":
    main()
