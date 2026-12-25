# Small self-contained features used by this bot -- kept in one file for
# convenience. It is copied byte-identically into every bot rather than
# imported across folders, because each bot is its own repo and its own
# deployment -- the same arrangement family_link.py uses. Nothing here
# touches another bot's data: the cross-bot machinery all lives in
# family_link.py. Things that live here:
#   1. Sibling-bot cross-promotion text/buttons, for /start and /help --
#      purely cosmetic (one env var), no database involved. Plus the one-tap
#      language picker /start shows, which every bot renders the same way.
#   2. A throttled, non-annoying donation reminder + a self-serve /donate
#      command paid in Telegram Stars (no external payment processor needed).
#   3. /privacy, /terms and /deletemydata: what this bot keeps on somebody,
#      who else gets to see it, and the command that erases it again.
#   4. The shared half of /cancel: the states this file can leave a user
#      waiting in, the release of Telegram's client-side reply lock, and the
#      one report format every bot's /cancel answers in.
#   5. Logging setup, unhandled-exception tracking, active-user tracking, and
#      hosting-environment detection, all in support of each bot's operator-only
#      /status command.
#   6. attach_maintenance()/flush_on_shutdown(): the jobs that keep a
#      long-running process cheap -- writing buffered activity counts out in
#      batches instead of a row per update, and dropping the cached per-user
#      state of people who stopped using the bot months ago.
#   7. attach_flood_gate(): a ceiling on what one person can make the bot do
#      per minute, applied before any handler runs.
#   8. /feedback: a suggestion or a report about anything, for whoever runs
#      the bots -- the words and nothing about who wrote them.
import asyncio
import contextlib
import contextvars
import gc
import logging
import os
import re
import socket
import sys
import threading
import time
import traceback
import uuid
import zlib
from collections import Counter, OrderedDict, deque, namedtuple
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from logging.handlers import RotatingFileHandler
from types import SimpleNamespace

from telegram import (
    BotCommand, BotCommandScopeAllChatAdministrators, BotCommandScopeAllGroupChats,
    BotCommandScopeAllPrivateChats, BotCommandScopeChat, ForceReply, InlineKeyboardButton,
    InlineKeyboardMarkup, LabeledPrice, LinkPreviewOptions, ReplyKeyboardRemove,
    Update,
)
from telegram.constants import ParseMode
from telegram.error import BadRequest, Conflict, Forbidden, NetworkError, RetryAfter
from telegram.ext import (
    ApplicationHandlerStop, BaseUpdateProcessor, CallbackQueryHandler, CommandHandler, ConversationHandler,
    TypeHandler, filters,
)

import psycopg

import db
import family_link
import i18n
import lifecycle
import live_message
import problems
import redact
import reserve
import resources


def _parse_sibling_bots() -> list[dict]:
    raw = os.environ.get("SIBLING_BOTS", "")
    bots = []
    for entry in raw.split(","):
        entry = entry.strip()
        if not entry:
            continue
        parts = entry.split(":")
        if len(parts) != 3:
            continue
        bot_id, name, username = parts
        bots.append({"id": bot_id, "name": name, "username": username.strip().lstrip("@")})
    return bots


# ---- Sibling-bot cross-promotion ----
# SIBLING_BOTS format (one env var, same value given to every bot in the
# family): "id:Display Name:username,id:Display Name:username"
#   e.g. "stickerbot:StickerBot:MyStickerBot,convertbot:ConvertBot:MyConvertBot"
# Each bot filters *itself* out of the list using its own BOT_NAME constant.
# This is cosmetic only -- purely a shared env var, not a shared database.
#
# ConvertBot as somebody can tap it -- its @username from SIBLING_BOTS --
# or just its name when this deployment does not list it.
def _convert_bot_name() -> str:
    return _bot_name("convertbot", "ConvertBot")


def _bot_name(bot_id: str, name: str) -> str:
    return next(("@" + bot["username"] for bot in _parse_sibling_bots() if bot["id"] == bot_id), name)


# Where a donation opens something: anybody who has ever donated, any amount, is a premium user (the
# operator's word, 2026-12-25), with DownloaderBot's free limits lifted for good (free_limits.py there).
def _download_bot_name() -> str:
    return _bot_name("downloaderbot", "DownloaderBot")


# One short pointer line, not a repeat of the sibling list itself --
# sibling_bots_keyboard_row() below already renders that list as buttons,
# so spelling it out again in text too was just duplicate noise.
def sibling_bots_blurb(this_bot_name: str, lang: str) -> str:
    others = [b for b in _parse_sibling_bots() if b["id"] != this_bot_name]
    if not others:
        return ""
    return i18n.t(lang, "sibling_blurb")


def sibling_bots_keyboard_row(this_bot_name: str, only: str | None = None) -> list[InlineKeyboardButton]:
    others = [b for b in _parse_sibling_bots() if b["id"] != this_bot_name]
    if only:
        others = [b for b in others if b["id"] == only]
    return [InlineKeyboardButton(f"↗️ {b['name']}", url=f"https://t.me/{b['username']}") for b in others]


def language_keyboard(current: str | None = None) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[
        InlineKeyboardButton(("✅ " if code == current else "") + label,
                             callback_data=f"setlang:{code}")
        for code, label in i18n.LANGUAGE_LABELS.items()
    ]])


HELP_TOGGLE_PATTERN = r"^help:(full|brief)$"


# ---- The language picker ----
# The trilingual greeting used to end with "/en — English, /uz — O'zbekcha,
# /rus — Русский" and wait for the user to type one. Asking someone to type a
# command before they have been told what the bot does is the worst possible
# first impression, and on a phone it is three taps and a keyboard. One row of
# buttons is one tap, and the /en /uz /rus commands still work for anyone who
# has learned them.
#
# This is what a brand-new user's first /start shows, and what /language
# shows on demand at any point after that -- see start() and
# language_command() in each bot. Passing `current` ticks the language
# already in force, so a returning user can see at a glance which one they
# are on before deciding to change it.
#
# ---- /help in two lengths, the same in every public bot ----
# 2026-10-03, of AnonBot's: the help message was already too long, so there is a brief
# one and another with the full information. And of the other three, the same day: all
# bots are alike, or share one template.
#
# So /help and /start show each bot's "help_brief" -- what it does in a few
# bullets, then the same bullet about /feedback in every bot, its main
# commands, and where the rest is -- with one button to the full guide,
# "help_text", which tests/test_menu.py holds to naming every command a user
# can send. The button turns the message into the other version in place
# (while it is still the last thing in the chat; see live_message.py), and
# /help full goes straight to the long one. A bot keeps its own rows of
# buttons under either version.
#
# /help full -- or all, or more.
def wants_full_help(context) -> bool:
    args = getattr(context, "args", None) or []
    return bool(args) and str(args[0]).lower() in ("full", "all", "more")


# The bot's page buttons (when it has pages), then the button to the other
# version, then the bot's own rows -- the items first and "everything" last,
# as under /ping.
def help_keyboard(lang: str, full: bool, rows=(), pages=None, labels=None) -> InlineKeyboardMarkup:
    toggle = (InlineKeyboardButton(i18n.t(lang, "help_brief_button"), callback_data="help:brief")
              if full else
              InlineKeyboardButton(i18n.t(lang, "help_full_button"), callback_data="help:full"))
    page_rows = help_page_buttons(lang, pages, labels) if pages else []
    return InlineKeyboardMarkup(page_rows + [[toggle]] + [list(row) for row in rows if row])


# The toggle's handler, for one bot: `build_text(lang, full=...)` is the
# bot's own build_help_text, and `rows(lang)` the button rows it keeps
# under its help, if any. `pages` and `labels` are the page buttons (see
# help_page_buttons); they are rebuilt in both directions, so the buttons
# survive the toggle. Register it with pattern=HELP_TOGGLE_PATTERN.
def help_toggle(build_text, rows=None, pages=None, labels=None):
    async def toggle(update, context) -> None:
        query = update.callback_query
        await query.answer()
        lang = await i18n.get_lang(update.effective_user.id, context)
        full = query.data == "help:full"
        await live_message.edit_in_place(
            query.message, context.bot, build_text(lang, full=full),
            reply_markup=help_keyboard(lang, full, rows(lang) if rows else (), pages, labels))
    return toggle


HELP_PAGE_PREFIX = "helpdet:"
HELP_PAGE_PATTERN = r"^helpdet:[a-z]{1,20}$"


# ---- A page for each command ----
# 2026-10-17: each command that is complex or has options gets a
# page of its own, "a detailed explanation and one simple example", and every
# price and limit on it is worked out from the code that charges or limits,
# never typed in.
#
# The help message carries one button per page, two to a row, above the
# "Full guide" button -- the items first and "everything" last, as under
# ManagerBot's /ping. A tap sends the page as a new message (the help message
# stays as it is), /help <name> shows the same page, and /fullhelp is the full
# guide in one tap -- /help full stays. A bot's pages are HELP_PAGES in its
# bot.py: name -> function(lang) -> text, with every number looked up when the
# page is shown (by attribute, on the module that owns it, so a value that
# changes at runtime is read as it is now). A page is plain text, because its
# examples hold links and angle brackets, and it carries no keyboard: it ends
# by pointing at /fullhelp.
#
# The page that `/help <word>` asks for, or None. Reads the first word
# only, and forgives how it was typed: any case, a leading slash, the
# "@botname" Telegram adds, a "help_" in front.
def help_page_name(context, pages, aliases=None) -> str | None:
    args = getattr(context, "args", None) or []
    if not args:
        return None
    word = str(args[0]).lower().lstrip("/").split("@", 1)[0]
    if word.startswith("help_"):
        word = word[len("help_"):]
    word = (aliases or {}).get(word, word)
    return word if word in pages else None


# One page, then where the full guide is.
def help_page_text(lang: str, pages, name: str) -> str:
    return pages[name](lang).rstrip() + "\n\n" + i18n.t(lang, "help_page_everything")


# One button per page, in the order of `pages` (an alias never gets one),
# two to a row. The label is `labels[name]` translated when the bot gives
# one, else the command's name with a slash.
def help_page_buttons(lang: str, pages, labels=None) -> list[list[InlineKeyboardButton]]:
    labels = labels or {}
    buttons = [
        InlineKeyboardButton(i18n.t(lang, labels[name]) if name in labels else "/" + name,
                             callback_data=HELP_PAGE_PREFIX + name)
        for name in pages
    ]
    return [buttons[i:i + 2] for i in range(0, len(buttons), 2)]


# The handler of a tap on a page button, for one bot: the page arrives as
# a new message, so the help message above it is never edited and stays to
# be tapped again. A name that is not a page (a button from before a
# redeploy, or a forged one) is told so and nothing is sent. Register it
# with pattern=HELP_PAGE_PATTERN.
def help_page_button(pages):
    async def page(update, context) -> None:
        query = update.callback_query
        user = update.effective_user
        lang = await i18n.get_lang(user.id, context)
        name = query.data[len(HELP_PAGE_PREFIX):]
        if name not in pages:
            await query.answer(i18n.t(lang, "help_page_gone"), show_alert=True)
            return
        await query.answer()
        chat_id = query.message.chat_id if query.message is not None else user.id
        await context.bot.send_message(chat_id=chat_id, text=help_page_text(lang, pages, name),
                                       link_preview_options=NO_PREVIEW)
    return page


# The handler of /fullhelp: what /help full gives, for one bot --
# `build_text(lang, full=...)` is its build_help_text, `rows(lang)` the
# button rows it keeps under its help, if any, and `pages`/`labels` its page
# buttons (see help_page_buttons).
def full_help_command(build_text, rows=None, pages=None, labels=None):
    async def fullhelp(update, context) -> None:
        lang = await i18n.get_lang(update.effective_user.id, context)
        await update.message.reply_text(build_text(lang, full=True),
                                        reply_markup=help_keyboard(lang, True, rows(lang) if rows else (), pages, labels))
    return fullhelp


WORKER_THREADS = int(os.environ.get("WORKER_THREADS", "4"))

# ---- Runtime tuning ----
#
# The garbage collector's generation-0 threshold. The default of 700 means a
# full young-generation sweep every 700 net allocations, which on a bot
# handling one message a minute is a sweep every few seconds, forever, over a
# heap that is almost entirely long-lived. Raising it trades a little peak
# memory for a lot of pointless scanning.
GC_THRESHOLD = int(os.environ.get("GC_GEN0_THRESHOLD", "5000"))


# Call from each bot's post_init. Three settings, all of them about what
# an idle-most-of-the-day process costs to keep running.
#
# 1. asyncio's default executor sizes itself to min(32, cpu_count + 4), and
#    on a shared cloud host cpu_count is the *machine's* core count rather
#    than this container's slice of it. That is up to 32 threads, each with
#    its own stack, standing by for a workload whose peak is a couple of
#    concurrent database calls and one ffmpeg. Four is plenty, and the
#    difference is real resident memory on the smallest plan that fits.
#
# 2. Everything imported at startup -- python-telegram-bot, psycopg, this
#    bot's own modules -- is permanent by definition, and the garbage
#    collector walks all of it on every full collection for the rest of the
#    process's life. gc.freeze() moves it out of the collector's reach
#    entirely. Called here, at the end of startup, because that is the last
#    moment at which "allocated so far" and "will never be freed" mean the
#    same thing.
#
# 3. The collection threshold above.
#
# (The fourth knob is not settable from inside Python: glibc gives a
# threaded process up to 8 x cpu_count malloc arenas, each of which can
# hold on to tens of megabytes it will never hand back. MALLOC_ARENA_MAX
# caps that, and is set in nixpacks.toml where the runtime environment is.)
async def tune_runtime(application) -> None:
    asyncio.get_running_loop().set_default_executor(
        ThreadPoolExecutor(max_workers=WORKER_THREADS, thread_name_prefix="worker")
    )
    gc.collect()
    gc.freeze()
    gc.set_threshold(GC_THRESHOLD, 20, 20)


FLOOD_UPDATES_PER_MINUTE = int(os.environ.get("FLOOD_UPDATES_PER_MINUTE", "40"))
FLOOD_REMIND_SECONDS = int(os.environ.get("FLOOD_REMIND_SECONDS", "60"))
_FLOOD_MAX_TRACKED = 4096

_flood_window: "OrderedDict[int, deque]" = OrderedDict()
_flood_told: "OrderedDict[int, float]" = OrderedDict()


def _flood_trim(store) -> None:
    while len(store) > _FLOOD_MAX_TRACKED:
        store.popitem(last=False)


# ---- What one person is allowed to cost ----
# Telegram rate-limits what a bot SENDS and nothing at all about what it
# receives, so until now one script could hold a container and a shared
# database busy for as long as it liked: /stats in a loop is a query each, a
# link pasted into DownloaderBot is a fetch and an encode, and an inbox link
# is meant to be posted somewhere public, which is where the traffic that
# does this comes from.
#
# The ceiling is per user and deliberately high -- a fast typist, an album,
# and a run of button taps all have to pass -- because what it is defending
# against is a loop, not a hurry.
#
# Two properties matter as much as the number:
#
# It runs BEFORE any handler, so a refused update costs one dictionary
# lookup rather than a database round trip. A limit checked inside the
# handler has already paid for the thing it was meant to prevent.
#
# It answers once and then goes quiet. A gate that replies to every
# refused message turns an incoming flood into an outgoing one, which is
# worse: the sender pays nothing and the bot pays Telegram's send budget
# for every other user in the queue.
#
# In memory rather than in the database on purpose, for the same reason
# AnonBot's own limiter is: one container polls for the bot, so there
# is exactly one counter, and paying a round trip to enforce a per-minute
# limit would cost more than the limit saves. A redeploy forgets it, and the
# worst that costs is one burst getting through after a restart.
#
# 0 if this person may be served now, otherwise the whole seconds until
# their oldest counted update falls out of the window.
def flood_wait_seconds(user_id: int) -> int:
    if FLOOD_UPDATES_PER_MINUTE <= 0:
        return 0
    now = time.monotonic()
    window = _flood_window.setdefault(user_id, deque())
    _flood_window.move_to_end(user_id)
    _flood_trim(_flood_window)
    while window and now - window[0] > 60:
        window.popleft()
    if len(window) >= FLOOD_UPDATES_PER_MINUTE:
        return max(1, int(60 - (now - window[0])) + 1)
    window.append(now)
    return 0


def _flood_should_tell(user_id: int) -> bool:
    now = time.monotonic()
    last = _flood_told.get(user_id)
    if last is not None and now - last < FLOOD_REMIND_SECONDS:
        return False
    _flood_told[user_id] = now
    _flood_told.move_to_end(user_id)
    _flood_trim(_flood_told)
    return True


# Register in a group of its OWN, above every other group.
#
# Its own group because python-telegram-bot runs one handler per group and
# this one matches every update; above the others because a limit that
# runs after the work has not limited anything. The operator is exempt --
# /messageas and a sweep through /status are the bot's own operator using
# it, and being throttled out of one's own bot during an incident is the
# wrong failure.
#
# `exempt`, if given, is asked about each update first, and True lets it
# through uncounted: for updates a bot asked for itself, such as forwards
# that arrive a hundred at a time.
def attach_flood_gate(app, admin_ids=(), group: int = -3, exempt=None) -> None:
    admins = set(admin_ids)

    async def _gate(update, context) -> None:
        user = update.effective_user
        if user is None or (user.id in admins and not in_user_view(user.id)):
            return
        if in_group_chat(update):
            # Not counted in a group chat: most of what a person says there is
            # not meant for the bot (DownloaderBot reads a whole group for its
            # links), and a "please wait" about somebody's chatting would go to
            # everybody in it. Their updates there still run one at a time,
            # with at most PER_USER_WAITING_MAX waiting (PerUserUpdateProcessor),
            # and a download still has its own limits.
            return
        if exempt is not None:
            try:
                if exempt(update):
                    return
            except Exception:
                logging.getLogger(__name__).debug("Flood exemption check failed", exc_info=True)
        wait = flood_wait_seconds(user.id)
        if not wait:
            return
        if _flood_should_tell(user.id):
            try:
                lang = await i18n.get_lang(user.id, context)
                if update.callback_query is not None:
                    await update.callback_query.answer(
                        i18n.t(lang, "flood_wait", seconds=wait), show_alert=True)
                elif update.effective_message is not None:
                    await update.effective_message.reply_text(
                        i18n.t(lang, "flood_wait", seconds=wait))
            except Exception:
                logging.getLogger(__name__).debug(
                    "Could not tell a flooding user to wait", exc_info=True)
        raise ApplicationHandlerStop

    app.add_handler(TypeHandler(Update, _gate), group=group)


PROMO_DONE_KEY = "_promo_done"
# ---- The 220 ⚡ gift, claimed with a button or /gift (ConvertBot and DownloaderBot, 2.2.0) ----
# While the gift is open (family_link, "The 220 ⚡ gift"), the first message
# somebody sends one of these two bots gets the offer, with its dates and a
# button; the button or /gift gives it to them -- once across the family --
# and tells them until when it can be spent. The bot's own answer is never
# held up by the offer: the handler only decides whether to look, and the
# reading and the offer run as a task of their own.
#
# Whose claim is running now, so two messages at once claim once.
_promo_claiming: set = set()
# Set once the gift is over: from then on a message costs nothing at all.
_promo_state = {"over": False}


# The language for the gift's notice. Blocking. The ad sends people to a
# bot they have never used, so most claimants have chosen no language here
# yet, and their first /start is showing the picker: the one they chose in
# this bot if any, else the one their Telegram app is set to, else English.
# Never i18n.get_lang, which would cache "en" for them as if they had chosen
# it -- and never written back, so the picker still decides.
def _notice_language(user_id: int, telegram_code: "str | None") -> str:
    chosen = family_link._language_of(user_id)
    if chosen in i18n.SUPPORTED_LANGUAGES:
        return chosen
    code = (telegram_code or "").split("-")[0].lower()
    return code if code in i18n.SUPPORTED_LANGUAGES else "en"


# The offer's button. Since 2026-11-18 (first in MumuCombined 2.2.0) the gift is claimed on purpose
# -- the button or /gift -- rather than by any first message: the operator asked for it, and the offer
# can then say the dates before anything is given.
PROMO_CALLBACK = "promogift"


# The first private message while the gift is open, from somebody who has not had it, gets the
# offer: the amount, the last day to claim it (UTC), the day it stops being spendable, and the
# button. Once per person per process (PROMO_DONE_KEY): a restart may offer it once more, which is
# cheaper than a table for it.
async def _offer_gift(context, user_id: int, chat_id: int, telegram_code: "str | None" = None) -> None:
    log = logging.getLogger(__name__)
    try:
        window = await asyncio.to_thread(family_link.promo_window)
        now = datetime.now(timezone.utc)
        if window is None or not window[0] <= now < window[1]:
            # Not started yet (nothing remembered: it may start later), or over.
            if window is not None and now >= window[1]:
                _promo_state["over"] = True
            return
        if await asyncio.to_thread(family_link.promo_given_to, user_id):
            context.user_data[PROMO_DONE_KEY] = family_link.PROMO_KEY
            return
        lang = await asyncio.to_thread(_notice_language, user_id, telegram_code)
        context.user_data[PROMO_DONE_KEY] = family_link.PROMO_KEY
        button = InlineKeyboardButton(family_link.phrase("gift_claim_button", lang, amount=family_link.PROMO_CREDITS),
                                      callback_data=PROMO_CALLBACK)
        await context.bot.send_message(chat_id=chat_id, text=family_link.promo_offer(lang, window[1]),
                                       reply_markup=InlineKeyboardMarkup([[button]]))
    except Exception as exc:
        # Nothing is remembered, so their next message tries again.
        log.warning("The gift could not be offered (%s); the next message tries again", type(exc).__name__)
        context.user_data.pop(PROMO_DONE_KEY, None)
    finally:
        _promo_claiming.discard(user_id)


# The button or /gift: the gift and a notice saying until when it can be spent, or why not -- already
# claimed (one per person), or nothing open.
async def _claim_and_tell(context, user_id: int, chat_id: int, telegram_code: "str | None" = None) -> None:
    log = logging.getLogger(__name__)
    try:
        outcome, expires = await asyncio.to_thread(family_link.claim_promo_gift, user_id)
    except Exception as exc:
        log.warning("The gift could not be claimed (%s)", type(exc).__name__)
        return
    lang = await asyncio.to_thread(_notice_language, user_id, telegram_code)
    if outcome == family_link.PROMO_GIVEN:
        text = family_link.promo_notice(lang, expires)
    elif outcome == family_link.PROMO_HAD:
        text = family_link.phrase("gift_already_had", lang)
    else:
        text = family_link.phrase("gift_not_open", lang)
    context.user_data[PROMO_DONE_KEY] = family_link.PROMO_KEY
    try:
        await context.bot.send_message(chat_id=chat_id, text=text)
    except Exception:
        # The credit is theirs either way, and /balance shows it.
        log.debug("The gift's notice could not be sent", exc_info=True)


# Register in a group of its OWN (python-telegram-bot runs one handler per
# group), after the flood gate's: somebody being throttled claims nothing.
# /gift and the button come first in that group and stop there, so no other
# handler answers the command. Any other new message in a private chat may
# get the offer -- not an edit or a group.
def attach_promo_claim(app, group: int = -2) -> None:
    async def _claim_now(update, context) -> None:
        user, chat = update.effective_user, update.effective_chat
        if update.callback_query is not None:
            with contextlib.suppress(Exception):
                await update.callback_query.answer()
        if user is not None and chat is not None and not getattr(user, "is_bot", False):
            await _claim_and_tell(context, user.id, chat.id, getattr(user, "language_code", None))
        raise ApplicationHandlerStop

    app.add_handler(CommandHandler("gift", _claim_now, filters=filters.ChatType.PRIVATE), group=group)
    app.add_handler(CallbackQueryHandler(_claim_now, pattern=f"^{PROMO_CALLBACK}$"), group=group)

    async def _claim_on_message(update, context) -> None:
        if _promo_state["over"]:
            return
        user, chat = update.effective_user, update.effective_chat
        if (update.message is None or user is None or chat is None or chat.type != "private"
                or getattr(user, "is_bot", False)):
            return
        if context.user_data.get(PROMO_DONE_KEY) == family_link.PROMO_KEY or user.id in _promo_claiming:
            return
        _promo_claiming.add(user.id)
        context.application.create_task(
            _offer_gift(context, user.id, chat.id, getattr(user, "language_code", None)))

    app.add_handler(TypeHandler(Update, _claim_on_message), group=group)


DONATION_STEPS = [15, 60, 200]
DONATION_COOLDOWN_FLOOR_DAYS = 3


# ---- Donation reminder + /donate (Telegram Stars) ----
# Cadence: usage only, on a schedule that runs out.
#
# Each bot decides what counts as an "action" -- a finished pack, a completed
# conversion, a delivered download -- and calls maybe_donation_nudge() at
# that point. DONATION_STEPS is how many further actions are needed before
# each successive nudge: the first at 15, the second 60 after that, the third
# 200 after that, and then never again.
#
# What this replaced, and why (v1.2.3):
#
# The old rule was "20 actions OR 14 days since the last nudge", floored at
# 3 days. The time half was the problem. It fired on people who were barely
# using the bot -- the ones least likely to pay for it and most likely to
# read a fortnightly reminder as spam -- and it never stopped, so a user of
# three years who had already decided not to donate would be asked around
# seventy times. An ask that repeats forever is not an ask, it is a tax on
# being a regular.
#
# Usage-only fixes the first half: the nudge now only ever arrives right
# after the bot has just done something useful, which is the one moment it
# has earned the right to ask. The schedule fixes the second: someone who
# has been asked three times across 275 successful actions and has not
# given has answered the question, and continuing to ask only costs
# goodwill.
#
# The counters live in THIS bot's own schema -- the five bots share one
# database but never each other's tables -- so somebody active in two bots
# may be asked by each. That is an accepted tradeoff and it is bounded now,
# because each bot asks at most three times ever.
#
# Anyone with a paid row in star_transactions is never nudged again by that
# bot. Thanking somebody for donating by asking them to donate is the worst
# sentence this file could produce.
#
# ---- pinning the nudge instead of repeating it (off by default) ----
# Pinning the prompt in the chat, so that it stays visible, was proposed
# without being re-sent. The instinct is right -- "ask once, remain visible"
# beats "ask again" -- and the implementation is here, but it is off, for
# three reasons worth reading before turning it on:
#
# A pin is a permanent claim on the top of the user's chat window, for
# something explicitly voluntary. The nudge's own text ends "no pressure
# either way", and a pinned ask contradicts it.
#
# Pinning posts a service message into the chat ("… pinned a message"),
# so the thing meant to avoid a second notification creates one. Pinning
# silently avoids the alert but not the service message.
#
# It competes with the bot's real uses of the chat header. Nothing pins
# today, but the first genuinely useful thing to pin -- a maintenance
# notice, a sticker pack link -- would be arguing with a tip jar.
#
# With the schedule above capping the ask at three times ever, the problem
# pinning was meant to solve is mostly already solved. To have it anyway:
# DONATION_PIN=on. It pins the nudge silently, unpins the previous one first,
# and unpins for good the moment that person donates.
DONATION_PIN = os.environ.get("DONATION_PIN", "off").lower() in ("on", "1", "true", "yes")

# Preset amounts shown as buttons on /donate. Four tiers: a tap that costs
# almost nothing and exists so that saying thanks is possible, two in the
# middle, and a high anchor -- which is there as much to make the middle
# look reasonable as to be chosen. Roughly $0.30 / $1 / $3 / $10 at what a
# user pays for Stars.
DONATE_STAR_OPTIONS = [15, 50, 150, 500]
# Loose sanity ceiling for /donate <amount> -- not Telegram's real per-invoice
# cap (which Telegram enforces itself; a rejected amount just surfaces
# Telegram's own error text back to the sender), just a guard against an
# obvious typo like an extra zero or two.
MAX_DONATION_STARS = 100_000

STARS_SANDBOX = os.environ.get("FAMILY_STARS_SANDBOX", "").strip().lower() in ("1", "true", "yes", "on")
if STARS_SANDBOX:
    logging.getLogger(__name__).warning(
        "FAMILY_STARS_SANDBOX is on: Stars top-ups will be credited WITHOUT charging anybody. "
        "This must never be set on a bot real people use.")

# ---- Paying without paying, for TestBot ----
# With this on, a Stars top-up skips Telegram entirely: no invoice is sent,
# nothing is charged, and the credit lands in the balance exactly as a real
# payment would put it there. It exists because the alternative for testing
# the money path is spending real Stars on every run, and the part worth
# testing is what happens *after* the payment -- the rate, the first-payment
# bonus, the ledger row, the balance the user is shown.
#
# It is off unless the environment says otherwise, and the environment that
# says otherwise is testbot/token.env. Two things make it safe to have in the
# shared file rather than in a fork of it:
#
# every message it produces says so, in the user's own language, so nobody
# can believe they paid;
# it logs a warning at import, so a production process that somehow had it
# set would say so in the first line of its log rather than silently
# handing out free credit.
#
# Fiat is deliberately not covered: a card payment has a provider behind it
# and a sandbox for it belongs to that provider, not here.
#
# ---- optional fiat alternative (USD) to Stars ----
# Cashing Stars out to real money goes through Fragment (Stars -> TON ->
# sell on an exchange) -- several hops for something as simple as "cover the
# hosting bill." A regular Telegram Payments provider skips that: connect
# one via @BotFather -> /mypayments (Stripe or another provider that
# supports the operator's country), then set PAYMENT_PROVIDER_TOKEN_USD. Nothing below
# activates until that's set -- with it unset, /donate behaves exactly as it
# did before (Stars only).
#
# "exp"/min/max here are straight from Telegram's own reference table
# (https://core.telegram.org/bots/payments/currencies.json, checked
# 2026-08-24) -- invoice amounts must be in the currency's smallest unit
# (10**exp per whole unit), e.g. $5.00 -> 500. Don't add another currency
# here without checking that table for its real exp -- guessing it risks
# over/undercharging someone by a factor of 100. Its options list must stay
# the same length as DONATE_STAR_OPTIONS -- donate_command() zips them
# together into one Stars-column-then-fiat-column button grid per row.
FIAT_CURRENCIES = {
    "USD": {
        "symbol": "$", "label": "USD", "exp": 2,
        # Deliberately not a straight conversion of the Stars column. The
        # Stars tiers are priced for a tap; a card payment has a floor below
        # which the processor's own fee eats most of it, so the bottom tier
        # is $1 rather than $0.30.
        "options": [1, 3, 5, 10], "min_minor": 100, "max_minor": 1_000_000,
    },
}


# ---- the freeze ----
# Real-currency donations are FROZEN as of v1.3.0. The code below is
# complete and stays complete; what it does is nothing.
#
# Why frozen rather than deleted: connecting a provider is a decision about
# payouts and a country, not about this file, and the day it is made the work
# should already be done. Deleting it would mean rewriting the button grid,
# the amount validation, the invoice call, the ledger's currency column and
# three languages' worth of strings, all of which exist and all of which
# work.
#
# Why frozen rather than just left unconfigured: it already did nothing
# without PAYMENT_PROVIDER_TOKEN_USD, but "does nothing because a variable
# happens to be empty" is one accidental deploy-variable away from a half-
# enabled payment path -- an invoice offered on a rail that cannot take it,
# in front of a real user. One flag, checked at the single point every fiat
# path already goes through, so the freeze cannot be lifted by accident.
#
# To unfreeze: set FIAT_DONATIONS=on AND PAYMENT_PROVIDER_TOKEN_USD=<token>.
# Both, deliberately. Nothing else has to change.
FIAT_DONATIONS = os.environ.get("FIAT_DONATIONS", "off").lower() in ("on", "1", "true", "yes")


# The one chokepoint. Every fiat path in this file asks this first --
# the button grid via _available_fiat_currencies, `/donate 5 usd` before it
# validates anything, and _send_donation_invoice before it calls Telegram
# -- so returning None here is the whole freeze, and no other function
# needed a line changed to honour it.
def _fiat_provider_token(currency: str) -> str | None:
    if not FIAT_DONATIONS:
        return None
    return os.environ.get(f"PAYMENT_PROVIDER_TOKEN_{currency}") or None


def _available_fiat_currencies() -> list[str]:
    return [c for c in FIAT_CURRENCIES if _fiat_provider_token(c)]


# amount is in the currency's smallest unit (see FIAT_CURRENCIES) for
# fiat, or a plain Stars count for XTR.
def format_ledger_amount(amount: int, currency: str) -> str:
    if currency == "XTR":
        return f"{amount}⭐"
    cfg = FIAT_CURRENCIES.get(currency)
    if not cfg:
        return f"{amount} {currency}"
    return f"{amount / (10 ** cfg['exp']):g} {cfg['symbol']}"


# Blocking; the async wrapper below is what handlers call. One statement
# to bump-and-read, and a second one only in the rare case where the nudge
# actually fires.
def _donation_nudge_due(user_id: int) -> bool:
    count, last_shown, times_shown, donated = db.bump_donation_action(user_id)

    if donated:
        return False
    if times_shown >= len(DONATION_STEPS):
        # asked three times across 275 actions; that is an answer
        return False

    if last_shown:
        days_since = (datetime.now(timezone.utc) - datetime.fromisoformat(last_shown)).days
        if days_since < DONATION_COOLDOWN_FLOOR_DAYS:
            # hard floor -- never twice in quick succession
            return False

    if count < DONATION_STEPS[times_shown]:
        return False

    db.reset_donation_prompt(user_id)
    return True


# Await right after a successful action. Returns text to append to the reply, or None most of the time (send nothing).
#
# Async because it writes to the database, and this is called on the
# success path of the bot's main job -- doing it inline on the event loop
# stalls every other user's update for the round trip.
#
# `context` and `chat_id` are only used when DONATION_PIN is on, in which
# case the nudge is sent as its own message and pinned rather than handed
# back to be appended -- there is nothing to pin about a sentence glued to
# the end of somebody else's reply. That path returns None, so a caller
# that passes them and one that does not both do the right thing with the
# return value.
async def maybe_donation_nudge(user_id: int, lang: str, context=None, chat_id: int | None = None) -> str | None:
    try:
        due = await asyncio.to_thread(_donation_nudge_due, user_id)
    except Exception:
        logging.getLogger(__name__).debug("Donation nudge check failed", exc_info=True)
        return None
    if not due:
        return None
    text = i18n.t(lang, "donation_nudge", download=_download_bot_name())
    if DONATION_PIN and context is not None and chat_id is not None:
        await _pin_donation_nudge(context, user_id, chat_id, text)
        return None
    return text


# Send the nudge on its own and pin it, replacing any earlier one.
#
# Every step is best-effort. A pin that fails must not cost the user the
# action they actually asked for, and pinning is the sort of thing
# Telegram refuses for reasons outside this bot's control -- a chat
# cleared, a message older than the pin limit, a client that unpinned it
# already. `disable_notification=True` because a nudge that pings someone's
# phone is worse than one that does not; it still leaves the "pinned a
# message" service line, which is one of the reasons this is off by
# default.
async def _pin_donation_nudge(context, user_id: int, chat_id: int, text: str) -> None:
    try:
        previous = await asyncio.to_thread(db.get_pinned_donation_message, user_id)
    except Exception:
        previous = None
    if previous:
        try:
            await context.bot.unpin_chat_message(chat_id=chat_id, message_id=previous)
        except Exception:
            logging.getLogger(__name__).debug("Could not unpin the previous nudge", exc_info=True)
    try:
        sent = await context.bot.send_message(chat_id=chat_id, text=text)
        await context.bot.pin_chat_message(
            chat_id=chat_id, message_id=sent.message_id, disable_notification=True)
    except Exception:
        logging.getLogger(__name__).debug("Could not pin the donation nudge", exc_info=True)
        return
    try:
        await asyncio.to_thread(db.set_pinned_donation_message, user_id, sent.message_id)
    except Exception:
        logging.getLogger(__name__).debug("Could not record the pinned nudge", exc_info=True)


# Called when somebody donates. Whatever the cadence says, the ask is
# over for this person -- and leaving it pinned would make a thank-you look
# like a repeat request.
async def unpin_donation_nudge(context, user_id: int, chat_id: int) -> None:
    try:
        previous = await asyncio.to_thread(db.get_pinned_donation_message, user_id)
    except Exception:
        return
    if not previous:
        return
    try:
        await context.bot.unpin_chat_message(chat_id=chat_id, message_id=previous)
    except Exception:
        logging.getLogger(__name__).debug("Could not unpin after a donation", exc_info=True)
    try:
        await asyncio.to_thread(db.set_pinned_donation_message, user_id, None)
    except Exception:
        pass


# The language to answer a payment in. Never the reason a payment goes
# uncredited: when the database cannot say which language the payer chose,
# their Telegram app's, else English.
async def payer_language(update, context) -> str:
    user = update.effective_user
    try:
        return await i18n.get_lang(user.id, context)
    except Exception as exc:
        logging.getLogger(__name__).warning(
            "payment: the payer's language could not be read (%s); using their app's", type(exc).__name__)
        code = (getattr(user, "language_code", None) or "").split("-")[0].lower()
        return code if code in i18n.SUPPORTED_LANGUAGES else "en"


# This bot's star_transactions row for an invoice is bookkeeping -- the credit is
# family_link.topup's -- so it is written after the credit, tried again through a
# database blip, and never stops a payment.
_MARK_ATTEMPTS = 3
_MARK_BACKOFF_SECONDS = (1.0, 3.0)


# Set this bot's row for the invoice `payload` to `status`. Never raises;
# returns whether it was written.
async def mark_star_transaction(payload: str, status: str, charge_id: "str | None" = None) -> bool:
    log = logging.getLogger(__name__)
    for attempt in range(1, _MARK_ATTEMPTS + 1):
        try:
            await asyncio.to_thread(db.update_star_transaction, payload, status, charge_id)
            return True
        except psycopg.OperationalError as exc:
            if attempt == _MARK_ATTEMPTS:
                log.error("payment: the invoice row could not be marked %s after %d tries (%s)",
                          status, attempt, type(exc).__name__)
                return False
            await asyncio.sleep(_MARK_BACKOFF_SECONDS[attempt - 1])
        except Exception:
            log.exception("payment: the invoice row could not be marked %s", status)
            return False
    return False


# Credit a Stars payment once, and see that nobody who paid is left with
# nothing. Returns family_link.topup's result; or None when the caller must do
# nothing more: the payment was credited before (Telegram delivered it again),
# or it could not be credited and has been refunded or handed to the operator,
# with the payer told -- a conversion it paid for is then not started.
#
# The credit comes first and this bot's row after it. topup itself retries a
# database blip; what happens when it still fails is _payment_not_credited's.
async def credit_stars_payment(update, context, user, stars: int, lang: str, payload: str,
                               charge_id: "str | None", detail: str) -> "dict | None":
    try:
        result = await asyncio.to_thread(family_link.topup, user.id, stars, detail, charge_id)
    except Exception as exc:
        await _payment_not_credited(update, context, user, stars, lang, payload, charge_id, exc)
        return None
    if result is None and charge_id:
        try:
            held = await asyncio.to_thread(family_link.charge_claim, charge_id)
        except Exception as exc:
            held = None
            logging.getLogger(__name__).warning(
                "payment: charge %s was seen before; its claim could not be read (%s)",
                charge_id, type(exc).__name__)
        if held is not None and held.startswith(family_link.UNCREDITED_CLAIM):
            emit_event("warning", "payment",
                       f"A Stars payment of {stars} XTR that was refunded or put aside earlier was "
                       f"delivered again; its record was left as it was (charge {charge_id}).")
            return None
    await mark_star_transaction(payload, "paid", charge_id)
    if result is None:
        # Telegram delivered a payment it had already delivered. It was credited
        # the first time; crediting it again is the person paying once and being
        # paid twice, and thanking them twice is just noise.
        emit_event("warning", "payment", "A Stars payment was delivered twice and credited once.")
    elif result.get("recovered"):
        emit_event("warning", "payment",
                   f"A Stars payment of {stars} XTR was credited, but the database lost its answer; "
                   f"the bot read the credit back and carried on (charge {charge_id}).")
    return result


# A payment topup gave up on. Its claim is staked first (family_link.
# claim_uncredited), so that no later delivery of it can credit it once it is
# refunded; then:
#
# * staked: the Stars go back (refundStarPayment), the row says "refunded",
#   the payer is told (topup_refunded) and so is the operator;
# * topup's own claim was there: the credit landed, from an attempt whose
#   answer was lost. Nothing is refunded and nothing more is said to the
#   payer (the credit is on /balance); the operator is told;
# * another delivery's claim: that one deals with it;
# * no claim could be staked (the database is away, or there is no charge
#   id), or the refund failed: whether it was credited is not known, or
#   Telegram said no, so nothing more is done by itself -- the payer is told it will be put right (topup_failed), and the operator gets the charge id.
async def _payment_not_credited(update, context, user, stars: int, lang: str, payload: str,
                                charge_id: "str | None", failure: Exception) -> None:
    log = logging.getLogger(__name__)
    log.error("payment: charge %s could not be credited (%s)", charge_id, type(failure).__name__)

    async def tell(key: str) -> None:
        try:
            await update.message.reply_text(i18n.t(lang, key, stars=stars))
        except Exception:
            log.warning("payment: the payer could not be told (%s)", key, exc_info=True)

    async def by_hand(why: str) -> None:
        text = (f"A Stars payment of {stars} XTR could not be credited ({type(failure).__name__}), and "
                f"{why}: put it right by hand (user {user.id}, charge {charge_id or 'none'}, "
                f"invoice {payload}).")
        log.critical("payment: %s", text)
        emit_event("error", "payment", text, keep=True)
        await tell_owner_directly(context.bot, f"🚨 {family_link._display_name or 'A bot'}: {text}")
        await mark_star_transaction(payload, "paid", charge_id)
        await tell("topup_failed")

    if not charge_id:
        await by_hand("it has no charge id to claim or refund it by")
        return
    try:
        held = await asyncio.to_thread(family_link.claim_uncredited, charge_id)
    except Exception as exc:
        await by_hand(f"whether an earlier try credited it could not be checked ({type(exc).__name__})")
        return
    if held is not None:
        if held.startswith(family_link.UNCREDITED_CLAIM):
            log.info("payment: charge %s is being dealt with by another delivery of it", charge_id)
            return
        await mark_star_transaction(payload, "paid", charge_id)
        emit_event("warning", "payment",
                   f"A Stars payment of {stars} XTR was credited, but the answer was lost, so the payer was "
                   f"not told (charge {charge_id}).")
        return
    try:
        await context.bot.refund_star_payment(user_id=user.id, telegram_payment_charge_id=charge_id)
    except Exception as exc:
        await by_hand(f"refunding it failed too ({type(exc).__name__}); its claim is staked, so no later "
                      f"delivery of it credits it")
        return
    await mark_star_transaction(payload, "refunded", charge_id)
    await tell("topup_refunded")
    emit_event("warning", "payment",
               f"A Stars payment of {stars} XTR could not be credited ({type(failure).__name__}), so it was "
               f"refunded (charge {charge_id}).")


# Turn a completed payment into credit, and say what it bought.
#
# The one place money becomes balance, so the real payment path and the
# sandbox path cannot drift apart -- which for a thing that hands out
# credit is the drift that matters.
#
# Returns the text to send, or None when there is nothing more to say: a
# payment that was already credited (see family_link.topup), or one that could
# not be credited and was dealt with (credit_stars_payment). It always names three things: what was
# charged, what was credited, and what the credit can and cannot do. The
# last of those is not decoration -- credit is worth more than the Stars
# paid for it and cannot be paid back out, so a message that only said
# thanks for 15 ⭐ would be describing a donation rather than the
# purchase this now is.
async def _credit_topup(update_or_chat, context, user, amount: int, lang: str,
                        payload: str, charge_id: str | None, sandbox: bool = False) -> str:
    if sandbox:
        result = await asyncio.to_thread(family_link.topup, user.id, amount, "sandbox top-up", charge_id)
        await mark_star_transaction(payload, "paid", charge_id)
    else:
        result = await credit_stars_payment(update_or_chat, context, user, amount, lang, payload, charge_id,
                                            "stars top-up")
    if result is None:
        return None
    # `total` and `convert_bot` are for the bots that take donations: there the
    # thank-you says the credit arrived in ConvertBot, the one place it can be
    # spent. ConvertBot's own wording does not use them.
    text = i18n.t(lang, "topup_thanks", stars=result["stars"],
                  credited=result["credited"], balance=result["balance"],
                  total=result["credited"] + result["bonus"], convert_bot=_convert_bot_name())
    if result["bonus"]:
        text += "\n" + i18n.t(lang, "topup_thanks_bonus", bonus=result["bonus"])
    text += "\n\n" + i18n.t(lang, "premium_line", download=_download_bot_name())
    text += "\n\n" + i18n.t(lang, "credit_cannot_be_withdrawn")
    if sandbox:
        text = i18n.t(lang, "sandbox_notice") + "\n\n" + text
    # What was paid and what it bought, not who paid: the operator reads the family log, which carries no user details. The ledger keeps the id,
    # which is where /balance <id> looks when somebody asks.
    emit_event(
        "info", "payment",
        ("SANDBOX top-up (nothing charged): " if sandbox else "Top-up: ")
        + f"{result['stars']} XTR -> {result['credited']} credit"
        + (f" +{result['bonus']} bonus" if result["bonus"] else ""),
    )
    return text


# amount is in the currency's smallest unit for fiat (see
# FIAT_CURRENCIES), or a plain Stars count for XTR. Returns None on
# success, or an error message to show the sender if Telegram itself
# rejects the amount/currency (e.g. above Telegram's own per-invoice cap,
# or no provider connected for that currency).
async def _send_donation_invoice(chat_id: int, user, context, amount: int, lang: str, currency: str = "XTR") -> str | None:
    if currency != "XTR" and not _fiat_provider_token(currency):
        # Belt and braces. Nothing reaches here with a frozen currency today
        # -- every caller checks first -- and the cost of being wrong about
        # that is an invoice a user cannot pay, so it is checked again before
        # anything is written to the ledger.
        return i18n.t(lang, "donate_currency_not_configured", currency=currency)
    payload = f"donate:{uuid.uuid4().hex}"
    await asyncio.to_thread(
        db.record_star_invoice, user.id, user.username, amount, "donation", payload,
        "invoiced", currency,
    )
    if STARS_SANDBOX and currency == "XTR":
        # No invoice, no precheckout, no successful_payment update -- so this
        # credits the balance itself rather than waiting for a callback that
        # is never coming. The charge id records which path wrote the row, so
        # a sandbox top-up is distinguishable in the ledger forever rather
        # than looking like money that arrived.
        text = await _credit_topup(chat_id, context, user, amount, lang,
                                   payload, f"sandbox:{payload}", sandbox=True)
        await context.bot.send_message(chat_id=chat_id, text=text)
        return None

    provider_token = "" if currency == "XTR" else (_fiat_provider_token(currency) or "")
    try:
        await context.bot.send_invoice(
            chat_id=chat_id,
            title=i18n.t(lang, "donate_invoice_title"),
            # Fiat buys no credit (see donation_payment_received), so its
            # invoice must not say it does -- it used to render "adds 500 ⚡"
            # for a five-dollar donation, from the amount in cents.
            description=(i18n.t(lang, "donate_invoice_description",
                                credited=(await asyncio.to_thread(family_link.quote_topup, user.id, amount))["total"])
                         if currency == "XTR"
                         else i18n.t(lang, "donate_invoice_description_fiat")),
            payload=payload,
            # empty string is required for Telegram Stars payments
            provider_token=provider_token,
            currency=currency,
            prices=[LabeledPrice(i18n.t(lang, "donate_invoice_label"), amount)],
        )
        return None
    except Exception as exc:
        await asyncio.to_thread(db.update_star_transaction, payload, "failed")
        return i18n.t(lang, "donate_invoice_error", error=exc)


# whole_amount is in whole units (a Stars count, or whole dollars for
# USD). Returns (amount in the invoice's own unit, None) on success, or
# (None, error message) if it's outside the currency's allowed range.
def _validate_donation_amount(whole_amount: int, currency: str, lang: str) -> tuple[int | None, str | None]:
    if currency == "XTR":
        if whole_amount > MAX_DONATION_STARS:
            return None, i18n.t(lang, "donate_too_many_stars", max=MAX_DONATION_STARS)
        return whole_amount, None
    cfg = FIAT_CURRENCIES[currency]
    amount = whole_amount * (10 ** cfg["exp"])
    if amount < cfg["min_minor"] or amount > cfg["max_minor"]:
        lo = cfg["min_minor"] / (10 ** cfg["exp"])
        hi = cfg["max_minor"] / (10 ** cfg["exp"])
        return None, i18n.t(lang, "donate_out_of_range", currency=currency, lo=f"{lo:g}", hi=f"{hi:g}", symbol=cfg["symbol"])
    return amount, None


# /donate -- with no args, shows preset-amount buttons for Stars plus
# any fiat currency that has a payment provider connected (see
# FIAT_CURRENCIES above), with a Custom button per currency for anything
# else. /donate <amount> [currency] skips straight to an invoice --
# currency defaults to Stars, e.g. /donate 500 or /donate 5 usd.
async def donate_command(update, context) -> None:
    lang = await i18n.get_lang(update.effective_user.id, context)
    if context.args:
        raw = context.args[0].replace(",", "")
        currency = "XTR"
        if len(context.args) > 1:
            requested = context.args[1].upper()
            if requested not in FIAT_CURRENCIES:
                await update.message.reply_text(i18n.t(lang, "donate_unknown_currency", currency=context.args[1]))
                return
            # Frozen or unconfigured both land here, and the sentence is the
            # same either way -- "not set up on this bot" is true of both and
            # is what the user needs to know. See FIAT_DONATIONS above.
            if not _fiat_provider_token(requested):
                await update.message.reply_text(i18n.t(lang, "donate_currency_not_configured", currency=requested))
                return
            currency = requested
        if not raw.lstrip("-").isdigit() or int(raw) <= 0:
            await update.message.reply_text(i18n.t(lang, "donate_invalid_amount"))
            return

        amount, validation_error = _validate_donation_amount(int(raw), currency, lang)
        if validation_error:
            await update.message.reply_text(validation_error)
            return

        error = await _send_donation_invoice(update.effective_chat.id, update.effective_user, context, amount, lang, currency)
        if error:
            await update.message.reply_text(error)
        return

    # One row per preset tier, Stars in the left column and each connected
    # fiat currency in its own column to the right -- e.g. with just USD
    # connected: [15⭐ 1$] / [50⭐ 5$] / [100⭐ 10$] -- plus a final row of
    # Custom buttons, one per column, for anything not on the list.
    fiat_options = _available_fiat_currencies()
    columns = [("XTR", DONATE_STAR_OPTIONS, "⭐")] + [
        (ccy, FIAT_CURRENCIES[ccy]["options"], FIAT_CURRENCIES[ccy]["symbol"]) for ccy in fiat_options
    ]
    kb_rows = [
        [
            InlineKeyboardButton(
                _donate_button_label(ccy, amount, symbol),
                callback_data=f"donate:{amount}" if ccy == "XTR" else f"donatefiat:{ccy}:{amount}",
            )
            for (ccy, _, symbol), amount in zip(columns, row)
        ]
        for row in zip(*(options for _, options, _ in columns))
    ]
    kb_rows.append([
        InlineKeyboardButton(i18n.t(lang, "donate_custom_button", symbol=symbol), callback_data=f"donatecustom:{ccy}")
        for ccy, _, symbol in columns
    ])
    kb = InlineKeyboardMarkup(kb_rows)

    # Said before the amount is chosen, not only in the thank-you: a Stars
    # payment becomes credit that cannot be taken back out, and nobody should
    # find that out after paying.
    # What THIS person's next Stars earn: the ladder counts every Star they
    # have ever paid, so the same button means a different amount of credit
    # for somebody new than for somebody who has paid a thousand.
    totals = await asyncio.to_thread(family_link.star_totals, update.effective_user.id)
    multiplier, left = family_link.ladder_position(totals["stars_paid"])
    base_rate = family_link.credit_for_stars(1)
    premium = totals["stars_paid"] > 0
    if left:
        credit_line = i18n.t(lang, "donate_prompt_credit" if premium else "donate_prompt_credit_first",
                             left=left, mult=f"{multiplier:g}", each=f"{base_rate * multiplier:g}")
    else:
        credit_line = i18n.t(lang, "donate_prompt_credit_base", rate=base_rate)
    prompt = i18n.t(lang, "donate_prompt_premium" if premium else "donate_prompt", credit=credit_line,
                    download=_download_bot_name())
    await update.message.reply_text(prompt, reply_markup=kb)


# The amount and its currency. The bonus is no longer on the button: it
# depends on what this person has paid before, across all their payments,
# so the prompt above the buttons says what their next Stars earn.
def _donate_button_label(ccy: str, amount: int, symbol: str) -> str:
    return f"{amount} {symbol}"


# Callback data is not the button's. It is whatever the client sends back,
# and a modified client can send anything at all for a button that exists --
# so the three handlers below check what they are given against what this bot
# actually offered, exactly as the typed `/donate <amount>` path above always
# has. Taken on trust, `donate:abc` raised ValueError, `donatefiat:x` raised
# on the unpack and an unknown currency raised KeyError: three ways for
# anybody to fill the operator's crash channel from a phone, and a fourth to
# raise an invoice for an amount no tier offers, which is the one thing
# MAX_DONATION_STARS exists to prevent.
async def donate_amount_chosen(update, context) -> None:
    query = update.callback_query
    lang = await i18n.get_lang(update.effective_user.id, context)
    _, _, tail = (query.data or "").partition(":")
    if not tail.isdigit() or int(tail) not in DONATE_STAR_OPTIONS:
        await query.answer(i18n.t(lang, "donate_invalid_amount"), show_alert=True)
        return
    await query.answer()
    error = await _send_donation_invoice(
        query.message.chat_id, update.effective_user, context, int(tail), lang
    )
    if error:
        await context.bot.send_message(chat_id=query.message.chat_id, text=error)


async def donate_fiat_amount_chosen(update, context) -> None:
    query = update.callback_query
    lang = await i18n.get_lang(update.effective_user.id, context)
    parts = (query.data or "").split(":", 2)
    currency = parts[1] if len(parts) == 3 else ""
    whole_amount = parts[2] if len(parts) == 3 else ""
    cfg = FIAT_CURRENCIES.get(currency)
    # _available_fiat_currencies() and not FIAT_CURRENCIES: a currency that is
    # known but has no provider token, or is frozen, was never on a button.
    if (cfg is None or currency not in _available_fiat_currencies()
            or not whole_amount.isdigit() or int(whole_amount) not in cfg["options"]):
        await query.answer(i18n.t(lang, "donate_invalid_amount"), show_alert=True)
        return
    amount = int(whole_amount) * (10 ** cfg["exp"])
    await query.answer()
    error = await _send_donation_invoice(query.message.chat_id, update.effective_user, context, amount, lang, currency)
    if error:
        await context.bot.send_message(chat_id=query.message.chat_id, text=error)


# Tapping a 'Custom' button asks for an amount via ForceReply; the
# actual amount is picked up by donate_custom_amount_received below,
# matched via the donate_custom_currency flag this sets in user_data.
async def donate_custom_button_chosen(update, context) -> None:
    query = update.callback_query
    lang = await i18n.get_lang(update.effective_user.id, context)
    _, _, currency = (query.data or "").partition(":")
    if currency != "XTR" and currency not in _available_fiat_currencies():
        await query.answer(i18n.t(lang, "donate_invalid_amount"), show_alert=True)
        return
    await query.answer()
    context.user_data["donate_custom_currency"] = currency
    unit = i18n.t(lang, "stars_unit") if currency == "XTR" else FIAT_CURRENCIES[currency]["label"]
    prompt = await context.bot.send_message(
        chat_id=query.message.chat_id,
        text=i18n.t(lang, "donate_custom_ask", unit=unit),
        reply_markup=ForceReply(selective=True, input_field_placeholder="e.g. 500"),
    )
    remember_force_reply(context, prompt)


# Register in a group before the bot's normal text handling (see
# track_activity for the same pattern) -- a no-op unless
# donate_custom_button_chosen just set the awaiting-amount flag, in which
# case it consumes the reply and stops it from also being treated as a
# normal message (ApplicationHandlerStop).
async def donate_custom_amount_received(update, context) -> None:
    currency = context.user_data.get("donate_custom_currency")
    if not currency:
        return
    context.user_data.pop("donate_custom_currency", None)
    context.user_data.pop(FORCE_REPLY_KEY, None)
    lang = await i18n.get_lang(update.effective_user.id, context)

    raw = (update.message.text or "").strip().replace(",", "")
    if not raw.lstrip("-").isdigit() or int(raw) <= 0:
        await update.message.reply_text(i18n.t(lang, "donate_invalid_amount_retry"))
        raise ApplicationHandlerStop

    amount, validation_error = _validate_donation_amount(int(raw), currency, lang)
    if validation_error:
        await update.message.reply_text(validation_error)
        raise ApplicationHandlerStop

    error = await _send_donation_invoice(update.effective_chat.id, update.effective_user, context, amount, lang, currency)
    if error:
        await update.message.reply_text(error)
    raise ApplicationHandlerStop


# ---- primitives for bots that ALSO have their own Stars flow (e.g. ConvertBot's
# /convert), which need to check the payload prefix themselves and only fall
# through to these for "donate:"-prefixed ones ----
#
# Caller has already confirmed query.invoice_payload starts with 'donate:'.
async def donation_precheckout(query) -> None:
    await query.answer(ok=True)


# Caller has already confirmed the payload starts with 'donate:'.
#
# A payment used to end in a thank-you and nothing else. Now it ends in
# credit, through the same _credit_topup the sandbox uses -- so what a
# tester sees and what a payer sees are produced by one function.
#
# Fiat still only gets the thank-you: the credit rate is defined against
# Stars, and inventing an exchange rate from a currency's minor units would
# be making up a number.
async def donation_payment_received(update, context) -> None:
    sp = update.message.successful_payment
    user = update.effective_user
    lang = await payer_language(update, context)
    if sp.currency == "XTR":
        text = await _credit_topup(update, context, user, sp.total_amount, lang,
                                   sp.invoice_payload, sp.telegram_payment_charge_id)
        if text is None:
            return
        await update.message.reply_text(text)
    else:
        await mark_star_transaction(sp.invoice_payload, "paid", sp.telegram_payment_charge_id)
        emit_event(
            "info", "payment",
            f"Donation received: {format_ledger_amount(sp.total_amount, sp.currency)}",
        )
        await update.message.reply_text(i18n.t(lang, "donate_thanks", amount=sp.total_amount))
    # The ask is over for this person -- _donation_nudge_due checks the same
    # paid row and will never fire again, and anything still pinned comes
    # down now rather than sitting above a thank-you.
    await unpin_donation_nudge(context, user.id, update.effective_chat.id)


# How a ledger reason reads in /balance. Reasons stay short English tokens (see
# below), but "refund" beside credit coming back reads as Stars coming back,
# and in what the bots say only Stars are ever refunded -- and they are not.
_LEDGER_LABELS = {"refund": "returned"}

# How many of the latest movements /balance prints; the balance page under /help says it.
BALANCE_RECENT_ROWS = 8


# /balance -- what this person is holding, and what it is for.
#
# Registered by every bot rather than only by the ones that charge, because
# the balance is one wallet for the whole family: somebody who topped up in
# StickerBot has to be able to ask StickerBot where it went.
#
# It always prints the rate and the no-withdrawal line, not only when the
# balance is zero. A number on its own invites exactly the wrong question
# later -- whether it can be had back -- and the answer costs nothing to give
# before it is asked.
async def balance_command(update, context) -> None:
    user = update.effective_user
    lang = await i18n.get_lang(user.id, context)
    totals = await asyncio.to_thread(family_link.star_totals, user.id)
    rows = await asyncio.to_thread(family_link.star_ledger_for, user.id, BALANCE_RECENT_ROWS)
    lines = [i18n.t(lang, "balance_header", balance=totals["balance"])]
    if totals["stars_paid"] > 0 or totals["spent"] > 0:
        lines.append(i18n.t(lang, "balance_totals", paid=totals["stars_paid"],
                            credited=totals["topped_up"], spent=totals["spent"]))
    if totals["stars_paid"] > 0:
        lines.append(i18n.t(lang, "premium_line", download=_download_bot_name()))
    lines.append("")
    if totals.get("bonus"):
        lines.append(i18n.t(lang, "balance_bonus_line", bonus=totals["bonus"],
                            soon=totals["bonus_next_amount"],
                            date=totals["bonus_next_expiry"].strftime("%d.%m.%Y")))
    multiplier, left = family_link.ladder_position(totals["stars_paid"])
    base_rate = family_link.credit_for_stars(1)
    if left:
        lines.append(i18n.t(lang, "balance_rate", left=left, mult=f"{multiplier:g}",
                            each=f"{base_rate * multiplier:g}"))
    else:
        lines.append(i18n.t(lang, "balance_rate_base", rate=base_rate))
    lines.append(i18n.t(lang, "credit_cannot_be_withdrawn"))
    if rows:
        lines.append("")
        lines.append(i18n.t(lang, "balance_recent"))
        for row in rows:
            when = row["occurred_at"].strftime("%d %b")
            sign = "+" if row["delta"] > 0 else ""
            # The reason is a short English token from LEDGER_REASONS rather
            # than a translated phrase, the same choice /mystars makes about
            # ledger data: one word that groups rows, not prose.
            lines.append(f"  {when}  {sign}{row['delta']} ⚡  "
                         f"{_LEDGER_LABELS.get(row['reason'], row['reason'])}")
    if not rows and totals["balance"] == 0:
        lines.append("")
        lines.append(i18n.t(lang, "balance_empty_hint"))
    await update.message.reply_text("\n".join(lines))


# ---- full standalone handlers, for bots (like StickerBot) whose ONLY Stars
# usage is donations -- register these two directly, no branching needed ----
async def donation_precheckout_callback(update, context) -> None:
    query = update.pre_checkout_query
    if not query.invoice_payload.startswith("donate:"):
        await query.answer(ok=False, error_message="Unknown order.")
        return
    await donation_precheckout(query)


async def donation_payment_callback(update, context) -> None:
    sp = update.message.successful_payment
    if not sp.invoice_payload.startswith("donate:"):
        return
    await donation_payment_received(update, context)


async def publish_profile(application) -> None:
    logger = logging.getLogger(__name__)
    for language in (None,) + tuple(i18n.SUPPORTED_LANGUAGES):
        lang = language or "en"
        try:
            await application.bot.set_my_short_description(
                short_description=i18n.t(lang, "bot_short_description"),
                language_code=language,
            )
            await application.bot.set_my_description(
                description=i18n.t(lang, "bot_description"),
                language_code=language,
            )
        except Exception:
            logger.warning("Could not publish the %s profile text.",
                           language or "default", exc_info=True)


# ---- The two screens somebody sees before they ever press Start ----
# A Telegram bot has three pieces of profile text and the family was setting
# one of them. set_my_commands fills the slash menu, which only helps once the chat is already open. The other two are what a stranger meets first:
#
# the short description -- one line, next to the bot in search results and
# under its name on the profile card;
# the description -- up to 512 characters, and the whole of what an empty
# chat shows above the Start button, under "What can this bot do?".
#
# Both were blank, so an empty chat said nothing at all and search results
# showed a name and a username. Both take a language_code, so all three
# languages go up, and the English text goes up twice: once tagged "en" and
# once untagged, because the untagged one is what Telegram falls back to for
# somebody whose client is in German.
#
# Called from each bot's _post_init beside set_my_commands. It costs six API
# calls on a start that happens a few times a day, and it never raises: a rate
# limit on a cosmetic call is not a reason to fail a deploy.
#
# ---- The slash menu, twice ----
# Every bot in the family handles commands it never offers. The operator-only ones -- /status, /dbdump, /messageas and each bot's own -- were kept out of
# set_my_commands on the sound reasoning that there is no point advertising to
# a stranger a command they cannot run. The unsound part was that this also
# hid them from the one person who can: the operator types /status into the bot from memory, or does not, and a command nobody remembers is a command
# that may as well not exist.
#
# Telegram already has the answer and the family was not using it. A command
# menu has a *scope*, and BotCommandScopeChat sets one for a single chat.
# So the menu goes up twice: the public list at the default scope, which is
# what everybody sees, and the public list plus the operator-only ones in each
# admin's own chat with the bot. Nobody else's menu changes, and the guards
# are untouched -- a scope decides what is offered, never what is allowed.
#
# Two things are worth knowing about scopes:
#
# A scoped menu outlives the reason for it. Drop an id from *_ADMIN_ID and
# that person keeps the longer menu until somebody calls delete_my_commands
# for their chat. It is cosmetic -- every one of those commands still checks
# _is_admin and still refuses them -- but it is why the menu is not a
# permission.
# set_my_commands for a chat Telegram has never seen fails. An admin who has
# never opened their own bot is exactly that chat, so this never raises: a
# cosmetic call is not a reason to fail a deploy, same as publish_profile.
#
# AND IN THREE LANGUAGES, SINCE v1.6.0
# The bots answer in English, Uzbek and Russian everywhere except the one list
# somebody reads before they have understood anything. A menu also takes a
# language_code -- the same way publish_profile() already sends the profile
# text three times -- and Telegram picks the list matching the client's own
# language, falling back to the untagged one.
#
# So English lives in each bot's BOT_COMMANDS, where the menu can be read by
# reading bot.py, and the other two live in i18n.COMMAND_MENU keyed by command
# name. A command with no translation keeps its English description rather
# than disappearing from that language's menu, which is the one failure mode
# worth designing against: a half-translated menu is missing commands, and a
# missing command looks like a bot that cannot do the thing.
#
# Four commands are deliberately NOT translated, and they are the four that
# look most like they should be. /en, /uz and /rus are each described in the
# language they switch *to*, and /language is described in all three at once.
# A per-language menu does not change that: somebody whose client is Russian
# but who wants Uzbek has to recognise "O'zbekchaga o'tish", and somebody who
# set the wrong language needs /language to be legible whatever the menu is
# currently in. They are the way back, so they are written for everyone.
#
# The operator's scoped menu stays untagged English. All admin output in this
# family is English by policy, and the operator is the one reader whose language
# is not in question.
#
# `commands` with each description swapped for its `language` one, from
# i18n.COMMAND_MENU (or i18n.GROUP_COMMAND_MENU for the group-chat menu).
#
# Falls back per command, not per menu: an untranslated entry keeps its
# English text and the rest of the list is still translated.
def _menu_in(commands, language: str, table_name: str = "COMMAND_MENU"):
    table = getattr(i18n, table_name, {}).get(language) or {}
    return [BotCommand(c.command, table.get(c.command) or c.description)
            for c in commands]


MENU_SIGNATURE_KEY = "_menu_sig"
_MENU: dict = {}


# ---- A menu in the language somebody chose ----
# Telegram picks which of the per-language menus to show from the language
# the person's Telegram APP is set to, not from anything a bot knows. So /uz
# changed every message this bot sends and left the menu in English for
# anybody whose phone is in English or Russian -- which in Uzbekistan is most
# people who would choose Uzbek. A menu set for one chat (BotCommandScopeChat)
# outranks every language list, so choosing a language now sets one.
#
# The catch with a per-chat menu is that it is frozen when it is set: a
# command added in a later version would never reach it. Each person's
# user_data remembers a signature of the menu they were given, and
# track_activity compares it with what they would be given now, and sets it
# again when the two differ. One call per person per change, made the next
# time they use the bot rather than all at once at startup.
#
# The menu this person should have, or None before publish_commands has
# said what the menus are.
def _menu_for(user_id: int, lang: "str | None"):
    public = _MENU.get("public")
    if public is None:
        return None
    commands = list(public) if lang in (None, "en") else _menu_in(public, lang)
    if user_id in _MENU.get("admin_ids", ()) and not in_user_view(user_id):
        commands = list(commands) + list(_MENU.get("admin_only", ()))
    return commands


def _menu_signature(commands) -> str:
    text = "\n".join(f"{c.command}\t{c.description}" for c in commands)
    return format(zlib.crc32(text.encode("utf-8")), "08x")


# Give one person's chat the menu in their language. Never raises: a
# menu is cosmetic, and a failure here must not cost anybody the language
# change they asked for.
async def refresh_chat_menu(context, user_id: int, lang: "str | None") -> None:
    commands = _menu_for(user_id, lang)
    if not commands:
        return
    try:
        await context.bot.set_my_commands(commands, scope=BotCommandScopeChat(chat_id=user_id))
    except Exception:
        logging.getLogger(__name__).debug("Could not set the chat menu for %s", user_id, exc_info=True)
        return
    context.user_data[MENU_SIGNATURE_KEY] = _menu_signature(commands)


# Scopes this code never writes (except all-group-chats, for a bot that passes
# publish_commands a group menu). Telegram resolves a chat's menu by scope
# precedence -- a chat's own, then all-private-chats, then the default -- so
# a menu left in one of these by anything else outranks the default the code
# does write, and reading the default says everything is fine. That is what
# kept StickerBot's commands on TestBot's token long after it ran ConvertBot's
# code. They are cleared on every start, so the code is the only authority.
_UNOWNED_SCOPES = (
    BotCommandScopeAllPrivateChats, BotCommandScopeAllGroupChats, BotCommandScopeAllChatAdministrators,
)


# The default menu for everyone, in every language; the scopes the code
# does not own, cleared; and the operator's chat, in the operator's language.
# `group`, for a bot that works in group chats (2.2.0: Sticker and
# DownloaderBot), is the menu every group chat gets instead of being cleared.
async def publish_commands(application, public, admin_only=(), admin_ids=(), group=()) -> None:
    logger = logging.getLogger(__name__)
    public = list(public)
    _MENU.update(public=public, admin_only=list(admin_only), admin_ids=set(admin_ids))
    await _start_user_view(application)

    # None first: the untagged list is what a client in a fourth language
    # gets, so it goes up even if every tagged one fails after it.
    for language in (None,) + tuple(i18n.SUPPORTED_LANGUAGES):
        try:
            await application.bot.set_my_commands(
                public if language in (None, "en") else _menu_in(public, language),
                language_code=language,
            )
        except Exception:
            logger.warning("Could not publish the %s command menu.",
                           language or "default", exc_info=True)

    group = list(group)
    for scope in _UNOWNED_SCOPES:
        for language in (None,) + tuple(i18n.SUPPORTED_LANGUAGES):
            try:
                if group and scope is BotCommandScopeAllGroupChats:
                    await application.bot.set_my_commands(
                        group if language in (None, "en") else _menu_in(group, language, "GROUP_COMMAND_MENU"),
                        scope=scope(), language_code=language)
                    continue
                await application.bot.delete_my_commands(scope=scope(), language_code=language)
            except Exception:
                logger.debug("Could not clear the %s menu (%s).", scope.__name__,
                             language or "untagged", exc_info=True)

    if not admin_only:
        return
    for admin_id in sorted(admin_ids):
        lang = None
        try:
            lang = await asyncio.to_thread(db.get_user_language, admin_id)
        except Exception:
            logger.debug("Could not read the language of admin %s", admin_id, exc_info=True)
        try:
            await application.bot.set_my_commands(
                _menu_for(admin_id, lang),
                scope=BotCommandScopeChat(chat_id=admin_id),
            )
        except Exception:
            logger.warning("Could not publish the operator's command menu to %s.",
                           admin_id, exc_info=True)


# ---- User view (3.1.0) ----
# Both of the operator's accounts are admins in every bot (ADMIN_ID), and an admin does not see what
# everybody else sees: the admin commands in the menu, the admin-only answers, no flood gate. In user
# view an admin's account is treated as anybody else's in the four public bots -- menu, commands,
# limits -- so either account can test as a user without leaving ADMIN_ID (asked for on 2026-12-14).
# ManagerBot, where the switch is (/userview), stays the operator's. Admin accounts stay out of the
# statistics either way.
#
# The switch is family.settings `user_view:<telegram id>` = "on". Each public bot reads it at start
# (publish_commands) and every USER_VIEW_POLL_SECONDS, and gives an account that changed its new menu
# at once; track_activity would also put the menu right on that account's next message.
USER_VIEW_PREFIX = "user_view:"
USER_VIEW_POLL_SECONDS = float(os.environ.get("USER_VIEW_POLL_SECONDS") or 20)
_USER_VIEW: set = set()
_USER_VIEW_JOB = {"started": False}


def in_user_view(user_id) -> bool:
    return user_id in _USER_VIEW


# The accounts switched to user view. Blocking; a database that cannot be read reads as nobody.
def read_user_view() -> set:
    found = set()
    for key, value in family_link.settings_with_prefix(USER_VIEW_PREFIX).items():
        tail = key[len(USER_VIEW_PREFIX):]
        if value == "on" and tail.lstrip("-").isdigit():
            found.add(int(tail))
    return found


async def _apply_user_view(application) -> None:
    now = await asyncio.to_thread(read_user_view)
    changed = (now ^ _USER_VIEW) & set(_MENU.get("admin_ids", ()))
    _USER_VIEW.clear()
    _USER_VIEW.update(now)
    for user_id in sorted(changed):
        lang = None
        try:
            lang = await asyncio.to_thread(db.get_user_language, user_id)
        except Exception:
            logging.getLogger(__name__).debug("Could not read the language of %s", user_id, exc_info=True)
        # The menu's signature goes where track_activity looks for it, if this person has state here.
        held = getattr(application, "user_data", None) or {}
        data = held.get(user_id) if hasattr(held, "get") else None
        await refresh_chat_menu(SimpleNamespace(bot=application.bot, user_data=data if data is not None else {}),
                                user_id, lang)


async def _user_view_job(context) -> None:
    try:
        await _apply_user_view(context.application)
    except Exception:
        logging.getLogger(__name__).debug("Could not read the user view switches", exc_info=True)


async def _start_user_view(application) -> None:
    try:
        _USER_VIEW.clear()
        _USER_VIEW.update(await asyncio.to_thread(read_user_view))
    except Exception:
        logging.getLogger(__name__).debug("Could not read the user view switches", exc_info=True)
    if _USER_VIEW_JOB["started"] or getattr(application, "job_queue", None) is None:
        return
    _USER_VIEW_JOB["started"] = True
    application.job_queue.run_repeating(_user_view_job, interval=USER_VIEW_POLL_SECONDS,
                                        first=USER_VIEW_POLL_SECONDS)


# ---- How a long message is laid out ----
# Telegram gives a bot four things to design with: bold, a monospace run, an
# expandable blockquote, and blank lines. That is the whole palette, and it is
# enough -- what it is not is automatic, and until this existed every screen in
# the family was one undifferentiated column of sentences. /privacy was the
# worst of them at about two thousand characters, which on a phone is four
# thumb-flicks of unbroken grey.
#
# The rules, such as they are:
#
# A title line, once, at the top: the subject in bold, with the emoji that
# the string already carries. Telegram has no heading levels -- there is
# bold and there is not-bold -- so the title and the section headings use
# the same helper and are told apart by position.
# Section headings in bold, with a blank line above and none below.
# Anything longer than a short paragraph goes in an expandable blockquote,
# so the shape of the message is visible without scrolling and the detail is
# one tap away.
# Commands in a monospace run, so /deletemydata reads as a thing to type
# rather than as a word in a sentence.
#
# EVERYTHING INTERPOLATED IS ESCAPED. The text these wrap comes from i18n.py
# and is written by whoever translated it; a stray "<" in a Russian string
# would otherwise take the whole message down with "can't parse entities", and
# the failure lands on the user as silence rather than as a log line.
#
# A link in a notice should not drag a preview card in behind it: the card
# for a GitHub page is a screenful of nothing under a document that is already
# long. Same call downloader_bot/bot.py makes.
NO_PREVIEW = LinkPreviewOptions(is_disabled=True)


# The three characters Telegram's HTML parser cares about.
def esc(text: str) -> str:
    return (str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))


def heading(text: str) -> str:
    return f"<b>{esc(text)}</b>"


# Two touches that give a translated string structure without the translator
# having had to think about markup, and without this file having to know which
# language it is looking at.
_COMMAND_RE = re.compile(r"(?<![\w/])(/[a-z][a-z0-9_]{1,30})\b")


# Escaped, with every /command in it set as a command.
#
# A slash-word is a thing to type, and it reads as one when it is in a
# monospace run and as an ordinary word when it is not -- which matters most
# in the sentence that offers /deletemydata, since that is the one somebody
# is scanning for.
def body(text: str) -> str:
    return _COMMAND_RE.sub(r"<code>\1</code>", esc(text))


# `Money: it is voluntary` with the lead-in in bold.
#
# Several strings already open with a short label and a colon, in all three
# languages, because that is how somebody writes a paragraph that answers a
# question. Bolding it costs nothing and gives a wall of paragraphs the
# headings it already implies. A string with no such opening is returned as
# it is, which is most of them.
def lead_in(text: str, limit: int = 28) -> str:
    label, colon, rest = text.partition(":")
    if not colon or "\n" in label or len(label) > limit:
        return body(text)
    return f"<b>{esc(label)}:</b>{body(rest)}"


# A blockquote that shows a few lines and opens on a tap.
#
# Bot API 7.2 and later. An older client -- or an older self-hosted Bot API
# server -- renders it as an ordinary blockquote, which is a worse but
# perfectly readable version of the same thing, so there is nothing to
# detect and nothing to fall back to.
def collapsed(text: str) -> str:
    return f"<blockquote expandable>{body(text)}</blockquote>"


# A blockquote that is always open. For a few lines, not for many.
def quoted(text: str) -> str:
    return f"<blockquote>{body(text)}</blockquote>"


# The blocks that are not empty, one blank line between each.
def joined(*blocks) -> str:
    return "\n\n".join(block for block in blocks if block)


# The one thing that can still go wrong is a Bot API server too old to know
# what an expandable blockquote is, which answers 400 rather than degrading.
# That is a self-hosted-server setup (LOCAL_BOT_API_URL) and nobody's fault,
# but the user should not pay for it with silence: the same text goes out
# again with every tag removed. Worth the eight lines -- a bot that cannot
# answer /privacy is worse than a bot that answers it in plain text.
_TAG_RE = re.compile(r"<[^>]+>")


def _plain(text: str) -> str:
    return (_TAG_RE.sub("", text).replace("&lt;", "<")
            .replace("&gt;", ">").replace("&amp;", "&"))


async def reply_formatted(message, text: str, **kwargs):
    try:
        return await message.reply_text(
            text, parse_mode=ParseMode.HTML, link_preview_options=NO_PREVIEW, **kwargs
        )
    except BadRequest as exc:
        if "parse" not in str(exc).lower() and "entit" not in str(exc).lower():
            raise
        logging.getLogger(__name__).warning(
            "This Telegram server would not parse the formatting (%s); sending plain.", exc
        )
        return await message.reply_text(
            _plain(text), link_preview_options=NO_PREVIEW, **kwargs
        )


# ---- /privacy, /terms, /deletemydata -- what is held, and getting rid of it ----
# A Telegram bot has no cookie banner, no tracking pixel and no third-party
# embeds, so most of a website's compliance checklist does not apply to one.
# What does apply is the part underneath: a bot holds personal data from the
# first message, because a numeric Telegram user id is the only thing it can
# address a person by, and it cannot ask permission before receiving one.
#
# Telegram asks every bot for a privacy policy and gives BotFather a field to
# put the link in, so there has to be something to link to. Three commands
# rather than one document nobody opens:
#
# /privacy       what this bot keeps, who else sees it, how long it stays
# /terms         what the bot may be used for, and where the money stands
# /deletemydata  the erase button that makes the other two mean something
#
# A policy is worth what it can be held to, which is why the third command
# exists. Without it the first two describe a filing cabinet nobody can open.
#
# The wording is per-bot on purpose. StickerBot keeps sticker packs, AnonBot
# keeps who is talking to whom, DownloaderBot hands a link to somebody else's
# server -- a policy describing "the bot" in the abstract describes none of
# them truthfully. So this file owns the shape and the handlers, and each
# bot's i18n.py owns two keys: "privacy_stored", the list of what it actually
# keeps, and "privacy_others", whoever outside the family it has to talk to.
# The long forms live in PRIVACY.md and TERMS.md in each bot's folder.
#
# Who is running this copy, and how to reach them. A privacy notice that
# cannot name someone to complain to is a notice about nobody. Left blank the
# commands still work and omit the line, which is the honest result for a
# local test instance -- better than printing an address that goes nowhere.
# The operator's contact, as the default rather than only an environment
# variable: an unset variable on one Railway service used to mean that bot's
# /privacy named nobody. A deployment run by somebody else sets its own.
OPERATOR_CONTACT = (os.environ.get("OPERATOR_CONTACT") or "mukhtorovmurodbek@gmail.com").strip()
# Where the long forms were published, if they were. PRIVACY.md and TERMS.md
# sit in each bot's folder, and pushed to MumuBots they have a URL; this is
# where that URL goes, and it is also what BotFather wants.
PRIVACY_URL = os.environ.get("PRIVACY_URL", "").strip()
TERMS_URL = os.environ.get("TERMS_URL", "").strip()


# The two optional trailing lines, each dropped when unconfigured.
#
# The URL is the one thing here that is not escaped and must not be: it goes
# inside an anchor so that it is tappable, and the label is the address
# itself, because a privacy notice is the wrong place to hide where a link
# goes behind a word.
def _policy_footer(lang: str, url: str) -> str:
    lines = []
    if url:
        label = esc(url)
        lines.append(body(i18n.t(lang, "policy_full_text", url="\x00"))
                     .replace("\x00", f'<a href="{label}">{label}</a>'))
    if OPERATOR_CONTACT:
        lines.append(body(i18n.t(lang, "policy_contact", contact=OPERATOR_CONTACT)))
    return "\n".join(lines)


# The notice, laid out so its shape is visible without scrolling.
#
# The two long blocks -- the list of what is kept, and the retention
# paragraphs -- are the ones that go behind a tap. What stays on screen is
# every heading, who else sees it, and the line offering /deletemydata,
# which is what somebody opening /privacy is usually looking for.
def privacy_text(lang: str) -> str:
    return joined(
        heading(i18n.t(lang, "privacy_heading")),
        heading(i18n.t(lang, "privacy_kept_heading")) + "\n"
        + collapsed(i18n.t(lang, "privacy_stored")),
        heading(i18n.t(lang, "privacy_problems_heading")) + "\n"
        + collapsed(i18n.t(lang, "privacy_problems")),
        heading(i18n.t(lang, "privacy_feedback_heading")) + "\n"
        + body(i18n.t(lang, "privacy_feedback")),
        heading(i18n.t(lang, "privacy_seen_by_heading")) + "\n"
        + body(i18n.t(lang, "privacy_seen_by")) + "\n"
        + body(i18n.t(lang, "privacy_others")),
        heading(i18n.t(lang, "privacy_kept_for_heading")) + "\n"
        + collapsed(i18n.t(lang, "privacy_kept_for")),
        lead_in(i18n.t(lang, "privacy_your_choices")),
        _policy_footer(lang, PRIVACY_URL),
    )


# Four paragraphs, three of which already open with their own label and a
# colon -- in all three languages, because that is how the sentences were
# written. lead_in() promotes those to headings; the one without is left as
# a paragraph, which is what it is.
def terms_text(lang: str) -> str:
    return joined(
        heading(i18n.t(lang, "terms_heading")),
        body(i18n.t(lang, "terms_use")),
        lead_in(i18n.t(lang, "terms_specific")),
        lead_in(i18n.t(lang, "terms_money")),
        lead_in(i18n.t(lang, "terms_no_warranty")),
        _policy_footer(lang, TERMS_URL),
    )


async def privacy_command(update, context) -> None:
    lang = await i18n.get_lang(update.effective_user.id, context)
    await reply_formatted(update.message, privacy_text(lang))


async def terms_command(update, context) -> None:
    lang = await i18n.get_lang(update.effective_user.id, context)
    await reply_formatted(update.message, terms_text(lang))


# ---- erasure ----
# Two taps rather than one, because there is no undo and on a phone keyboard
# the command is a slip away from /donate. The confirmation spells out what
# goes and what does not, per bot: erasing a StickerBot user forgets their
# packs without deleting the packs themselves, which live on Telegram's
# servers and not here, and erasing an AnonBot inbox holder breaks every copy
# of their link that anybody has posted. Both are the right thing to do when
# asked and the wrong thing to find out about afterwards.
ERASE_PREFIX = "erasedata:"


def erase_keyboard(lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[
        InlineKeyboardButton(i18n.t(lang, "delete_data_button_yes"), callback_data=ERASE_PREFIX + "yes"),
        InlineKeyboardButton(i18n.t(lang, "delete_data_button_no"), callback_data=ERASE_PREFIX + "no"),
    ]])


# /paysupport -- required of every bot that takes Telegram Stars.
#
# Telegram's rules for digital goods say a bot must answer /paysupport and
# handle payment problems itself. Payments were decided to be final, so
# this says that first, and then how a payment that went wrong -- charged
# with no credit to show for it -- reaches somebody who can put it right,
# which here means with credit rather than with Stars.
async def paysupport_command(update, context) -> None:
    user = update.effective_user
    lang = await i18n.get_lang(user.id, context)
    await update.message.reply_text(i18n.t(
        lang, "paysupport_text", contact=OPERATOR_CONTACT or "@BotFather", user_id=user.id))


# Returns None on purpose. StickerBot registers this as one of its
# ConversationHandler's entry points -- same reasoning as the language
# switches there -- and an entry point returning None leaves the state
# machine exactly where it was, which is what asking a question should do.
# Only the answer below moves anything.
async def delete_my_data_command(update, context):
    lang = await i18n.get_lang(update.effective_user.id, context)
    # The consequences stay on screen rather than going behind a tap. This is
    # the one message in the family where the detail is the point: it is what
    # somebody needs to have read before they press a button that has no undo.
    await reply_formatted(
        update.message,
        joined(heading(i18n.t(lang, "delete_data_confirm")),
               body(i18n.t(lang, "delete_data_consequences"))),
        reply_markup=erase_keyboard(lang),
    )


# Every edit goes through live_message.edit_in_place rather than
# query.edit_message_text, for the two reasons that helper exists. It never
# raises -- and this one really can be asked to write the same text twice,
# by somebody who taps a second, older confirmation after the first erase
# already reported nothing to erase -- and it moves the message down to the
# bottom if the person has said something since.
#
# Returns ConversationHandler.END after an erase, which StickerBot's entry
# points honour. Without it the state machine would sit in EDITING pointing
# at a pack this bot has just forgotten, and the next sticker would raise
# KeyError('owner_id') and page the operator about a crash that was really
# somebody exercising their right to be forgotten.
async def delete_my_data_chosen(update, context):
    query = update.callback_query
    await query.answer()
    lang = await i18n.get_lang(update.effective_user.id, context)
    if query.data != ERASE_PREFIX + "yes":
        await live_message.edit_in_place(
            query.message, context.bot, body(i18n.t(lang, "delete_data_kept")), parse_mode=ParseMode.HTML
        )
        return None

    user_id = update.effective_user.id
    # The two erasures are reported on separately, and deliberately not in
    # one try. db.erase_user is a single transaction over this bot's own
    # tables: it either happened or it did not, and that is what the person
    # is being told about. lifecycle.forget_user clears a cache of work in
    # progress that expires by itself within the day, so failing it does not
    # make the answer above it untrue -- and saying "couldn't erase that"
    # after the data is already gone is the one answer this command must
    # never give.
    #
    # First, though: the tap that led here was buffered as activity,
    # and the next flush would write a fresh row for the person straight back
    # (a settings row, an activity row) after the erase. Note_erased drops
    # them from the buffer and makes the flush skip them for a while; it also
    # waits out a flush already in flight, so none lands after the erase.
    try:
        await asyncio.to_thread(note_erased, user_id)
    except Exception:
        logging.getLogger(__name__).exception("Could not keep an erased user out of the activity flush")
    try:
        rows = await asyncio.to_thread(db.erase_user, user_id)
    except Exception:
        logging.getLogger(__name__).exception("Erasing a user's data failed")
        await live_message.edit_in_place(
            query.message, context.bot, body(i18n.t(lang, "delete_data_failed")), parse_mode=ParseMode.HTML
        )
        return None
    # A note that they asked, so that a reserve copy taken before now, if one
    # is ever restored, erases them again (reserve.py). It logs its own failure.
    await asyncio.to_thread(reserve.note_erasure, user_id)
    try:
        rows += await asyncio.to_thread(lifecycle.forget_user, user_id)
    except Exception:
        logging.getLogger(__name__).exception(
            "Cleared a user's data but could not clear their saved state"
        )
    # The family table, which is not this bot's own and so is not in
    # db.erase_user. Only the part that is about them: a problem they reported
    # still counts as a problem afterwards, it just no longer says who hit it.
    # Reported on separately for the same reason as the line above -- failing
    # it does not make "the data is gone" untrue of the tables that did.
    try:
        rows += await asyncio.to_thread(family_link.forget_problem_reporter, user_id)
    except Exception:
        logging.getLogger(__name__).exception(
            "Cleared a user's data but could not take them off their problem reports"
        )

    # Rendered before the cache is dropped, because the chosen language is
    # part of what is being erased.
    done = body(i18n.t(lang, "delete_data_done", rows=rows))
    # Whatever the process still holds in memory, so the persistence flush a
    # minute later does not write a fresh row straight back out again.
    try:
        context.application.drop_user_data(user_id)
    except Exception:
        logging.getLogger(__name__).debug("Nothing cached to drop for the erased user")
    await live_message.edit_in_place(
        query.message, context.bot, done, parse_mode=ParseMode.HTML
    )
    return ConversationHandler.END


# ---- /cancel -- getting out of whatever the bot is waiting for ----
# Every bot has at least one state where it has asked a question and is now
# sitting there waiting for the answer, and until this existed there was no
# single way out of them.
#
# /cancel asks before it does anything. A bot juggling a pack, a conversion
# and a donation prompt at once had one /cancel that stopped all three, and
# no way to say which one was meant -- so the command that exists to undo a mistake was itself the mistake, when the wish was to abandon the pack
# and keep the conversion. It now offers one button per waiting thing, plus
# "everything" when there is more than one and "keep going" always. Nothing
# is stopped until a button is tapped.
#
# The exception, and it is the common case, is having nothing to cancel:
# with no pending state there is nothing to ask about, so /cancel answers
# straight away exactly as it always did.
#
# Each bot builds its own /cancel out of the pieces below: cancel_items()
# for the states this file owns, cancel_question() and the *_choice helpers
# for the asking, release_force_reply() for Telegram's client-side reply
# lock, and build_cancel_text() so all of them report back in the same
# shape. Reporting *what* was stopped is the point, not decoration.
#
# Where the id of the last ForceReply prompt this bot sent is parked.
FORCE_REPLY_KEY = "force_reply_msg_id"


# Call right after sending anything carrying a ForceReply, so /cancel
# can delete it again. Cheap, and the entry is dropped by the handler that
# consumes the reply or by release_force_reply(), whichever comes first.
def remember_force_reply(context, message) -> None:
    context.user_data[FORCE_REPLY_KEY] = message.message_id


# Let go of a forced reply.
#
# ForceReply lives on the *client*, not on the server: once a bot sends a
# message carrying one, that user's reply box stays pinned to that message
# until they answer it or it stops existing. Nothing about restarting the
# bot, or even the database, releases it -- which is how a "how many Stars?" donation prompt can still be demanding an answer two
# days and several redeployments later. Deleting the prompt is the only
# lever a bot actually has.
#
# Two ways to find it, because the first stops working the moment the
# process restarts and takes user_data with it:
#   1. the id remember_force_reply() stored when it was sent, and
#   2. the message this /cancel is itself a reply to -- which is exactly
#      what it will be, since a forced reply box is what the user was
#      looking at when they typed it.
#
# stored_only turns (2) off, for the button path: there, the message being
# "replied to" is the bot's own "which one?" question, whose reply target
# is the user's /cancel. Deleting that would be deleting the wrong message
# entirely -- theirs. ask_cancel_choice stores the id under (1) before the
# question goes out, so nothing is lost by ignoring (2) here.
#
# Best-effort throughout. Telegram only lets a bot delete messages under
# 48 hours old, so an old enough prompt cannot be removed at all; that is
# what the ReplyKeyboardRemove in build_cancel_text()'s caller is for, as
# it clears the reply lock client-side regardless of the prompt's age.
async def release_force_reply(update, context, stored_only: bool = False) -> bool:
    chat = update.effective_chat
    if chat is None:
        return False
    ids = []
    stored = context.user_data.pop(FORCE_REPLY_KEY, None)
    if stored:
        ids.append(stored)
    replied_to = None if stored_only else getattr(update.effective_message, "reply_to_message", None)
    if replied_to is not None and replied_to.message_id not in ids:
        ids.append(replied_to.message_id)
    released = False
    for message_id in ids:
        try:
            await context.bot.delete_message(chat_id=chat.id, message_id=message_id)
            released = True
        except Exception:
            # Already gone, too old to delete, or never this bot's. None of those
            # are worth failing a /cancel over.
            logging.getLogger(__name__).debug(
                "Could not delete force-reply prompt %s", message_id, exc_info=True
            )
    return released


# user_data.clear(), minus the one key /cancel is not finished with.
#
# A bot whose /cancel wipes user_data has to do it *before*
# release_force_reply() gets a chance to read the prompt id out of it,
# which quietly cost StickerBot the ability to take its own donation
# prompt back down. Keeping the key here rather than making every caller
# remember the ordering is the version that stays correct.
#
# _last_seen stays too: it says the person is here, and both the soft stop's
# count (lifecycle.usage_here) and the idle prune (_prune_user_data) read it.
def reset_user_state(context, keep: dict | None = None) -> None:
    preserved = {k: context.user_data[k] for k in (FORCE_REPLY_KEY, "_last_seen") if k in context.user_data}
    context.user_data.clear()
    context.user_data.update(preserved)
    if keep:
        context.user_data.update(keep)


# What /cancel offers, one per thing the bot is waiting on:
#   key    -- goes in the button's callback_data, and comes back to the bot
#   label  -- how the "Cancelled:" report names it, a full phrase
#   button -- how the button names it, short enough to read on a phone
CancelItem = namedtuple("CancelItem", "key label button")

CANCEL_PICK_PREFIX = "cancelpick:"
CANCEL_PICK_ALL = "all"
CANCEL_PICK_NONE = "none"


# The waiting-on-the-user states that live in this file, for the calling
# bot to offer alongside its own. Reads state; changes none of it -- that
# is cancel_shared_item's job, once the user has actually chosen.
def cancel_items(context, lang: str) -> list[CancelItem]:
    items = []
    if context.user_data.get("donate_custom_currency"):
        items.append(CancelItem("donation",
                                i18n.t(lang, "cancel_item_donation"),
                                i18n.t(lang, "cancel_button_donation")))
    if context.user_data.get(FEEDBACK_PROMPT_KEY):
        items.append(CancelItem("feedback",
                                i18n.t(lang, "cancel_item_feedback"),
                                i18n.t(lang, "cancel_button_feedback")))
    return items


# Stop one of this file's states by key. Returns how to report it, or
# None if that key is not this file's or was not pending after all.
def cancel_shared_item(context, lang: str, key: str) -> str | None:
    if key == "donation" and context.user_data.pop("donate_custom_currency", None):
        return i18n.t(lang, "cancel_item_donation")
    if key == "feedback" and context.user_data.pop(FEEDBACK_PROMPT_KEY, None):
        return i18n.t(lang, "cancel_item_feedback")
    return None


# The "which one?" message: what is pending, and a button each.
#
# One button per row rather than a grid -- these are full phrases, not
# yes/no, and a two-column layout truncates them on a phone. "Everything"
# only appears when there is more than one thing it could mean, and "keep
# going" always does, because opening this menu must not be a one-way
# door: /cancel is what people reach for when they are already unsure.
def cancel_question(lang: str, items: list[CancelItem]):
    text = i18n.t(lang, "cancel_ask") + "\n" + "\n".join(
        f"\u2022 {item.label}" for item in items
    )
    rows = [[InlineKeyboardButton(item.button, callback_data=CANCEL_PICK_PREFIX + item.key)]
            for item in items]
    if len(items) > 1:
        rows.append([InlineKeyboardButton(i18n.t(lang, "cancel_button_all"),
                                          callback_data=CANCEL_PICK_PREFIX + CANCEL_PICK_ALL)])
    rows.append([InlineKeyboardButton(i18n.t(lang, "cancel_button_none"),
                                      callback_data=CANCEL_PICK_PREFIX + CANCEL_PICK_NONE)])
    return text, InlineKeyboardMarkup(rows)


# Put the question on screen. False means there was nothing to ask
# about, and the caller should answer the old way -- see finish_cancel.
#
# Remembers what /cancel was a reply to, because the answer arrives as a
# button tap on a different message and release_force_reply would have no
# way to find the prompt otherwise.
async def ask_cancel_choice(update, context, items: list[CancelItem], lang: str) -> bool:
    if not items:
        return False
    replied_to = getattr(update.effective_message, "reply_to_message", None)
    if replied_to is not None and FORCE_REPLY_KEY not in context.user_data:
        context.user_data[FORCE_REPLY_KEY] = replied_to.message_id
    text, keyboard = cancel_question(lang, items)
    await update.effective_message.reply_text(text, reply_markup=keyboard)
    return True


# The key behind the tapped button -- an item's own, or "all"/"none".
def cancel_choice_key(update) -> str:
    return update.callback_query.data.split(":", 1)[1]


def build_cancel_text(lang: str, stopped: list[str]) -> str:
    if not stopped:
        return i18n.t(lang, "cancel_nothing")
    return i18n.t(lang, "cancel_header") + "\n" + "\n".join(f"\u2022 {item}" for item in stopped)


# The last two steps of every bot's /cancel: release the reply lock and
# say what was stopped. ReplyKeyboardRemove is what actually unpins the
# reply box on the client when the prompt itself was too old to delete.
# `keyboard` goes up instead of the removal where a bot keeps a reply
# keyboard of its own (StickerBot's pack buttons, which a bare removal took
# away).
#
# `stored_only` turns off release_force_reply's second route -- "delete
# whatever this /cancel is a reply to" -- for bots where that guess is
# expensive to get wrong. It is a good guess when every message a bot sends
# is a menu or a status line, and a bad one when its messages are the
# product: AnonBot's are somebody's conversation, and `/cancel` sent as a
# reply to one used to delete it and report a prompt that never existed.
#
# The default is unchanged for the three bots whose messages are menus.
# They are not entirely safe from it either -- a `/cancel` replying to a
# converted file or a finished download deletes that too -- but the fix
# there is a judgement about those bots, not a side effect of this one.
async def finish_cancel(update, context, lang: str, stopped: list[str],
                        stored_only: bool = False, keyboard=None) -> None:
    released = await release_force_reply(update, context, stored_only=stored_only)
    # A prompt that could still be deleted, but nothing in memory to go with it, is
    # the signature of one that outlived the process that sent it: user_data
    # does not survive a restart, but Telegram's reply lock does. Saying
    # "nothing to cancel" while visibly deleting the thing that was pestering
    # them is the one answer that would make no sense here.
    if released and not stopped:
        stopped = [i18n.t(lang, "cancel_item_stale_prompt")]
    message = update.effective_message
    if message is None:
        return
    await message.reply_text(
        build_cancel_text(lang, stopped),
        reply_markup=keyboard or ReplyKeyboardRemove(),
    )


# finish_cancel's twin for the button path.
#
# The question message becomes the report, which is both tidier than a
# reply underneath it and the only way to make sure a set of buttons that
# has already been acted on cannot be tapped a second time.
#
# An edit cannot carry ReplyKeyboardRemove, so the client-side reply lock
# gets its own one-line message -- but only in the case that actually
# needs it: a prompt that was known about and could not be deleted, which means it is
# over Telegram's 48-hour deletion limit and still pinning the reply box.
# A prompt old enough for that has almost always outlived the process that
# sent it, in which case nothing is pending, nothing was asked, and this
# path was never reached at all.
async def finish_cancel_choice(update, context, lang: str, stopped: list[str], keyboard=None) -> None:
    query = update.callback_query
    had_prompt = FORCE_REPLY_KEY in context.user_data
    released = await release_force_reply(update, context, stored_only=True)
    if released and not stopped:
        stopped = [i18n.t(lang, "cancel_item_stale_prompt")]
    text = build_cancel_text(lang, stopped)
    # Through live_message rather than edit_text: if the user has typed
    # anything since tapping, this report belongs at the bottom of the chat
    # with their message, not rewritten above it. It handles the send itself,
    # and never raises, so there is no fallback left to write here.
    await live_message.edit_in_place(query.message, context.bot, text)
    if had_prompt and not released:
        await context.bot.send_message(
            chat_id=update.effective_chat.id,
            text=i18n.t(lang, "cancel_reply_box_freed"),
            reply_markup=keyboard or ReplyKeyboardRemove(),
        )


# "Keep going" -- the way back out of the question, having changed
# nothing. The menu is replaced rather than left sitting there with live
# buttons under an answer that has already been given.
async def keep_going(update, context, lang: str) -> None:
    await live_message.edit_in_place(
        update.callback_query.message, context.bot, i18n.t(lang, "cancel_kept")
    )


FEEDBACK_PROMPT_KEY = "feedback_prompt"
FEEDBACK_PER_DAY = int(os.environ.get("FEEDBACK_PER_DAY", "5"))
# ---- /feedback ----
# A way to write to whoever runs the bots, about anything. 2026-10-03: a command for user feedback, where people can send a message with a suggestion or a report about anything.
#
# What is kept is the words and nothing about who wrote them: the bot, the
# language and the time (family_link.save_feedback). ManagerBot delivers it to
# the operator, each one as it arrives or all of them in the nightly report -- the operator's switch, in ManagerBot's /feedback.
#
# It is one-way, and says so wherever it is mentioned -- the question, the
# thank-you, /help, /privacy. Offered a way to reply, the decision was not to: feedback goes one way only -- the text, copied and sent by the bots -- and is said to be read-only wherever it is mentioned.
#
# Two ways to send it: `/feedback <text>` in one go, or `/feedback` alone,
# which asks with a ForceReply. The answer is taken only when it is a reply to
# that question, and that rule matters most in AnonBot, where nearly every
# message is a reply: an inbox holder who taps /feedback and then answers a guest
# before writing anything must have the answer reach the guest, not the
# person who runs the bots.
#
# Telegram's own ceiling on a message, which an answer cannot pass anyway; a
# `/feedback <text>` typed in one go is held to the same.
FEEDBACK_MAX_CHARS = 4096
_COMMAND_WORD = re.compile(r"^/\S*\s*")

# user id -> monotonic times of what they sent in the last day. In memory, for
# the reason the flood gate is: one process polls for the bot, and a
# redeploy forgetting the count costs at most one more day's allowance.
_feedback_sent: "OrderedDict[int, deque]" = OrderedDict()


# Whether this person may send another one today.
def _feedback_room(user_id: int) -> bool:
    if FEEDBACK_PER_DAY <= 0:
        return True
    window = _feedback_sent.get(user_id)
    if not window:
        return True
    now = time.monotonic()
    while window and now - window[0] > 86400:
        window.popleft()
    return len(window) < FEEDBACK_PER_DAY


def _feedback_used(user_id: int) -> None:
    window = _feedback_sent.setdefault(user_id, deque())
    _feedback_sent.move_to_end(user_id)
    window.append(time.monotonic())
    _flood_trim(_feedback_sent)


async def _ask_for_feedback(message, context, lang: str, key: str = "feedback_ask") -> None:
    prompt = await message.reply_text(
        i18n.t(lang, key),
        reply_markup=ForceReply(selective=True,
                                input_field_placeholder=i18n.t(lang, "feedback_placeholder")),
    )
    context.user_data[FEEDBACK_PROMPT_KEY] = prompt.message_id
    remember_force_reply(context, prompt)


# Keep it for the operator and say so -- or say exactly why not.
async def _take_feedback(update, context, lang: str, text: str) -> None:
    message = update.effective_message
    user_id = update.effective_user.id
    if not _feedback_room(user_id):
        await message.reply_text(i18n.t(lang, "feedback_limit", per_day=FEEDBACK_PER_DAY))
        return
    try:
        await asyncio.to_thread(family_link.save_feedback, lang, text[:FEEDBACK_MAX_CHARS])
    except Exception:
        logging.getLogger(__name__).warning("Could not keep a piece of feedback", exc_info=True)
        await message.reply_text(i18n.t(lang, "feedback_failed"))
        return
    _feedback_used(user_id)
    await message.reply_text(i18n.t(lang, "feedback_thanks"))


# /feedback [text] -- send it now, or be asked for it.
async def feedback_command(update, context) -> None:
    message = update.effective_message
    lang = await i18n.get_lang(update.effective_user.id, context)
    # The message's own text rather than context.args, which splits on
    # whitespace and would flatten a paragraph into one line.
    text = _COMMAND_WORD.sub("", message.text or "", count=1).strip()
    if text:
        await _take_feedback(update, context, lang, text)
        return
    await _ask_for_feedback(message, context, lang)


def _answers_feedback_prompt(update, context) -> bool:
    prompt = context.user_data.get(FEEDBACK_PROMPT_KEY)
    replied = getattr(update.effective_message, "reply_to_message", None)
    return bool(prompt) and replied is not None and replied.message_id == prompt


# Register in a group before the bot's own message handling, with
# `(filters.TEXT | filters.REPLY) & ~filters.COMMAND` -- see track_activity
# for why it needs a group of its own. It takes the two things this file
# asks somebody to type: the answer /feedback asked for, and a custom
# donation amount. One handler for both, because python-telegram-bot runs
# one handler per group and both would match the same message.
#
# A no-op for anything else, which then reaches the bot as usual. When it
# takes a message it stops it there (ApplicationHandlerStop), so feedback is
# never also relayed, converted or downloaded.
async def awaited_text_received(update, context) -> None:
    message = update.effective_message
    if message is None:
        return
    if _answers_feedback_prompt(update, context):
        context.user_data.pop(FEEDBACK_PROMPT_KEY, None)
        context.user_data.pop(FORCE_REPLY_KEY, None)
        lang = await i18n.get_lang(update.effective_user.id, context)
        text = (message.text or "").strip()
        if text:
            await _take_feedback(update, context, lang, text)
        else:
            # A photo or a voice note sent as the answer. The words are the
            # whole of what is kept, so ask again rather than keep nothing.
            await _ask_for_feedback(message, context, lang, "feedback_text_only")
        raise ApplicationHandlerStop
    if message.text is not None:
        await donate_custom_amount_received(update, context)


# Logging, crash tracking, active-user tracking, hosting detection --
# all in support of each bot's operator-only /status command.
# Each bot's own process gets its own logs/ folder (next to its bot.py) --
# same "no shared files between bots" independence as everything else here.
# bot.log gets everything at INFO+; errors.log gets WARNING+ only, from any
# logger in the process (not just the PTB error handler below), so a stray
# warning logged deep in some helper module still ends up somewhere findable
# without needing to grep the full bot.log.
_LOG_FORMAT = "%(asctime)s %(name)s %(levelname)s %(message)s"

# In-memory only -- resets on restart, which conveniently lines up with
# "since this deployment" rather than needing its own DB table. Capped at 10
# so a crash loop can't blow up memory; the running _error_count below still
# reflects the true total even once older entries fall off the deque.
_recent_errors: deque[tuple[str, str]] = deque(maxlen=10)
_error_count = 0

# Set by family_link.attach() to family_link.report_event_soon, so anything
# worth waking the operator up for also reaches ManagerBot. Left as None when a
# bot runs standalone (FAMILY_BUS=off, or no shared database reachable) --
# every call site below tolerates that, and none of them may ever raise:
# the most important caller is record_error(), i.e. the crash path itself.
_event_hook = None


def set_event_hook(fn) -> None:
    global _event_hook
    _event_hook = fn


def emit_event(level: str, kind: str, message: str, details: str | None = None,
               keep: bool = False) -> None:
    if _event_hook is None:
        if keep:
            logging.getLogger(__name__).error("Not on the family bus, so this did not reach ManagerBot: %s",
                                              message)
        return
    try:
        _event_hook(level, kind, message, details, keep=keep)
    except Exception:
        logging.getLogger(__name__).warning("Family event hook failed", exc_info=True)


async def tell_owner_directly(bot, text: str) -> bool:
    if not REPORTS_TO or bot is None:
        return False
    try:
        await bot.send_message(chat_id=REPORTS_TO, text=redact.redact(text)[:4000])
        return True
    except Exception as exc:
        logging.getLogger(__name__).warning("Could not message the operator directly (%s)", type(exc).__name__)
        return False


# Files on a laptop, stdout only in the cloud.
#
# On a host like Railway the container's filesystem is ephemeral and the
# platform's own log viewer already captures stdout, so the rotating files
# are three handlers' worth of formatting plus up to 12 MB of disk writes
# that nobody will ever read -- and disk writes are the slowest thing a
# small container does. LOG_TO_FILES=1 forces them back on anywhere;
# LOG_TO_FILES=0 forces them off locally.
def _log_to_files() -> bool:
    override = os.environ.get("LOG_TO_FILES")
    if override is not None:
        return override.strip().lower() in ("1", "true", "yes", "on")
    return not (os.environ.get("RAILWAY_ENVIRONMENT_NAME") or os.environ.get("RAILWAY_ENVIRONMENT"))


# Call once near the top of each bot's bot.py, passing __file__.
#
# Always logs to the console -- that is what `docker logs` and Railway's
# log viewer show. Adds rotating bot.log/errors.log files next to that
# file when running somewhere they will actually survive (see
# _log_to_files above).
def setup_logging(bot_file: str) -> None:
    fmt = logging.Formatter(_LOG_FORMAT)

    root = logging.getLogger()
    root.setLevel(logging.INFO)

    console = logging.StreamHandler()
    console.setFormatter(fmt)
    root.addHandler(console)

    # These three are chatty at INFO -- httpx logs a line per HTTP request,
    # which for a long-polling bot means one every few seconds, forever, for
    # no information at all. Warnings and above still come through.
    for noisy in ("httpx", "httpcore", "telegram.ext.Updater", "apscheduler"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    if not _log_to_files():
        return

    log_dir = os.path.join(os.path.dirname(os.path.abspath(bot_file)), "logs")
    os.makedirs(log_dir, exist_ok=True)

    info_file = RotatingFileHandler(
        os.path.join(log_dir, "bot.log"), maxBytes=2_000_000, backupCount=3, encoding="utf-8"
    )
    info_file.setFormatter(fmt)
    root.addHandler(info_file)

    error_file = RotatingFileHandler(
        os.path.join(log_dir, "errors.log"), maxBytes=1_000_000, backupCount=3, encoding="utf-8"
    )
    error_file.setLevel(logging.WARNING)
    error_file.setFormatter(fmt)
    root.addHandler(error_file)


TRANSIENT_NETWORK_ERRORS = (NetworkError, RetryAfter)

# ---- Transient network conditions vs. actual faults ----
# A long poll losing its connection, a read timing out, Telegram asking the bot to slow down: PTB retries all of these itself and the bot keeps working, so
# waking the operator with a traceback for each one is noise that trains anyone to ignore the channel that also carries real crashes.
#
# The catch is PTB's class hierarchy: BadRequest *subclasses* NetworkError,
# and a BadRequest is a genuine fault -- a malformed API call, a bug in the bot -- so a
# plain `isinstance(exc, NetworkError)` would swallow exactly the errors most
# worth hearing about. It has to be excluded explicitly.
#
# How many blips in a row before saying something. Reset by any update that
# arrives, since one arriving proves the connection is working again. Roughly
# a few minutes of a dead link at a 30-second poll.
NETWORK_ALERT_AFTER = int(os.environ.get("NETWORK_ALERT_AFTER", "20"))

# consecutive, since the last update actually arrived
_network_blips = 0
# since this process started
_network_blips_total = 0
_network_alerted = False


# PTB raises Telegram's HTTP 413 -- "Request Entity Too Large" -- as a plain
# NetworkError, so it matched the tuple above and was filed as a flaky
# connection. It is the opposite: permanent, and the same upload fails every
# time. That is how two successful ConvertBot conversions of a 200 MP photo
# vanished -- result converted, upload refused, error handler said "retried
# by PTB", user told nothing, credit kept. Anything whose text says the
# payload is too big is a real failure, whatever class it arrived as.
PERMANENT_NETWORK_MESSAGES = ("entity too large", "file is too big", "too big", "too large")


def is_transient_network_error(exc: BaseException) -> bool:
    if not isinstance(exc, TRANSIENT_NETWORK_ERRORS) or isinstance(exc, BadRequest):
        return False
    text = str(exc).lower()
    return not any(marker in text for marker in PERMANENT_NETWORK_MESSAGES)


# Counted and logged, never reported as a crash -- until there have been
# enough in a row to mean the connection is gone rather than flaky, which is
# worth exactly one message.
def note_network_blip(exc: BaseException) -> None:
    global _network_blips, _network_blips_total, _network_alerted
    _network_blips += 1
    _network_blips_total += 1
    logging.getLogger(__name__).warning(
        "Transient network error (%s): %s -- retried by PTB, %s in a row",
        type(exc).__name__, exc, _network_blips,
    )
    if _network_blips >= NETWORK_ALERT_AFTER and not _network_alerted:
        _network_alerted = True
        emit_event(
            "warning", "network",
            f"{_network_blips} network errors in a row -- this bot may not be "
            f"reaching Telegram. Latest: {type(exc).__name__}: {exc}",
        )


# An update arrived, so the connection works. Called from track_activity,
# which runs before every other handler.
def note_network_ok() -> None:
    global _network_blips, _network_alerted
    if _network_blips and _network_alerted:
        emit_event("info", "network", "Telegram is reachable again.")
    _network_blips = 0
    _network_alerted = False


# this many Conflicts ...
CONFLICT_ALERT_COUNT = 3
# ... inside this many seconds means a second copy
CONFLICT_ALERT_WINDOW_S = 120
# seconds with no Conflict at all before it may alert again
CONFLICT_QUIET_RESET_S = 600

# Monotonic times of the most recent Conflicts (only the last few matter), when
# the latest was, and whether this run has been reported. Per process: every
# bot is its own process in the base edition, and the combined edition loads a
# separate copy of this module per bot, the same as _network_blips above.
_conflict_times: "deque[float]" = deque(maxlen=CONFLICT_ALERT_COUNT)
_conflict_last: "float | None" = None
_conflict_alerted = False


# A Conflict from the long poll (no update behind it). Counted and logged
# as a warning, never a crash -- until CONFLICT_ALERT_COUNT of them arrive
# within CONFLICT_ALERT_WINDOW_S, which is a second copy polling the same
# token and is worth exactly one report. After that it stays quiet until
# CONFLICT_QUIET_RESET_S pass with no Conflict, then counts afresh.
#
# The log line carries numbers only: no token, and not the text of the error.
def note_conflict(exc: BaseException) -> None:
    global _conflict_last, _conflict_alerted
    now = time.monotonic()
    if _conflict_last is not None and now - _conflict_last >= CONFLICT_QUIET_RESET_S:
        _conflict_times.clear()
        _conflict_alerted = False
    _conflict_last = now
    _conflict_times.append(now)
    in_window = sum(1 for seen in _conflict_times if now - seen <= CONFLICT_ALERT_WINDOW_S)
    logging.getLogger(__name__).warning(
        "Conflict on getUpdates: %s within the last %s s (a report needs %s)",
        in_window, CONFLICT_ALERT_WINDOW_S, CONFLICT_ALERT_COUNT,
    )
    if in_window >= CONFLICT_ALERT_COUNT and not _conflict_alerted:
        _conflict_alerted = True
        message = (
            "Another copy of this bot seems to be polling with the same token: "
            f"{in_window} conflicts within {CONFLICT_ALERT_WINDOW_S} seconds"
        )
        logging.getLogger(__name__).error(message)
        report = Conflict(message)
        report.__cause__ = exc
        record_error(report)


# The crash path: counted, kept for /errors, and sent to ManagerBot as a
# "crash" event. Since 3.0.0 the event's first lines also say where in this
# code it failed and what kind of update it was (fault_context), because the
# alert shows only the last lines of the traceback, and those are usually
# inside the Telegram library ("File is too big" in production, 2026-12-12,
# said nothing of which handler had asked for the file).
def record_error(exc: BaseException, update=None) -> None:
    global _error_count
    _error_count += 1
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    _recent_errors.append((stamp, repr(exc)))
    emit_event(
        "error", "crash", f"Unhandled {type(exc).__name__}: {exc}{fault_context(exc, update)}",
        "".join(traceback.format_exception(type(exc), exc, exc.__traceback__)),
    )


CRASH, TELEGRAM_SIDE, PERSON_SIDE, HARMLESS = "crash", "telegram_side", "person_side", "harmless"

HARMLESS_MESSAGES = (
    "message is not modified", "query is too old", "query id is invalid", "message to edit not found",
    "message to delete not found", "message can't be deleted", "message can't be edited",
)
PERSON_SIDE_MESSAGES = (
    "file is too big", "bot was blocked by the user", "user is deactivated", "bot was kicked",
    "bot is not a member", "not enough rights", "have no rights to send", "need administrator rights",
    "chat_write_forbidden",
)
TOO_BIG_MESSAGE = "file is too big"

def _code_root() -> str:
    for name in ("__main__", "main"):
        path = getattr(sys.modules.get(name), "__file__", None) or ""
        if os.path.basename(path) == "main.py":
            return os.path.dirname(os.path.abspath(path))
    return os.getcwd()


# The operator, 2026-12-12, on a file over 20 MB reported as a crash: "this is
# not even a bot-side fault, this is basically user's error." What reaches the
# global error handler is sorted by whose side the fault is on:
#
# - HARMLESS: Telegram declining something that changes nothing (an edit with
#   the same text, a button answered too late, a message already gone).
#   Logged at debug, nobody is told.
# - PERSON_SIDE: the person's file is over the bot download limit, they
#   blocked the bot, or a group does not let the bot post. Logged as info, no
#   alert; a file too big is explained to the person.
# - TELEGRAM_SIDE: a network error, a timeout or a flood wait while handling
#   an update. A warning with its traceback, counted with the long poll's
#   blips (note_network_blip: a run of them still alerts), and the person is
#   asked to try again. Not a crash, but not hidden either.
# - CRASH: everything else, including any BadRequest not listed (bad
#   formatting in a text is this code's fault). As before: an incident, the
#   🔥 alert, and the person told with a report button.
#
# Handlers that catch a refusal themselves (StickerBot's ST-TOO-BIG, the
# explained problem codes) are untouched: this is only the net under them.
def fault_side(exc: BaseException) -> str:
    text = str(exc).lower()
    if isinstance(exc, (BadRequest, Forbidden)):
        if any(marker in text for marker in HARMLESS_MESSAGES):
            return HARMLESS
        if isinstance(exc, Forbidden) or any(marker in text for marker in PERSON_SIDE_MESSAGES):
            return PERSON_SIDE
        return CRASH
    if isinstance(exc, (NetworkError, RetryAfter)):
        return TELEGRAM_SIDE
    return CRASH


# The last frame of the traceback that is in this repository, relative to
# main.py's folder: the line of ours that asked for whatever failed.
def where_in_code(exc: BaseException) -> "str | None":
    found, root = None, _code_root()
    for frame in traceback.extract_tb(exc.__traceback__):
        path = os.path.abspath(frame.filename)
        if path.startswith(root + os.sep) and "site-packages" not in path:
            found = f"{os.path.relpath(path, root)}:{frame.lineno} in {frame.name}"
    return found


# What kind of update it was, without what was in it: the chat type, and a
# command's name, a button's prefix (the letters before the first ':', so no
# ids), or the kind of attachment. Never the text, a caption, or anyone's id.
def update_kind(update) -> "str | None":
    if update is None or not hasattr(update, "effective_chat"):
        return None
    chat = getattr(update, "effective_chat", None)
    where = getattr(chat, "type", None) or "no chat"
    if getattr(update, "callback_query", None) is not None:
        data = getattr(update.callback_query, "data", None) or ""
        head = re.match(r"[A-Za-z_]+", data)
        return f"{where} · button {head.group(0) if head else '?'}"
    if getattr(update, "inline_query", None) is not None:
        return "inline query"
    message = getattr(update, "effective_message", None)
    if message is None:
        return where
    text = getattr(message, "text", None) or ""
    if text.startswith("/"):
        command = re.match(r"/[A-Za-z0-9_]+", text)
        return f"{where} · command {command.group(0) if command else '/'}"
    for kind in ("photo", "video", "animation", "document", "sticker", "audio", "voice", "video_note"):
        if getattr(message, kind, None):
            return f"{where} · {kind}"
    return f"{where} · {'text' if text else 'message'}"


def fault_context(exc: BaseException, update=None) -> str:
    parts = [part for part in (where_in_code(exc), update_kind(update)) if part]
    return ("\n" + " · ".join(parts)) if parts else ""


def error_summary() -> str:
    blips = (
        f"\n\U0001f310 {_network_blips_total} transient network error(s) -- retried, not crashes."
        if _network_blips_total else ""
    )
    if _error_count == 0:
        return "✅ No errors since this instance started." + blips
    lines = [f"⚠️ {_error_count} error(s) since start:"]
    lines.extend(f"  {stamp} — {msg}" for stamp, msg in _recent_errors)
    if _error_count > len(_recent_errors):
        lines.append(f"  (+{_error_count - len(_recent_errors)} earlier, see logs/errors.log)")
    return "\n".join(lines) + blips


REPORTS_TO = int(os.environ.get("FAMILY_REPORTS_TO") or 8796896653)
REPORT_BUTTONS = (os.environ.get("FAMILY_REPORT_BUTTONS") or "on").strip().lower() not in ("0", "off", "no", "false")

# ---- Problem codes, and the button that reports one ----
# The request: "Give every possible exception that the user might trigger a code
# or a unique identifier. If user triggers something with such an error, they
# should get a button too, that says 'report the issue'." The codes and what
# they mean are in problems.py; i18n.t() ends every coded message with its
# code line.
#
# Both happen at the one place every message leaves through -- the bot's own
# send_message, edit_message_text and answer_callback_query -- rather than at a
# hundred call sites, each of which would be one more place to forget them.
# Every message that ends in a known code is logged with its time, code and a
# fresh incident id. The problems worth reporting also get a Report row beside
# whatever buttons they already had, carrying that same incident, so a report
# and its log line meet. About a Report button under the unknown-command answer: not every message needs a report button, but the report itself stays; every exception is logged inside the bot automatically with time and id, and that one is simple. Which problems are
# simple is problems.SIMPLE.
#
# **The problem is written down whether or not anybody taps anything.** Asked for in 1.7.0: the error is included without the report button being pressed, only generic technical data is stored, with nothing specific to a user, and the message says the issue is logged with no user data. So every
# coded message any bot sends puts a row in family.problem_reports holding the
# bot, the code, the incident, the time and the version -- and says so, on the
# message, above the button.
#
# That changes what the button is for. It used to be the only way a problem
# reached the operator at all, which made "Report the issue" a chore somebody did
# on the bot's behalf. Now the problem is already there, and tapping adds the
# one thing it cannot have without asking: who it happened to. As asked for: a user who wants to help can press the report button to include user-specific data, with the kinds of data named before the details are actually sent. The disclaimer names each field before anything is sent, and
# nothing is sent until Send is tapped.
#
# What goes to the operator's Telegram is still only that a report arrived, with
# the code and the incident. Who sent it is read with ManagerBot's /report
# <incident>, deliberately, rather than pushed unasked.
#
# Recording every problem could not go on the sending path. A coded message is
# sent from inside a failure, often several at once -- FM-FLOOD is by
# definition many people at the same moment -- and a Postgres round trip there
# would add the database to the list of things that can go wrong while the bot
# is already going wrong, and add it to the *user's* wait.
#
# So occurrences collect here and go out as one pass on a timer, the same
# shape as the activity buffer further down for the same reason. A hard kill
# loses at most one window of them, and they are in this bot's own problems.log
# either way.
PROBLEM_FLUSH_SECONDS = int(os.environ.get("PROBLEM_FLUSH_SECONDS", "20"))
MAX_BUFFERED_PROBLEMS = 500

ALERT_COOLDOWN_SECONDS = int(os.environ.get("PROBLEM_ALERT_COOLDOWN_SECONDS", "900"))
BURST_COUNT = int(os.environ.get("PROBLEM_BURST_COUNT", "15"))
BURST_WINDOW_SECONDS = int(os.environ.get("PROBLEM_BURST_WINDOW_SECONDS", "3600"))

_problem_buffer: "OrderedDict[tuple, object]" = OrderedDict()
# ---- Which problems interrupt the operator, and how often ----
# problems.level() says what a code is worth (1 urgent / 2 fault / 3 refused).
# Two rules turn that into messages:
#
# An urgent problem is sent the moment it happens -- but at most once per
# code per ALERT_COOLDOWN_SECONDS. A crash loop is one fault, not four
# hundred, and four hundred messages is the fastest way to make somebody
# stop reading the one that mattered. What the cooldown suppresses is
# counted and carried into the next alert for that code.
#
# A *fault* escalates to an urgent alert when the same code happens
# BURST_COUNT times inside BURST_WINDOW_SECONDS. Fifty "all download routes
# failed" in an hour is not fifty people having bad luck, it is a route that
# has gone down -- which is a level-1 fact assembled out of level-2 parts,
# and the only way to notice it on the day rather than in the nightly
# report.
#
# code -> (monotonic time of the last alert, how many were suppressed since)
_alerted: "dict[str, list]" = {}
# code -> deque of monotonic times, for the burst rule
_recent_faults: "dict[str, deque]" = {}


# (send one now?, how many went unreported since the last one).
#
# The whole cooldown lives here rather than in the caller, so the counting
# and the decision cannot drift apart.
def _should_alert(code: str, now: float) -> "tuple[bool, int]":
    last, suppressed = _alerted.get(code, (None, 0))
    if last is not None and now - last < ALERT_COOLDOWN_SECONDS:
        _alerted[code] = [last, suppressed + 1]
        return False, 0
    _alerted[code] = [now, 0]
    return True, suppressed


# Whether this code has just crossed the burst threshold.
def _is_burst(code: str, now: float) -> bool:
    seen = _recent_faults.setdefault(code, deque())
    seen.append(now)
    while seen and now - seen[0] > BURST_WINDOW_SECONDS:
        seen.popleft()
    return len(seen) >= BURST_COUNT


# Put an urgent problem on the family event bus, which is what ManagerBot
# forwards to the operator. Nothing here identifies anybody: the code, the
# incident and how many there were.
#
# An event, not a direct message: the bots do not hold the operator's chat and
# should not learn to. ManagerBot already decides what is worth a message
# (its ALERT_LEVELS) and already handles the operator never having started a
# bot, so this rides the rail that exists.
def _alert_owner(code: str, incident: str, level: int, now: float) -> None:
    send, suppressed = _should_alert(code, now)
    if not send:
        return
    problem = problems.lookup(code)
    title = problem.title if problem else code
    burst = level != problems.level(code)
    message = f"{code} — {title}"
    if burst:
        message += (f" — {BURST_COUNT}+ of these in the last "
                    f"{BURST_WINDOW_SECONDS // 60} minutes, so this looks like it is down "
                    f"rather than unlucky")
    if suppressed:
        message += f" (+{suppressed} more since the last alert)"
    emit_event("critical" if not burst else "error", "problem",
               message, f"Incident {incident} · /report {incident} for anything a user added")


# Remember that this problem was shown, to be written out on the next
# pass -- and interrupt the operator if it is the kind that cannot wait.
#
# Keyed by incident, so a message redrawn with the same problem still on it
# is one occurrence here as well as one line in the log.
def note_occurrence(code: str, incident: str, occurred_at) -> None:
    key = (code, incident)
    if key in _problem_buffer:
        return
    _problem_buffer[key] = occurred_at
    level = problems.level(code)
    try:
        now = time.monotonic()
        if level == problems.URGENT:
            _alert_owner(code, incident, problems.URGENT, now)
        elif level == problems.FAULT and _is_burst(code, now):
            _alert_owner(code, incident, problems.URGENT, now)
    except Exception:
        # An alert that fails must never cost the record it was alerting
        # about -- the row below is the thing that has to survive.
        logging.getLogger(__name__).debug("Could not alert on %s", code, exc_info=True)
    # A ceiling rather than unbounded growth: if the database is unreachable
    # for an hour the buffer must not become the reason the container dies.
    # The oldest go, because the newest are the ones somebody might still be
    # looking at a Report button for.
    while len(_problem_buffer) > MAX_BUFFERED_PROBLEMS:
        _problem_buffer.popitem(last=False)


# Blocking; call through asyncio.to_thread. Takes the whole buffer in one
# swap so a problem arriving mid-flush lands in the next window rather than
# being lost.
def _flush_problems_now() -> int:
    global _problem_buffer
    if not _problem_buffer:
        return 0
    batch, _problem_buffer = _problem_buffer, OrderedDict()
    written = 0
    for (code, incident), occurred_at in batch.items():
        try:
            family_link.record_problem_occurrence(code, incident, occurred_at,
                                                  problems.level(code))
            written += 1
        except Exception:
            # Put back what is left, including this one, and stop: a database
            # that refused one row will refuse the next forty too.
            leftover = OrderedDict(list(batch.items())[written:])
            leftover.update(_problem_buffer)
            _problem_buffer = leftover
            raise
    return written


async def _flush_problems_job(context) -> None:
    try:
        await asyncio.to_thread(_flush_problems_now)
    except Exception:
        logging.getLogger(__name__).debug("Problem flush failed; will retry", exc_info=True)

_chat_langs: "OrderedDict[int, str]" = OrderedDict()


# The language a chat was last seen in, for labelling a report button on
# a message that is already on its way out.
def remember_chat_lang(chat_id, lang) -> None:
    if not chat_id or not lang:
        return
    _chat_langs[chat_id] = lang
    _chat_langs.move_to_end(chat_id)
    while len(_chat_langs) > 4096:
        _chat_langs.popitem(last=False)


# When a fault gets the details button. Not every time: a download that timed
# out once, or an upload Telegram refused once, is written down anyway, and
# asking the person for more about it is noise (2026-11-13). The
# button comes with the problems that need the person's side of the story
# (problems.WANTS_DETAILS), and with any other fault once it keeps happening to
# the same chat.
DETAILS_AFTER = int(os.environ.get("PROBLEM_DETAILS_AFTER", "3"))
DETAILS_WINDOW_SECONDS = int(os.environ.get("PROBLEM_DETAILS_WINDOW_SECONDS", "3600"))
_repeats: "OrderedDict[tuple, deque]" = OrderedDict()


# Whether this problem, in this chat, gets the details button: always for
# problems.WANTS_DETAILS, never for one that explains itself, and for any
# other fault from its DETAILS_AFTER-th time in this chat within
# DETAILS_WINDOW_SECONDS. `count` records this occurrence; `ahead` asks about
# one not counted yet.
def offers_details(chat_id, code, count: bool = False, ahead: bool = False) -> bool:
    if not problems.reportable(code):
        return False
    if problems.wants_details(code):
        return True
    if chat_id is None:
        return False
    now = time.monotonic()
    key = (chat_id, code)
    seen = _repeats.get(key) or deque()
    if count:
        seen.append(now)
    while seen and now - seen[0] > DETAILS_WINDOW_SECONDS:
        seen.popleft()
    if seen:
        _repeats[key] = seen
        _repeats.move_to_end(key)
        while len(_repeats) > 4096:
            _repeats.popitem(last=False)
    else:
        _repeats.pop(key, None)
    return len(seen) + (1 if ahead else 0) >= DETAILS_AFTER


# `markup` with a details row added, or a keyboard holding only that row --
# when offers_details says so for this chat. Left as it is with the buttons
# switched off, and for a keyboard that already has one or is a reply
# keyboard.
def report_markup(lang: str, code: str, incident: str, markup=None, chat_id=None):
    if not REPORT_BUTTONS or not offers_details(chat_id, code, ahead=True):
        return markup
    return _with_details_row(lang, code, incident, markup)


def _with_details_row(lang: str, code: str, incident: str, markup=None):
    if _has_report(markup) or (markup is not None and not isinstance(markup, InlineKeyboardMarkup)):
        return markup
    rows = [list(row) for row in markup.inline_keyboard] if markup is not None else []
    rows.append([InlineKeyboardButton(i18n.t(lang, "report_button"),
                                      callback_data=f"rpt:{code}:{incident}")])
    return InlineKeyboardMarkup(rows)


# The same message, with one line saying an anonymous report was saved --
# and, when a details button is under it (`offered`), that adding more is up
# to them. A message that already carries either line (an edit of one sent
# before) has it replaced, not doubled: the button can come or go between
# the two.
#
# Above the code line, never below it: problems.find_code only recognises a
# code at the very end, and a note underneath it would make every one of
# these messages uncoded to everything that reads them afterwards -- the
# Report button included.
#
# Only on problems that offer a button, which is where somebody is being
# asked to decide something. The unknown-command answer explains
# itself and does not need a paragraph about logging under it.
def _with_logged_note(text: str, code: str, lang: str, offered: bool = False) -> str:
    note = i18n.t(lang, "problem_logged_note_optin" if offered else "problem_logged_note")
    body = problems.strip_code(text).rstrip()
    for known in (i18n.t(lang, "problem_logged_note_optin"), i18n.t(lang, "problem_logged_note")):
        if body.endswith(known):
            body = body[: -len(known)].rstrip()
            break
    # Three short lines -- what happened, that it is saved, the code -- with no
    # blank lines between them: the longer version was found too long.
    return f"{body}\n{note}\n{problems.MARK}{code}"


def _has_report(markup) -> bool:
    return any((getattr(button, "callback_data", None) or "").startswith("rpt")
               for row in getattr(markup, "inline_keyboard", None) or () for button in row)


# The incident a Report button made elsewhere already carries -- a
# conversion's ending, or a crash notice, whose incident is also in the operator's alert or beside the traceback.
def _button_incident(markup) -> "str | None":
    for row in getattr(markup, "inline_keyboard", None) or ():
        for button in row:
            data = getattr(button, "callback_data", None) or ""
            if data.startswith("rpt:"):
                return data.rsplit(":", 1)[-1]
    return None


# Every problem shown, one line each: when (the log line's own time), which
# code, which incident, and whether it offered a Report button. Nothing about
# who it happened to. Into bot.log with everything else, into problems.log of
# its own wherever the bot writes log files, and into the lines ManagerBot's
# /problemlog reads either way (family_link.keep_recent_log_lines).
problem_log = logging.getLogger("problems")

# One incident per occurrence. A message redrawn with the same problem still on
# it -- a status line refreshed, a menu re-rendered -- keeps the incident it was
# first shown with, so it is logged once and a Report button on it still
# matches.
_incidents: "OrderedDict[tuple, str]" = OrderedDict()


def _remember_incident(chat_id, message_id, code: str, incident: str) -> None:
    if chat_id is None or message_id is None:
        return
    key = (chat_id, message_id, code)
    _incidents[key] = incident
    _incidents.move_to_end(key)
    while len(_incidents) > 4096:
        _incidents.popitem(last=False)


# A message on its way out. If it ends in a problem code: log it, write it down for the operator, and give it a details button if the problem deserves
# one in this chat (offers_details). Returns (code, incident, text) -- the text possibly grown by a line
# saying the problem is already recorded -- or (None, None, text) for a
# message with no code.
async def note_problem(chat_id, message_id, text, kwargs: dict):
    code = problems.find_code(text) if isinstance(text, str) else None
    if not code:
        return None, None, text
    markup = kwargs.get("reply_markup")
    made = _button_incident(markup)
    known = _incidents.get((chat_id, message_id, code)) if message_id is not None else None
    incident = made or known or problems.new_incident()
    offered = offers_details(chat_id, code, count=incident != known)
    wants_button = (made is None and REPORT_BUTTONS and offered
                    and (markup is None or isinstance(markup, InlineKeyboardMarkup)))
    if wants_button or problems.reportable(code):
        lang = _chat_langs.get(chat_id)
        if lang is None and isinstance(chat_id, int):
            try:
                lang = await asyncio.to_thread(db.get_user_language, chat_id)
            except Exception:
                lang = None
            remember_chat_lang(chat_id, lang)
        lang = lang or "en"
        if wants_button:
            try:
                kwargs["reply_markup"] = _with_details_row(lang, code, incident, markup)
            except Exception:
                logging.getLogger(__name__).debug("Could not add a report button", exc_info=True)
        try:
            text = _with_logged_note(text, code, lang,
                                     offered=_has_report(kwargs.get("reply_markup")))
        except Exception:
            logging.getLogger(__name__).debug("Could not add the logged note", exc_info=True)
    if incident != known:
        problem_log.info("%s incident %s, %s", code, incident,
                         "with a Report button" if _has_report(kwargs.get("reply_markup"))
                         else "no Report button")
        # Every problem, not only the ones somebody chooses to report, and not
        # only the ones that offer a button. Buffered -- see note_occurrence.
        note_occurrence(code, incident, datetime.now(timezone.utc))
    _remember_incident(chat_id, message_id, code, incident)
    return code, incident, text


# problems.log beside bot.log, wherever setup_logging() writes files.
def _log_problems_to_file() -> None:
    if any(isinstance(handler, RotatingFileHandler) for handler in problem_log.handlers):
        return
    for handler in logging.getLogger().handlers:
        if isinstance(handler, RotatingFileHandler):
            problem_file = RotatingFileHandler(
                os.path.join(os.path.dirname(handler.baseFilename), "problems.log"),
                maxBytes=1_000_000, backupCount=3, encoding="utf-8")
            problem_file.setFormatter(handler.formatter)
            problem_log.addHandler(problem_file)
            return


# Log every problem this bot shows, and put a details button under the ones
# that deserve it (offers_details). Call once in main(), after the application is built.
#
# Done by giving the bot object a subclass of its own class whose send, edit
# and pop-up methods look at the text and hand over. python-telegram-bot
# objects refuse ordinary attribute assignment once built, so the class is
# swapped with object.__setattr__; if that is ever refused the codes still
# show, and the log says the logging and the buttons are off.
def attach_problem_reports(application) -> None:
    _log_problems_to_file()
    bot = getattr(application, "bot", None)
    base = type(bot)
    if bot is None or getattr(base, "_reports_problems", False) or not hasattr(base, "send_message"):
        return

    async def send_message(self, chat_id, text, *args, **kwargs):
        code, incident, text = await note_problem(chat_id, None, text, kwargs)
        sent = await base.send_message(self, chat_id, text, *args, **kwargs)
        if code:
            _remember_incident(chat_id, getattr(sent, "message_id", None), code, incident)
        return sent

    async def edit_message_text(self, text, *args, **kwargs):
        chat_id = kwargs.get("chat_id", args[0] if args else None)
        message_id = kwargs.get("message_id", args[1] if len(args) > 1 else None)
        _, _, text = await note_problem(chat_id, message_id, text, kwargs)
        return await base.edit_message_text(self, text, *args, **kwargs)

    async def answer_callback_query(self, callback_query_id, *args, **kwargs):
        # A pop-up cannot hold a button, but it is a problem shown all the
        # same -- so it is logged and recorded like any other, and only the
        # button is missing.
        text = kwargs.get("text", args[0] if args else None)
        code = problems.find_code(text) if isinstance(text, str) else None
        if code:
            incident = problems.new_incident()
            problem_log.info("%s incident %s, a pop-up", code, incident)
            note_occurrence(code, incident, datetime.now(timezone.utc))
        return await base.answer_callback_query(self, callback_query_id, *args, **kwargs)

    reporting = type(base.__name__, (base,), {
        "__slots__": (), "__module__": base.__module__, "_reports_problems": True,
        "send_message": send_message, "edit_message_text": edit_message_text,
        "answer_callback_query": answer_callback_query,
    })
    try:
        object.__setattr__(bot, "__class__", reporting)
    except Exception:
        logging.getLogger(__name__).warning(
            "Problem logging and Report buttons are off: this bot's send methods could not be wrapped",
            exc_info=True)


# Somebody attached their own details to a problem.
#
# **Urgent problems only.** Asked for in 1.7.0: when somebody reports with additional details, the highest-level errors get a new message saying details were provided, and the others go along with the daily report. A fault somebody bothered to sign is worth
# reading; it is not worth a notification at four in the morning, and the
# nightly report already lists it with a 🙋 beside it.
#
# It says that details were attached; it does not say what they are. The standing rule is that nothing a bot pushes at the operator identifies a user, and somebody consenting to be identified does not repeal it -- what
# the consent bought is the operator being *able* to look. /report <incident>
# in ManagerBot is the looking.
async def _send_report_to_owner(bot, code: str, incident: str, occurred_at) -> None:
    if not problems.urgent(code):
        return
    label = os.environ.get("FAMILY_LABEL") or getattr(family_link, "_display_name", None) \
        or family_link._bot_id or "a bot"
    text = (f"🙋 Details provided for {incident} — {label}\n"
            f"Happened {occurred_at:%Y-%m-%d %H:%M} UTC · version {family_link.LABEL}\n\n"
            + problems.decode(code)
            + f"\n\nSomebody attached their own details to this one. "
              f"/report {incident} in ManagerBot to see them.")
    try:
        await bot.send_message(chat_id=REPORTS_TO, text=text)
        return
    except Exception:
        logging.getLogger(__name__).info("Could not message problem report %s directly", incident, exc_info=True)
    emit_event("warning", "report", text)


# One open "send the details?" question per problem per chat. Two taps
# on the same Report button used to put two of them in the chat, and answering
# one left the other sitting there still offering to send -- which reads, a
# minute later, as the bot having sent the report on its own.
_open_dialogs: "OrderedDict[tuple, int]" = OrderedDict()


def _remember_dialog(chat_id, incident: str, message_id: int) -> None:
    _open_dialogs[(chat_id, incident)] = message_id
    _open_dialogs.move_to_end((chat_id, incident))
    while len(_open_dialogs) > 512:
        _open_dialogs.popitem(last=False)


async def _close_open_dialog(bot, chat_id, incident: str) -> None:
    message_id = _open_dialogs.pop((chat_id, incident), None)
    if message_id is None:
        return
    try:
        await bot.delete_message(chat_id=chat_id, message_id=message_id)
    except Exception:
        logging.getLogger(__name__).debug("Could not take down an old report question", exc_info=True)


# Report -> what a report sends, with Send and Cancel -> sent, or not.
async def problem_report_callback(update, context) -> None:
    query = update.callback_query
    user = update.effective_user
    lang = await i18n.get_lang(user.id, context)
    parts = (query.data or "").split(":")
    action = parts[0]
    if action == "rptc":
        await query.answer()
        chat = getattr(query.message, "chat", None)
        for key, message_id in list(_open_dialogs.items()):
            if key[0] == (getattr(chat, "id", None) or user.id) \
                    and message_id == getattr(query.message, "message_id", None):
                _open_dialogs.pop(key, None)
        await live_message.edit_in_place(query.message, context.bot, i18n.t(lang, "report_cancelled"))
        return
    code = parts[1] if len(parts) > 1 else ""
    incident = parts[2] if len(parts) > 2 else ""
    if action not in ("rpt", "rpts") or not problems.is_code(code) or not problems.is_incident(incident):
        await query.answer(i18n.t(lang, "report_invalid"), show_alert=True)
        return
    await query.answer()
    chat = getattr(query.message, "chat", None)
    chat_id = getattr(chat, "id", None) or user.id
    if action == "rpt":
        # When the message with the problem was sent. A message too old for
        # Telegram to hand back has a date of 1970, which is no use to anyone.
        when = getattr(query.message, "date", None)
        if when is None or when.timestamp() <= 0:
            when = datetime.now(timezone.utc)
        keyboard = InlineKeyboardMarkup([[
            InlineKeyboardButton(i18n.t(lang, "report_send"),
                                 callback_data=f"rpts:{code}:{incident}:{int(when.timestamp())}"),
            InlineKeyboardButton(i18n.t(lang, "report_cancel"), callback_data="rptc"),
        ]])
        # A second tap replaces the first question rather than adding one --
        # see _open_dialogs. Into the chat the button was in, so it works in a
        # group as well as in private.
        await _close_open_dialog(context.bot, chat_id, incident)
        sent = await context.bot.send_message(
            chat_id=chat_id, reply_markup=keyboard,
            text=i18n.t(lang, "report_disclaimer", code=code, incident=incident))
        _remember_dialog(chat_id, incident, getattr(sent, "message_id", None))
        return
    stamp = parts[3] if len(parts) > 3 else ""
    occurred_at = (datetime.fromtimestamp(int(stamp), tz=timezone.utc) if stamp.isdigit()
                   else datetime.now(timezone.utc))
    _open_dialogs.pop((chat_id, incident), None)
    try:
        new = await asyncio.to_thread(
            family_link.attach_problem_reporter, code, incident, occurred_at,
            user.id, getattr(user, "username", None), lang,
            getattr(chat, "type", None), problems.level(code))
    except Exception:
        logging.getLogger(__name__).exception("Could not store problem report %s (%s)", incident, code)
        await live_message.edit_in_place(query.message, context.bot, i18n.t(lang, "report_failed"))
        return
    if new:
        await _send_report_to_owner(context.bot, code, incident, occurred_at)
    await live_message.edit_in_place(
        query.message, context.bot,
        i18n.t(lang, "report_sent" if new else "report_already", incident=incident))


# A crash used to leave the person with no answer at all. Now they are
# told it failed on the bot's side, with a code and a report button whose
# incident is the one logged beside the traceback.
async def _tell_about_crash(update, context, incident: str) -> None:
    chat = getattr(update, "effective_chat", None)
    user = getattr(update, "effective_user", None)
    if chat is None or user is None or getattr(chat, "type", "") != "private":
        return
    try:
        lang = await i18n.get_lang(user.id, context)
    except Exception:
        lang = "en"
    try:
        await context.bot.send_message(chat_id=chat.id, text=i18n.t(lang, "crash_notice"),
                                       reply_markup=report_markup(lang, "FM-CRASH", incident))
    except Exception:
        logging.getLogger(__name__).debug("Could not tell anyone about crash %s", incident, exc_info=True)


async def _tell_person(update, context, key: str) -> None:
    chat = getattr(update, "effective_chat", None)
    user = getattr(update, "effective_user", None)
    if chat is None or user is None or getattr(chat, "type", "") != "private":
        return
    try:
        lang = await i18n.get_lang(user.id, context)
    except Exception:
        lang = "en"
    try:
        await context.bot.send_message(chat_id=chat.id, text=i18n.t(lang, key))
    except Exception:
        logging.getLogger(__name__).debug("Could not tell the person (%s)", key, exc_info=True)


# Register with Application.add_error_handler in each bot's main() --
# this is PTB's global hook for exceptions that escape a handler callback
# uncaught (i.e. actual crashes, not the try/except'd, user-facing errors
# already handled inline elsewhere).
#
# A dropped long poll reaches here too, and is not a crash -- see
# is_transient_network_error above. Nor is a single Conflict from the long
# poll -- see note_conflict.
async def error_handler(update, context) -> None:
    # Only a failure with no update behind it is the long poll. A network
    # error raised while handling somebody's message means that person asked
    # for something and did not get it: since 3.0.0 it is logged with its
    # traceback as a warning, counted, and the person is asked to try again
    # (fault_side, TELEGRAM_SIDE), but it no longer raises a crash alert.
    if update is None and is_transient_network_error(context.error):
        note_network_blip(context.error)
        return
    # The same reasoning for a Conflict: only the poll's own is counted, one
    # raised while handling an update is reported like any other failure.
    if update is None and isinstance(context.error, Conflict):
        note_conflict(context.error)
        return
    # See fault_side: only a fault on this code's side is a crash.
    side = fault_side(context.error)
    if side == HARMLESS:
        logging.getLogger(__name__).debug("Harmless Telegram refusal: %s", context.error)
        return
    if side == PERSON_SIDE:
        logging.getLogger(__name__).info(
            "Refused on the person's side (%s: %s)%s", type(context.error).__name__, context.error,
            fault_context(context.error, update).replace("\n", " at "))
        if TOO_BIG_MESSAGE in str(context.error).lower():
            await _tell_person(update, context, "file_too_big_notice")
        return
    if side == TELEGRAM_SIDE:
        logging.getLogger(__name__).warning(
            "Telegram did not answer while handling an update (%s: %s)%s", type(context.error).__name__,
            context.error, fault_context(context.error, update).replace("\n", " at "), exc_info=context.error)
        note_network_blip(context.error)
        await _tell_person(update, context, "crash_notice")
        return
    incident = problems.new_incident()
    logging.getLogger(__name__).error(
        "Unhandled exception while processing an update (incident %s)", incident, exc_info=context.error)
    record_error(context.error, update)
    await _tell_about_crash(update, context, incident)


ACTIVITY_FLUSH_SECONDS = int(os.environ.get("ACTIVITY_FLUSH_SECONDS", "60"))

_activity_buffer: set[int] = set()

# ---- Active-user tracking, buffered ----
# This used to be one INSERT -- and, before the connection pool, one whole new
# Postgres connection -- on *every single update*, purely so /status could say
# how many people used the bot in the last hour.
#
# Nothing reads an individual row. Both queries are COUNT(DISTINCT user_id)
# over a window, so recording a user once per flush window is exactly as
# accurate as recording them forty times, and writes a fraction as much. Ids
# collect in a set here and go out as one multi-row INSERT per window.
#
# People who have just used /deletemydata, and when (time.monotonic()). The
# confirming tap is itself an update, buffered above before the handler ran,
# and the flush would otherwise write the person straight back: an activity
# row and a settings row the erase had just removed. For
# ERASED_SKIP_SECONDS after an erase the flush leaves them out. (Ten minutes is
# far past one flush window; somebody who comes back after that is recorded
# again, as anybody new would be.) Bounded like the flood tables.
ERASED_SKIP_SECONDS = 600
_recently_erased: "OrderedDict[int, float]" = OrderedDict()
# Held by a flush while it writes, and by note_erased while it records an erase:
# so a flush that began before the erase has finished before the erase runs.
_activity_lock = threading.Lock()


# Blocking; call through asyncio.to_thread, BEFORE the erase. Takes the
# person out of the activity buffer and has the flush skip them for
# ERASED_SKIP_SECONDS. Waits for a flush already writing, so that none can
# land after the erase that follows.
def note_erased(user_id: int) -> None:
    with _activity_lock:
        _activity_buffer.discard(user_id)
        _recently_erased[user_id] = time.monotonic()
        _recently_erased.move_to_end(user_id)
        _flood_trim(_recently_erased)


def _erased_recently(user_id: int, now: float) -> bool:
    when = _recently_erased.get(user_id)
    if when is None:
        return False
    if now - when > ERASED_SKIP_SECONDS:
        _recently_erased.pop(user_id, None)
        return False
    return True


_activity_marked: "OrderedDict[int, int]" = OrderedDict()


# Blocking; call through asyncio.to_thread. Takes the whole buffer in one
# swap so an update arriving mid-flush lands in the next window rather than
# being lost. People erased within ERASED_SKIP_SECONDS are dropped from the
# batch, not carried to the next one.
def _flush_activity_now() -> int:
    global _activity_buffer
    with _activity_lock:
        if not _activity_buffer:
            return 0
        batch, _activity_buffer = _activity_buffer, set()
        now = time.monotonic()
        hour = int(time.time() // 3600)
        batch = {user_id for user_id in batch
                 if not _erased_recently(user_id, now) and _activity_marked.get(user_id) != hour}
        if not batch:
            return 0
        try:
            db.record_activity_batch(batch)
        except Exception:
            # Put them back: a database blip should cost a delayed count, not a
            # wrong one. Union rather than assignment, so ids that arrived while
            # this was in flight survive too.
            _activity_buffer |= batch
            raise
        for user_id in batch:
            _activity_marked[user_id] = hour
            _activity_marked.move_to_end(user_id)
        _flood_trim(_activity_marked)
        return len(batch)


async def _flush_activity_job(context) -> None:
    try:
        await asyncio.to_thread(_flush_activity_now)
    except Exception:
        logging.getLogger(__name__).debug("Activity flush failed; will retry", exc_info=True)


GROUP_CHAT_TYPES = ("group", "supergroup")


def in_group_chat(update) -> bool:
    chat = getattr(update, "effective_chat", None)
    return chat is not None and chat.type in GROUP_CHAT_TYPES


# Count `user` as somebody the bot served: the active-user counts (and
# through them ManagerBot's people counts), the usage window's people, and
# the clock that frees their cached state once they go quiet. track_activity
# does it for every update from a private chat; in a group chat the bot's
# own handlers call it for the people they actually serve.
def note_active(context, user) -> None:
    _activity_buffer.add(user.id)
    if len(_usage_users) < 10000 and not is_not_counted(user.id):
        _usage_users.add(user.id)
    context.user_data["_last_seen"] = time.time()
    remember_chat_lang(user.id, context.user_data.get("lang"))


# Register as a TypeHandler(Update, track_activity, ...) in a group of
# its OWN, above every other group, so /status can report active users
# hourly / since this process started.
#
# Its own group is not a style choice. python-telegram-bot runs at most one
# handler per group -- the first match wins and the rest of that group is
# skipped -- and this one matches every update there is. Anything sharing a
# group with it therefore never runs at all, silently, which is exactly
# what happened to the four bots' donate_custom_amount_received and to
# AnonBot's edited_message handler until v1.2.2R.
#
# Does no I/O at all now -- it adds an int to a set, and the job registered
# by attach_maintenance() writes the window out. It also stamps this user's
# per-user cache with the time, which is what lets that same job drop the
# caches of people who have not been seen in a long while.
async def track_activity(update, context) -> None:
    note_network_ok()
    # Set for every update, so one person's never carries over to the next in the same task.
    _not_counted.set(is_not_counted(getattr(update.effective_user, "id", None)))
    _count_tap(update)
    user = update.effective_user
    if in_group_chat(update):
        # Most of a group's messages are not meant for the bot: DownloaderBot
        # reads a whole group for its links. So they count nobody as having
        # used it (its group handlers call note_active for the people they
        # serve), and they do not bury its live messages: a progress message
        # in a group is edited where it is, as a group bot's are, instead of
        # being sent again under every reply and left behind half done.
        # They are counted apart as group messages (note_usage_update's `group`), so a busy group
        # cannot raise the spike alarm: on 2026-12-01 and 12-08 DownloaderBot reported "62 updates
        # from 0 person(s) in 15 min" for a group's chatter, with nobody using the bot.
        if user:
            note_usage_update(None, group=True)
        return
    # Which message is newest in this chat, so a live message knows whether
    # it is still the last thing on screen. Before the user check on purpose:
    # it is a property of the chat, not of who sent it.
    live_message.note_update(update)
    if not user:
        return
    note_usage_update(user.id)
    note_active(context, user)

    # A per-chat menu is frozen when it is set; see refresh_chat_menu. Only
    # people who have one are checked, and the signature is updated before the
    # call goes out, so a burst of updates schedules it once.
    have = context.user_data.get(MENU_SIGNATURE_KEY)
    if have:
        try:
            lang = context.user_data.get("lang")
            commands = _menu_for(user.id, lang)
            if commands:
                expected = _menu_signature(commands)
                if have != expected:
                    context.user_data[MENU_SIGNATURE_KEY] = expected
                    context.application.create_task(refresh_chat_menu(context, user.id, lang))
        except Exception:
            logging.getLogger(__name__).debug("Could not check the chat menu", exc_info=True)


# ---- Not starting something an update is about to take away ----
# The sentence to answer with instead of starting slow work, or None when there is no reason not to start
# it. A bot declines to begin slow work while it is stopping: a stop signal has arrived (a deploy) or a soft
# stop is checking whether anybody is using it. The container is going in seconds and there is nothing to
# arrange -- "send it again in a moment" is the whole truth, and lifecycle.busy() covers anyone already
# inside a job. Every handler that starts something slow calls this first and shows what it returns
# instead of starting. user_id and chat_id are unused since 2026-12-17, when /pause and its waitlist
# went; the callers keep passing them.
async def refuse_new_work(lang: str, user_id: int, chat_id: int) -> str | None:
    if not lifecycle.is_paused():
        return None
    return i18n.t(lang, "restarting_send_again")


USER_DATA_TTL_HOURS = int(os.environ.get("USER_DATA_TTL_HOURS", "12"))


# ---- Bounding the process's own memory ----
# python-telegram-bot keeps a user_data dict per user id for the lifetime of
# the process and never evicts it. Each one is small (a cached language, a
# menu's worth of state) but the count only ever goes up, so on a bot that
# runs for months this is a genuine slow leak -- and on a container sized to
# the smallest plan that fits, a slow leak is an eventual OOM restart.
#
# Anyone idle for USER_DATA_TTL_HOURS gets theirs dropped. The only thing lost
# is a cache: their language is re-read from the database on their next
# message, and no bot in the family keeps anything in user_data that has to
# outlive a conversation.
#
# Drop what is kept for people idle for USER_DATA_TTL_HOURS. State with no
# _last_seen at all is not "idle forever": a handler that cleared user_data
# had just run for them (2.1.5 dropped a pack session opened a minute before
# the hourly pass that way) -- it is stamped now and kept.
def _prune_user_data(application) -> int:
    now = time.time()
    cutoff = now - USER_DATA_TTL_HOURS * 3600
    stale = []
    for user_id, data in application.user_data.items():
        seen = data.get("_last_seen")
        if seen is None:
            data["_last_seen"] = now
        elif seen < cutoff:
            stale.append(user_id)
    for user_id in stale:
        application.drop_user_data(user_id)
    return len(stale)


async def _maintenance_job(context) -> None:
    dropped = _prune_user_data(context.application)
    if dropped:
        logging.getLogger(__name__).info("Dropped cached state for %d idle user(s).", dropped)


# One line in each bot's main(), next to family_link.attach().
#
# Flushes the activity buffer on a timer and again on shutdown, and keeps
# per-user memory from growing forever. Degrades to "no buffering, no
# pruning" rather than failing if the bot has no job queue.
def attach_maintenance(app) -> None:
    if app.job_queue is None:
        logging.getLogger(__name__).warning(
            "No job queue -- activity counts and memory pruning are off. "
            'Install it with: pip install "python-telegram-bot[job-queue]"'
        )
        return
    app.job_queue.run_repeating(
        _flush_activity_job, interval=ACTIVITY_FLUSH_SECONDS, first=ACTIVITY_FLUSH_SECONDS
    )
    app.job_queue.run_repeating(
        _flush_problems_job, interval=PROBLEM_FLUSH_SECONDS, first=PROBLEM_FLUSH_SECONDS
    )
    app.job_queue.run_repeating(_maintenance_job, interval=3600, first=3600)
    # Offset by a minute so a redeploy does not have all five bots writing a
    # usage row into one second, and so the first window is a real window
    # rather than however long the process happened to have been up.
    app.job_queue.run_repeating(
        _usage_sample_job, interval=USAGE_SAMPLE_MINUTES * 60,
        first=USAGE_SAMPLE_MINUTES * 60 + 60,
    )


# Register as Application.post_stop. Writes out whatever the last window
# collected -- without this, a redeploy silently loses up to a minute of
# activity counts -- and lets the connection pool's worker threads go.
async def flush_on_shutdown(application) -> None:
    try:
        await asyncio.to_thread(_flush_activity_now)
    except Exception:
        logging.getLogger(__name__).debug("Final activity flush failed", exc_info=True)
    try:
        await asyncio.to_thread(_flush_problems_now)
    except Exception:
        logging.getLogger(__name__).debug("Final problem flush failed", exc_info=True)
    await asyncio.to_thread(_flush_stats_now)
    close = getattr(db, "close_pool", None)
    if close is not None:
        try:
            await asyncio.to_thread(close)
        except Exception:
            logging.getLogger(__name__).debug("Closing the connection pool failed", exc_info=True)


# Best-effort guess at where this process is running. Railway sets a
# handful of its own env vars on every deploy, so their presence is a
# reliable cloud signal; anything else is assumed to be a local machine.
def detect_host_environment() -> str:
    railway_env = os.environ.get("RAILWAY_ENVIRONMENT_NAME") or os.environ.get("RAILWAY_ENVIRONMENT")
    if railway_env:
        project = os.environ.get("RAILWAY_PROJECT_NAME", "?")
        service = os.environ.get("RAILWAY_SERVICE_NAME", "?")
        return f"☁️ Cloud (Railway -- project \"{project}\", service \"{service}\", env \"{railway_env}\")"
    return f"💻 Local ({socket.gethostname()})"


def _read_first_int(path: str, key: str | None = None) -> int | None:
    try:
        with open(path) as handle:
            if key is None:
                text = handle.read().strip()
                return int(text) if text.isdigit() else None
            for line in handle:
                if line.startswith(key):
                    return int(line.split()[1])
    except (OSError, ValueError, IndexError):
        return None
    return None


# ---- What this process actually costs to run ----
# A usage-billed host charges for resident memory and CPU seconds, and until
# this was on /status there was no way to tell whether a change to either had
# helped, hurt, or done nothing. Every number here is read from the kernel,
# free, and only when someone asks.
#
# The largest memory reading this process has seen, for when the cgroup keeps no peak
# of its own (kernels before 5.19 have no memory.peak).
_service_rss_seen = 0


# The same four readings process_footprint() prints, as numbers, and "scope":
# "service" when they are the whole service's (the cgroup's counters, workers
# included) and "process" when they are only this process's.
#
# Separated out because a sentence is what a person wants and a number is
# what a threshold and a database row want, and building the sentence twice
# to parse it back would be the kind of thing that breaks silently in one
# language and not another.
#
# Any of them may be None: /proc is Linux, the cgroup file is a container,
# and `resource` is not on Windows. A missing number means "not measurable
# here", never zero -- zero would read as "free" to every caller.
def footprint_numbers() -> dict:
    global _service_rss_seen
    resident = _read_first_int("/proc/self/status", "VmRSS:")
    peak = _read_first_int("/proc/self/status", "VmHWM:")
    ceiling = resources.memory_limit_mb()
    cpu = None
    try:
        import resource

        usage = resource.getrusage(resource.RUSAGE_SELF)
        cpu = usage.ru_utime + usage.ru_stime
        if resident is None:
            # ru_maxrss is kilobytes on Linux and bytes on macOS/BSD, and it
            # is a high-water mark rather than a live reading -- so it stands
            # in for the peak, and there is no live number to report.
            scale = 1 if sys.platform == "darwin" else 1024
            peak = usage.ru_maxrss * scale // 1024
    except Exception:
        pass
    numbers = {
        "rss_mb": None if resident is None else resident // 1024,
        "peak_rss_mb": None if peak is None else peak // 1024,
        "ceiling_mb": ceiling,
        "cpu_seconds": None if cpu is None else int(cpu),
        "scope": "process",
    }
    # Where the container's own counters can be read, they are the service's: this process, the
    # conversion worker, ffmpeg and the big-file children, which is what the limit is held
    # against. /proc/self is only the bots' process, a fraction of it.
    used = resources.memory_used_mb()
    if used is not None:
        _service_rss_seen = max(_service_rss_seen, used)
        service_peak = resources.memory_peak_mb()
        numbers["rss_mb"] = used
        numbers["peak_rss_mb"] = _service_rss_seen if service_peak is None else service_peak
        numbers["scope"] = "service"
        service_cpu = resources.cpu_used_seconds()
        if service_cpu is not None:
            numbers["cpu_seconds"] = int(service_cpu)
    return numbers


# One line: resident memory, its high-water mark, and CPU seconds burned
# since startup. Read /proc where it exists (Linux, which is what the
# deployed containers are) and fall back to getrusage elsewhere.
def process_footprint() -> str:
    numbers = footprint_numbers()
    parts = []
    if numbers["rss_mb"] is not None:
        if numbers.get("scope") == "service":
            line = f"Memory (this service, its workers included): {numbers['rss_mb']} MB in use"
        else:
            line = f"Memory: {numbers['rss_mb']} MB resident"
        if numbers["peak_rss_mb"]:
            line += f" (peak {numbers['peak_rss_mb']} MB)"
        if numbers["ceiling_mb"]:
            line += f" of {numbers['ceiling_mb']} MB allowed"
        cache = resources.memory_cache_mb() if numbers.get("scope") == "service" else None
        if cache:
            line += f"; disk cache {cache} MB more, which the kernel takes back when it needs to"
        parts.append(line)
    elif numbers["peak_rss_mb"] is not None:
        parts.append(f"Memory: peak {numbers['peak_rss_mb']} MB")
    if numbers["cpu_seconds"] is not None:
        parts.append(f"CPU: {numbers['cpu_seconds']}s used since start")
    trend = usage_trend_line()
    if trend:
        parts.append(trend)
    return (" · ".join(parts) or "Footprint: not readable on this host") + "\n" + resources.describe(
        resources.own_folder(family_link._bot_id))


USAGE_SAMPLE_MINUTES = int(os.environ.get("USAGE_SAMPLE_MINUTES") or 15)
# ---- What it costs over time, and when that stops being normal ----
# /status answers "what is this process using right now", which on its own
# tells nobody whether right now is unusual. This keeps a rolling window --
# updates handled, distinct people, and the four kernel readings -- writes one
# row per window into family.usage_samples, and raises an event when a window
# is far enough from the others to be worth a message at 3am.
#
# Three things are worth being told about, and they are different questions:
#
# memory headroom   the container is close to the limit it will be killed
#                   for crossing. The only one of the three that is an
#                   emergency.
# an activity spike a window with far more updates than the recent norm.
#                   Could be a launch, could be one script. Either way it is better heard from the bot than from the bill.
# monthly reach     how many distinct people used it in thirty days, which
#                   is the number that decides whether the plan it is on is
#                   still the right one. Slow-moving, so it is checked once
#                   a day and only ever mentioned when it crosses.
#
# Everything here is a count. No user ids, no chat ids, no text.
#
# How full the container has to be before it is worth saying so. 0.85 rather
# than 0.95: the point is to arrive before the OOM kill, not with it.
USAGE_MEMORY_WARN_RATIO = float(os.environ.get("USAGE_MEMORY_WARN_RATIO") or 0.85)
# The same for CPU: a window whose CPU seconds come to this share of the service's vCPUs.
USAGE_CPU_WARN_RATIO = float(os.environ.get("USAGE_CPU_WARN_RATIO") or 0.85)
# A window counts as a spike when it is this many times the median of the
# recent ones AND clears the floor. The floor is what stops "2 updates, then
# 12" from being an incident on a quiet bot -- which, on a bot this quiet, is
# most of the time. Both sides leave out messages read in groups (3.0.0): a
# bot in a group sees all of its chatter, which is no sign of a launch or a
# script, and a chatty group in the median would hide a real spike. A median
# of 0 is the usual case on a quiet bot, whose windows are mostly empty, so
# then the floor alone decides; until 3.0.0 a median of 0 meant no alarm at
# all, and only group chatter ever lifted DownloaderBot's above it.
USAGE_SPIKE_FACTOR = float(os.environ.get("USAGE_SPIKE_FACTOR") or 6.0)
USAGE_SPIKE_FLOOR = int(os.environ.get("USAGE_SPIKE_FLOOR") or 60)
# Distinct people in thirty days, past which the operator is told once. Not a
# limit and nothing is refused; it is the number that means "the smallest
# plan that fits may no longer be the smallest plan that fits".
USAGE_MONTHLY_USERS_WARN = int(os.environ.get("USAGE_MONTHLY_USERS_WARN") or 400)
# How long a host waits for silence before it stops charging for a container.
# Railway sleeps a service after roughly five minutes with no *outbound*
# traffic, so a gap between updates is only worth anything from the five-minute
# mark onwards -- which is why this is subtracted from every gap rather than
# the gaps simply being added up. Nothing in the bots sleeps yet; this measures
# what sleeping *would* have saved, so the decision is made on this family's
# own traffic rather than on a guess.
SLEEP_AFTER_SECONDS = int(os.environ.get("SLEEP_AFTER_SECONDS") or 300)
# A window where more than this fraction of the jobs failed is worth being told
# about -- a job being a conversion, a download, a pack edit: whatever the bot
# is for. The floor is again what stops one failure out of one being an
# outage.
USAGE_FAILURE_WARN_RATIO = float(os.environ.get("USAGE_FAILURE_WARN_RATIO") or 0.5)
USAGE_FAILURE_FLOOR = int(os.environ.get("USAGE_FAILURE_FLOOR") or 4)
# How many recent windows the spike test compares against, and how long an
# alarm of one kind stays quiet after firing.
_USAGE_WINDOW_MEMORY = 24
_ALARM_QUIET_SECONDS = {"memory": 3600, "spike": 3600, "monthly_users": 86400,
                        "failures": 1800, "cpu": 3600}

_usage_updates = 0
_usage_group_messages = 0
_usage_users: set[int] = set()
_usage_recent: "deque[int]" = deque(maxlen=_USAGE_WINDOW_MEMORY)
_usage_recent_served: "deque[int]" = deque(maxlen=_USAGE_WINDOW_MEMORY)
_usage_alarmed: dict[str, float] = {}
# The gap clock. monotonic() rather than time(): this measures a duration, and
# a clock that can be stepped by NTP would make one negative. The last update
# is the real one, never moved at a window's end; the window's own start is
# what keeps each window to its own share of a long quiet stretch.
_usage_last_update = time.monotonic()
_usage_window_start = _usage_last_update
_usage_sleepable = 0.0
_usage_max_gap = 0.0
_usage_jobs_ok = 0
_usage_jobs_failed = 0


# How much of this window, up to `now`, the host would have been asleep
# for: the quiet since the last update, from SLEEP_AFTER_SECONDS into it,
# and only the part of that inside this window.
def _asleep_in_window(now: float) -> float:
    return max(0.0, now - max(_usage_last_update + SLEEP_AFTER_SECONDS, _usage_window_start))


# One update happened. Called from track_activity, so it is on the path
# of every update there is -- it adds an int to a set and increments a
# couple of counters, and must never do anything more expensive than that.
# `group` marks a message read in a group: still an update in the stored
# window (and a sign the host is awake), but kept out of the spike test.
def note_usage_update(user_id: int | None, group: bool = False) -> None:
    global _usage_updates, _usage_group_messages, _usage_last_update, _usage_sleepable, _usage_max_gap
    counted = not is_not_counted(user_id)
    if counted:
        _usage_updates += 1
        if group:
            _usage_group_messages += 1
        else:
            note_account(user_id, "updates")
        note_stat("updates_from", "group" if group else "private")
    now = time.monotonic()
    gap = now - _usage_last_update
    _usage_sleepable += _asleep_in_window(now)
    _usage_last_update = now
    _usage_max_gap = max(_usage_max_gap, gap)
    if counted and user_id is not None and len(_usage_users) < 10000:
        _usage_users.add(user_id)


# One unit of the thing this bot is for finished -- a conversion, a
# download, a pack edit. Two counters and nothing else.
#
# What is deliberately NOT here: what was converted, which link, whose it
# was, or why it failed. The question this answers is "is the bot still
# working", and that needs a ratio, not a record. Per-route detail already
# lives where it belongs -- DownloaderBot's provider health, and every
# bot's error log.
def note_job(ok: bool) -> None:
    global _usage_jobs_ok, _usage_jobs_failed
    if ok:
        _usage_jobs_ok += 1
    else:
        _usage_jobs_failed += 1


# distinct keys between two flushes, "other" included
TAP_MAX_KEYS = 150
_TAP_FIRST = re.compile(r"[a-z][a-z0-9_]{0,23}")
_TAP_SECOND = {
    "help": re.compile(r"full|brief"),
    "helpdet": re.compile(r"convert|recharge|balance|download|settings|newpack|addsticker|import|link|export|which"),
    "setlang": re.compile(r"[a-z]{2,3}"),
    "erasedata": re.compile(r"yes|no"),
    "donatefiat": re.compile(r"[A-Za-z]{3}"),
    "donatecustom": re.compile(r"[A-Za-z]{3}"),
    "caption": re.compile(r"on|off"),
    "lossless": re.compile(r"on|off"),
    "large": re.compile(r"[a-z]{1,10}"),
    "merge": re.compile(r"pdf|zip"),
    "convfmt": re.compile(r"[a-z0-9]{1,10}"),
    "fmtcat": re.compile(r"[a-z_]{1,16}"),
    "aq_export": re.compile(r"pick|copy|doc|cancel"),
    "anonlink": re.compile(r"toggle|newlink"),
    "confirmremove": re.compile(r"yes|no"),
}
_MANAGER_BOT_ID = "managerbot"
_taps: "dict[str, int]" = {}


# The key under which a tap of a button with this callback data is counted.
# Pure. The button's name, plus its choice for the buttons that offer a fixed
# list of them ("help:full", "setlang:uz"); "other" for anything that is not
# shaped like a button's name.
def tap_key(data) -> str:
    if not isinstance(data, str):
        return "other"
    parts = data.split(":", 2)
    first = parts[0]
    if _TAP_FIRST.fullmatch(first) is None:
        return "other"
    if len(parts) < 2:
        return first
    second = parts[1]
    if first == "donate":
        # The Stars menu is a fixed list of amounts; only those are kept.
        return f"donate:{second}" if second in {str(amount) for amount in DONATE_STAR_OPTIONS} else first
    pattern = _TAP_SECOND.get(first)
    if pattern is not None and pattern.fullmatch(second) is not None:
        return f"{first}:{second}"
    return first


# The operator's own accounts are left out of every count here (2.1.7) -- button taps, the daily
# totals and the usage samples' updates and people: ADMIN_ID (and each bot's *_ADMIN_ID) plus
# STATS_IGNORE_IDS, a comma-separated list for any other account of the operator's. track_activity, first for
# every update, says whose update this is; tasks the update starts (a conversion) inherit that.
# Activity records stay as they are: broadcasts to "recently active" people read them.
_not_counted: "contextvars.ContextVar[bool]" = contextvars.ContextVar("mumu_not_counted", default=False)
_not_counted_ids: "frozenset[int] | None" = None


def not_counted_ids() -> "frozenset[int]":
    global _not_counted_ids
    if _not_counted_ids is None:
        ids = set()
        for name, value in os.environ.items():
            if name in ("ADMIN_ID", "STATS_IGNORE_IDS") or name.endswith("_ADMIN_ID"):
                for word in re.split(r"[\s,]+", value or ""):
                    if word.lstrip("-").isdigit():
                        ids.add(int(word))
        _not_counted_ids = frozenset(ids)
    return _not_counted_ids


def is_not_counted(user_id) -> bool:
    try:
        return user_id is not None and int(user_id) in not_counted_ids()
    except (TypeError, ValueError):
        return False


# Count one tap (or one event, for the bots that count things that are not
# callbacks) under `key`. No I/O; never raises. At most TAP_MAX_KEYS distinct keys
# between two flushes: past that a new key is counted as "other".
def note_tap(key: str) -> None:
    if _not_counted.get():
        return
    try:
        if key in _taps:
            _taps[key] += 1
        elif key != "other" and len(_taps) < TAP_MAX_KEYS - (0 if "other" in _taps else 1):
            _taps[key] = 1
        else:
            _taps["other"] = _taps.get("other", 0) + 1
    except Exception:
        pass


# Anonymous counts for infographics (family_link.record_stats): what was done,
# never who, never finer than a day. Written with the usage sample, like taps.
STAT_MAX_KEYS = 300
_stats: "dict[tuple, int]" = {}


# Count one thing done -- note_stat("link_site", "tiktok") -- for today's
# anonymous totals. No I/O; never raises. Past STAT_MAX_KEYS distinct keys
# between two flushes, a new key is counted as its metric's "other".
def note_stat(metric: str, key: str, n: int = 1) -> None:
    if _not_counted.get():
        return
    try:
        item = (str(metric), str(key or "other"))
        if item in _stats:
            _stats[item] += n
        elif len(_stats) < STAT_MAX_KEYS:
            _stats[item] = n
        else:
            _stats[(item[0], "other")] = _stats.get((item[0], "other"), 0) + n
    except Exception:
        pass


# ---- The technical survey (3.1.0) ----
# Numbers to tune the limits and the machine by (the operator, 2026-12-25): how much one account uses in a day
# at most, how the traffic divides between groups and private chats, how big files are and how long they
# take. Totals and daily maxima only, in the same table as the counts above; ManagerBot's /survey reads them.
#
# Which account it was is never written down: today's per-account tallies are kept in this process's memory,
# and only the day's largest of each, and how many accounts were light and heavy, reach the database. A
# restart starts the day's tallies again, so a day with one can read low.
ACCOUNT_BUCKETS = (1, 3, 9, 19, 39)
_account_day = None
_accounts: "dict[str, dict[int, int]]" = {}
# the finished days' numbers, until they are written: (day, maxima, counts)
_account_days: list = []


def _utc_today():
    return datetime.now(timezone.utc).date()


# The label of the bucket a number falls in: "<=5", "<=15" ... ">180" with (5, 15, ... 180).
def bucket(n: float, edges) -> str:
    return next((f"<={edge}" for edge in edges if n <= edge), f">{edges[-1]}")


# At the first note after midnight (UTC): what yesterday came to, and how many accounts were light and heavy.
def _new_account_day() -> None:
    global _account_day
    today = _utc_today()
    if today == _account_day:
        return
    if _accounts:
        counts = Counter((f"accounts_by_{what}", bucket(n, ACCOUNT_BUCKETS)) for what, tally in _accounts.items()
                         if not what.startswith("kb_") for n in list(tally.values()))
        _account_days.append((_account_day, _account_maxima(), dict(counts)))
        _accounts.clear()
    _account_day = today


def _account_maxima() -> "dict[str, int]":
    return {what: max(list(tally.values())) for what, tally in list(_accounts.items()) if tally}


# One account did `n` of `what` ("downloads", "kb_out", ...). No I/O; never raises.
def note_account(user_id, what: str, n: int = 1) -> None:
    if user_id is None or n <= 0 or _not_counted.get() or is_not_counted(user_id):
        return
    try:
        _new_account_day()
        tally = _accounts.setdefault(what, {})
        if user_id in tally or len(tally) < 20000:
            tally[user_id] = tally.get(user_id, 0) + int(n)
    except Exception:
        pass


# Blocking. The day's maxima so far, and the finished days' in full.
def _flush_accounts_now() -> None:
    _new_account_day()
    while _account_days:
        day, maxima, counts = _account_days[0]
        family_link.record_maxima(maxima, day)
        family_link.record_stats(counts, day)
        _account_days.pop(0)
    family_link.record_maxima(_account_maxima())


def take_stats() -> "dict[tuple, int]":
    global _stats
    stats, _stats = _stats, {}
    return stats


def _flush_stats_now(stats: "dict | None" = None) -> None:
    stats = take_stats() if stats is None else stats
    try:
        family_link.record_stats(stats)
        _flush_accounts_now()
    except Exception as exc:
        logging.getLogger(__name__).debug("Stats not written (%s)", type(exc).__name__)


# The counts so far, and a fresh start. Called on the event loop, where
# note_tap runs, so no tap lands in the dict being written.
def take_taps() -> "dict[str, int]":
    global _taps
    taps, _taps = _taps, {}
    return taps


# Count the button this update is a tap of, if it is one. Cannot raise and
# cannot wait: it is on the path of every update.
def _count_tap(update) -> None:
    try:
        query = update.callback_query
        data = query.data if query is not None else None
        if isinstance(data, str) and family_link._bot_id != _MANAGER_BOT_ID:  # noqa: SLF001
            note_tap(tap_key(data))
    except Exception:
        pass


def _alarm_due(kind: str) -> bool:
    now = time.time()
    if now - _usage_alarmed.get(kind, 0) < _ALARM_QUIET_SECONDS.get(kind, 3600):
        return False
    _usage_alarmed[kind] = now
    return True


# The CPU reading at the last sample: (cpu_seconds, time.monotonic()). cpu_seconds is a running
# total since the process, or the service, started, so a window's own CPU is the difference
# between two samples.
_usage_cpu_last: "tuple[float, float] | None" = None


# (CPU seconds used, seconds elapsed) since the previous sample, or None for the first
# sample, for a reading that is missing, or for a total that went down (a restart began
# it again). Called once per window.
def _cpu_window(numbers: dict) -> "tuple[float, float] | None":
    global _usage_cpu_last
    cpu = numbers.get("cpu_seconds")
    now = time.monotonic()
    last, _usage_cpu_last = _usage_cpu_last, (None if cpu is None else (cpu, now))
    if cpu is None or last is None or cpu < last[0] or now <= last[1]:
        return None
    return cpu - last[0], now - last[1]


def _median(values) -> float:
    ordered = sorted(values)
    if not ordered:
        return 0.0
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return float(ordered[middle])
    return (ordered[middle - 1] + ordered[middle]) / 2


# One line for /status: what the recent windows looked like, so the
# number above it has something to be compared with.
def usage_trend_line() -> str:
    if not _usage_recent:
        return ""
    quiet = int(time.monotonic() - _usage_last_update)
    return (f"Recent: {sum(_usage_recent)} update(s) over the last "
            f"{len(_usage_recent)} window(s) of {USAGE_SAMPLE_MINUTES} min · "
            f"quiet for {quiet // 60}m {quiet % 60}s")


# Distinct people in the last thirty days, if this bot's db can say.
def _monthly_users() -> int | None:
    counter = getattr(db, "count_active_users_since", None)
    if counter is None:
        return None
    try:
        return counter(datetime.now(timezone.utc) - timedelta(days=30))
    except Exception:
        return None


# Blocking; runs in the same thread as the sample write.
def _check_usage_alarms(numbers: dict, updates: int, users: int,
                        jobs_ok: int = 0, jobs_failed: int = 0, group: int = 0) -> None:
    jobs = jobs_ok + jobs_failed
    if (jobs >= USAGE_FAILURE_FLOOR
            and jobs_failed / jobs >= USAGE_FAILURE_WARN_RATIO
            and _alarm_due("failures")):
        family_link.report_event(
            "warning" if jobs_ok else "error", "job_failures",
            f"{jobs_failed} of {jobs} job(s) failed in the last "
            f"{USAGE_SAMPLE_MINUTES} min"
            + ("." if jobs_ok else " -- none succeeded."),
            "A job is whatever this bot is for: a conversion, a download, a pack "
            "edit. All of them failing usually means something outside the bot "
            "stopped answering rather than something inside it breaking.",
        )
    ceiling = numbers.get("ceiling_mb")
    peak = numbers.get("peak_rss_mb")
    if ceiling and peak and peak >= ceiling * USAGE_MEMORY_WARN_RATIO and _alarm_due("memory"):
        family_link.report_event(
            "warning", "memory_headroom",
            f"Memory peaked at {peak} MB of {ceiling} MB allowed "
            f"({peak / ceiling:.0%} of the limit).",
            "Crossing the limit is an out-of-memory kill rather than a slow reply. "
            "Either something is holding more than it should, or this service has "
            "outgrown its plan.",
        )
    # CPU, only where the reading is the service's own: the cgroup's counters, or this process
    # when it holds every bot. And only from the one bot that reports memory (the others
    # have it blanked), so a service is not told about five times.
    window = numbers.get("cpu_window")
    if (window and numbers.get("rss_mb") is not None
            and (numbers.get("scope") == "service" or resources.holds_whole_service())):
        used, seconds = window
        limit = resources.cpu_limit()
        if seconds > 0 and used / seconds >= USAGE_CPU_WARN_RATIO * limit and _alarm_due("cpu"):
            family_link.report_event(
                "warning", "cpu_busy",
                f"CPU: this service used {used / seconds:.1f} of its {limit:g} vCPU over the "
                f"last {round(seconds / 60)} minutes.",
                "Busy for this long means conversions or downloads are queueing for the "
                "processor, and everybody's work slows down together. Either something is "
                "spinning, or this service has outgrown its plan.",
            )

    # The spike test compares what people sent the bot, not what it read in groups, against
    # the same measure of the recent windows (_usage_recent_served). The stored window still
    # counts every update, as before, since the quiet check before a deploy reads it.
    served = updates - group
    baseline = _median(_usage_recent_served)
    if (served >= USAGE_SPIKE_FLOOR
            and served >= baseline * USAGE_SPIKE_FACTOR and _alarm_due("spike")):
        usual = (f"against a recent median of {baseline:.0f}" if baseline
                 else "where most recent windows had none")
        family_link.report_event(
            "warning", "activity_spike",
            f"{served} updates from {users} person(s) in {USAGE_SAMPLE_MINUTES} min, {usual}."
            + (f" Group messages read besides: {group}." if group else ""),
            "Could be a launch and could be one script. /status and the usage table "
            "have the shape of it. Messages in groups are not counted here: the bot "
            "reads every one of them, and they say nothing about how many people use it.",
        )

    monthly = _monthly_users()
    if monthly is not None and monthly >= USAGE_MONTHLY_USERS_WARN and _alarm_due("monthly_users"):
        family_link.report_event(
            "warning", "monthly_users",
            f"{monthly} distinct people used this bot in the last 30 days, "
            f"past the {USAGE_MONTHLY_USERS_WARN} mark.",
            "Nothing is refused and nothing is broken. It is the number that decides "
            "whether the plan this runs on is still the right one.",
        )


# One window: write the row, then decide whether to say anything.
#
# The counters are taken and reset first, so a slow database cannot make
# the next window count this one's updates twice. `taps` is the button counts
# of the window, swapped out by the job on the event loop (take_taps); a
# caller that has none takes them here.
def _sample_usage_now(taps: "dict[str, int] | None" = None) -> None:
    global _usage_updates, _usage_users, _usage_group_messages
    updates, users, group = _usage_updates, len(_usage_users), _usage_group_messages
    _usage_updates, _usage_users, _usage_group_messages = 0, set(), 0
    numbers = footprint_numbers()
    global _usage_sleepable, _usage_max_gap, _usage_jobs_ok, _usage_jobs_failed
    # The window ends with a gap in progress. Its share of this window is
    # counted now, and the next window counts from here -- so a bot quiet for
    # six hours reports each window's own part of it, not six hours in one.
    # The gap itself goes on: the host would have gone to sleep once, five
    # minutes in, not again at the start of every window. (Until 2.0.0 the
    # clock was restarted here, and a bot quiet for days read as 67% asleep.)
    global _usage_window_start
    now = time.monotonic()
    trailing = now - _usage_last_update
    sleepable = int(_usage_sleepable + _asleep_in_window(now))
    max_gap = int(max(_usage_max_gap, trailing))
    jobs_ok, jobs_failed = _usage_jobs_ok, _usage_jobs_failed
    _usage_sleepable, _usage_max_gap = 0.0, 0.0
    _usage_jobs_ok, _usage_jobs_failed = 0, 0
    _usage_window_start = now
    numbers["cpu_window"] = _cpu_window(numbers)
    # What the host bills is the memory with the cached files in it (main.py keeps those low); the row
    # below has it without them. Sums over the day's samples: the average is one over the other.
    if numbers["rss_mb"] is not None:
        note_stat("memory_mb", "used", numbers["rss_mb"])
        note_stat("memory_mb", "cached_files", resources.memory_cache_mb() or 0)
        note_stat("memory_mb", "samples")
    try:
        family_link.record_usage(
            USAGE_SAMPLE_MINUTES, numbers["rss_mb"], numbers["peak_rss_mb"],
            numbers["ceiling_mb"], numbers["cpu_seconds"], updates, users,
            sleepable, max_gap, jobs_ok, jobs_failed,
        )
    except Exception:
        logging.getLogger(__name__).debug("Usage sample not written", exc_info=True)
    # The button counts ride with the sample. Like the job counts above they were
    # taken before the write, and if the write fails they are not put back: one
    # window of counts is lost, which a count of taps can afford. The log says
    # what kind of failure and nothing else.
    if taps is None:
        taps = take_taps()
    try:
        family_link.record_taps(taps)
    except Exception as exc:
        logging.getLogger(__name__).debug("Button taps not written (%s)", type(exc).__name__)
    _flush_stats_now()
    try:
        _check_usage_alarms(numbers, updates, users, jobs_ok, jobs_failed, group)
    except Exception:
        logging.getLogger(__name__).debug("Usage alarm check failed", exc_info=True)
    _usage_recent.append(updates)
    _usage_recent_served.append(updates - group)
    resources.reset_memory_peak()


async def _usage_sample_job(context) -> None:
    # Swapped out here, on the event loop where the taps are counted, and written
    # in the same thread hop as the usage row.
    taps = take_taps()
    await asyncio.to_thread(_sample_usage_now, taps)


def build_status_text(start_time: datetime, users_last_hour: int, users_since_start: int) -> str:
    now = datetime.now(timezone.utc)
    uptime = now - start_time
    days, rem = divmod(int(uptime.total_seconds()), 86400)
    hours, rem = divmod(rem, 3600)
    minutes, _ = divmod(rem, 60)
    uptime_str = f"{days}d {hours}h {minutes}m" if days else f"{hours}h {minutes}m"
    return "\n".join([
        "📊 Status",
        f"Version: {family_link.LABEL} (commands as of {family_link.VERSION})",
        f"Started: {start_time.strftime('%Y-%m-%d %H:%M:%S UTC')} ({uptime_str} ago)",
        f"Hosted: {detect_host_environment()}",
        f"Active users (last hour): {users_last_hour}",
        f"Active users (since this start): {users_since_start}",
        process_footprint(),
        "",
        error_summary(),
    ])


PER_USER_WAITING_MAX = int(os.environ.get("PER_USER_WAITING_MAX") or 24)

# ---- One person's update never holds up another's ----
# python-telegram-bot handles updates one at a time unless told otherwise, and a bot whose
# handler downloads a 2000 MB file or waits for a probe makes everybody else wait for it.
# This lets updates of different people run at the same time and keeps each person's own
# in the order they arrived -- which an album, whose parts are separate messages that build
# on each other, needs. One person may have PER_USER_WAITING_MAX updates waiting; past that
# their new ones are dropped and counted (never a successful payment: must_keep), so one
# person cannot queue up without end.
#
# And a crowd never holds more than UPDATES_IN_MEMORY_MAX updates in one bot's memory -- in its
# queue, waiting their person's turn, or being handled (UpdateQueue); past that, polling waits
# and the rest stay at Telegram, which keeps them 24 hours and hands them over in order. Measured
# 2026-11-09, five bots in one process, 2,000 people sending 20,000 commands at once: without a
# bound python-telegram-bot made a task of every update the moment it was fetched, the process
# went from 94 to 399 MB, and stayed there once it was over -- Python's allocator keeps the arenas
# the few surviving objects are scattered over. With 256: 170 MB, and the crowd was answered a
# little sooner; 200 people at once cost the same as before (134 MB). 0 switches the bound off.
UPDATES_IN_MEMORY_MAX = int(os.environ.get("UPDATES_IN_MEMORY_MAX") or 256)


# The updates of the same person (or chat) as `update` still waiting their turn behind it,
# when the bot runs PerUserUpdateProcessor; [] otherwise.
def waiting_updates(application, update) -> list:
    processor = getattr(application, "update_processor", None)
    if not isinstance(processor, PerUserUpdateProcessor):
        return []
    key = PerUserUpdateProcessor.key_of(update)
    return processor.waiting(key) if key is not None else []


# python-telegram-bot's queue of fetched updates, which holds polling back while this bot
# already has `limit` updates in memory: in the queue, or with `processor` (waiting their turn
# or being handled). See UPDATES_IN_MEMORY_MAX for why.
#
# python-telegram-bot's fetcher takes every update off this queue at once and makes a task of
# it, so the queue alone cannot bound anything: the count that matters is queue + processor.
# The polling loop puts the updates of one getUpdates answer (at most 100) one by one, so the
# bound can be passed by at most one answer's worth. Only updates wait: python-telegram-bot's
# stop signal, and anything else that is not an Update, goes in at once.
class UpdateQueue(asyncio.Queue):
    def __init__(self, processor: "PerUserUpdateProcessor", limit: int):
        super().__init__()
        self.processor, self.limit = processor, limit
        self.held_back = 0

    def full_now(self) -> bool:
        return self.qsize() + self.processor.in_flight >= self.limit

    async def put(self, item) -> None:
        if self.limit > 0 and isinstance(item, Update) and self.full_now():
            self.held_back += 1
            while self.full_now():
                self.processor.done.clear()
                if not self.full_now():
                    break
                try:
                    # A timeout too, so that a missed signal costs a second, never a stall.
                    await asyncio.wait_for(self.processor.done.wait(), timeout=1.0)
                except asyncio.TimeoutError:
                    pass
        await super().put(item)


def per_user_updates(builder, prefix: str):
    if (os.environ.get(f"{prefix}_CONCURRENT_UPDATES") or "").strip().lower() in ("0", "off", "false", "no"):
        return builder
    processor = PerUserUpdateProcessor()
    builder = builder.concurrent_updates(processor)
    if UPDATES_IN_MEMORY_MAX > 0:
        builder = builder.update_queue(UpdateQueue(processor, UPDATES_IN_MEMORY_MAX))
    return builder


# Updates with the same key run one at a time, in the order they arrived; updates with
# different keys run at the same time. The key is the person (`effective_user.id`), else the
# chat (`effective_chat.id`); an update with neither runs at once, unordered.
#
# The order is the order python-telegram-bot started them in: it starts one task per update
# in the order it takes them from its queue, and each task takes the lock of its key with
# nothing awaited before it, so the locks (first come, first served) are taken in that order.
# `max_concurrent_updates` is large on purpose: waiting is cheap, and a small number would let
# one person's queued updates take every slot.
class PerUserUpdateProcessor(BaseUpdateProcessor):
    def __init__(self, max_concurrent_updates: int = 4096, waiting_max: int = PER_USER_WAITING_MAX):
        super().__init__(max_concurrent_updates)
        # key -> [lock, number of updates holding or waiting for it]; dropped at zero.
        self._locks: "dict[tuple, list]" = {}
        # key -> the updates still waiting their turn, oldest first (waiting()); dropped when empty.
        self._waiting: "dict[tuple, list]" = {}
        self.waiting_max = waiting_max
        self.dropped = 0
        # Updates between arriving here and being done, and a signal each time one is done:
        # what UpdateQueue holds polling back by.
        self.in_flight = 0
        self.done = asyncio.Event()

    @staticmethod
    def key_of(update) -> "tuple | None":
        try:
            if getattr(update, "pre_checkout_query", None) is not None:
                return None
            user = getattr(update, "effective_user", None)
            if user is not None and getattr(user, "id", None) is not None:
                return ("user", user.id)
            chat = getattr(update, "effective_chat", None)
            if chat is not None and getattr(chat, "id", None) is not None:
                return ("chat", chat.id)
        except Exception:
            pass
        return None

    async def do_process_update(self, update, coroutine) -> None:
        self.in_flight += 1
        try:
            await self._process_in_turn(update, coroutine)
        finally:
            self.in_flight -= 1
            self.done.set()

    async def _process_in_turn(self, update, coroutine) -> None:
        key = self.key_of(update)
        if key is None:
            await coroutine
            return
        entry = self._locks.get(key)
        if entry is None:
            entry = self._locks[key] = [asyncio.Lock(), 0]
        if self.waiting_max and entry[1] > self.waiting_max and not self.must_keep(update):
            self.dropped += 1
            if self.dropped == 1 or self.dropped % 100 == 0:
                logging.getLogger(__name__).warning(
                    "One person has more than %d updates waiting; extras are dropped (%d so far).",
                    self.waiting_max, self.dropped)
            close = getattr(coroutine, "close", None)
            if close is not None:
                close()
            return
        entry[1] += 1
        self._waiting.setdefault(key, []).append(update)
        started = False
        try:
            async with entry[0]:
                started = True
                self._unqueue(key, update)
                await coroutine
        finally:
            if not started:
                self._unqueue(key, update)
            entry[1] -= 1
            if entry[1] == 0 and self._locks.get(key) is entry:
                del self._locks[key]
            if not started:
                # Stopped while waiting its turn: the update's coroutine was never awaited.
                close = getattr(coroutine, "close", None)
                if close is not None:
                    close()

    # The updates of `key` still waiting their turn behind the one running, oldest first:
    # StickerBot counts a run of pictures from them (its _queued_items).
    def waiting(self, key) -> list:
        return list(self._waiting.get(key, ()))

    def _unqueue(self, key, update) -> None:
        queued = self._waiting.get(key)
        if queued is None:
            return
        for n, item in enumerate(queued):
            if item is update:
                del queued[n]
                break
        if not queued:
            del self._waiting[key]

    @staticmethod
    def must_keep(update) -> bool:
        message = getattr(update, "message", None)
        return getattr(message, "successful_payment", None) is not None

    async def initialize(self) -> None:
        pass

    async def shutdown(self) -> None:
        pass
