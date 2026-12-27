# The parts of AnonBot that need no Telegram.
import html
import os
import time
from collections import OrderedDict, deque

from telegram import (InputMediaAnimation, InputMediaAudio, InputMediaDocument, InputMediaPhoto,
                      InputMediaVideo)
from telegram.constants import MessageEntityType, ParseMode
from telegram.error import BadRequest

# Telegram's own ceilings, and a little room.
TEXT_LIMIT = 4096
CAPTION_LIMIT = 1024
SAFETY = 40


# Someone else's words, marked as theirs.
def quote(text: str) -> str:
    return f"<blockquote>{html.escape(text)}</blockquote>"


def words_of(message) -> str:
    kinds = [MessageEntityType.BLOCKQUOTE, MessageEntityType.EXPANDABLE_BLOCKQUOTE, MessageEntityType.ITALIC]
    if getattr(message, "text", None):
        found = message.parse_entities(kinds)
    elif getattr(message, "caption", None):
        found = message.parse_caption_entities(kinds)
    else:
        return ""
    return "\n".join(text for _, text in sorted(found.items(), key=lambda pair: pair[0].offset)).strip()


# `body` cut into pieces that will each survive escaping, preferring to break at a newline and then at a space.
def split_to_fit(body: str, first_budget: int, later_budget: int) -> list[str]:
    pieces: list[str] = []
    rest = body
    budget = first_budget
    while rest:
        if len(html.escape(rest)) <= budget:
            pieces.append(rest)
            break
        # Walk back from the largest slice that could possibly fit until the escaped form does.
        cut = budget
        while cut > 1 and len(html.escape(rest[:cut])) > budget:
            cut -= max(1, (len(html.escape(rest[:cut])) - budget) // 4 + 1)
        window = rest[:cut]
        at = max(window.rfind("\n"), window.rfind(" "))
        if at > cut // 2:
            cut = at + 1
        pieces.append(rest[:cut].rstrip())
        rest = rest[cut:].lstrip()
        budget = later_budget
    return [p for p in pieces if p] or [body]


MSGS_PER_MINUTE = int(os.environ.get("ABOT_MSGS_PER_MINUTE", "20"))
NEW_CONV_COOLDOWN = int(os.environ.get("ABOT_NEW_CONV_COOLDOWN_SEC", "30"))
_MAX_TRACKED = 4096

_recent_messages: "OrderedDict[int, deque]" = OrderedDict()
_recent_opens: "OrderedDict[int, float]" = OrderedDict()


def _trim(store) -> None:
    while len(store) > _MAX_TRACKED:
        store.popitem(last=False)


# ---- Flood control ----
# An inbox link is meant to be posted somewhere public.
def message_allowed(user_id: int) -> int:
    if MSGS_PER_MINUTE <= 0:
        return 0
    now = time.monotonic()
    window = _recent_messages.setdefault(user_id, deque())
    _recent_messages.move_to_end(user_id)
    _trim(_recent_messages)
    while window and now - window[0] > 60:
        window.popleft()
    if len(window) >= MSGS_PER_MINUTE:
        return max(1, int(60 - (now - window[0])) + 1)
    window.append(now)
    return 0


# 0 if this person may open another conversation now, otherwise the whole seconds to wait.
def new_conversation_allowed(user_id: int) -> int:
    if NEW_CONV_COOLDOWN <= 0:
        return 0
    now = time.monotonic()
    last = _recent_opens.get(user_id)
    if last is not None and now - last < NEW_CONV_COOLDOWN:
        return max(1, int(NEW_CONV_COOLDOWN - (now - last)) + 1)
    _recent_opens[user_id] = now
    _recent_opens.move_to_end(user_id)
    _trim(_recent_opens)
    return 0


RELAYABLE_REACTIONS = (
    "❤", "👍", "👎", "🔥", "🥰", "👏", "😁", "🤔", "🤯", "😱", "🤬", "😢", "🎉", "🤩", "🤮", "💩",
    "🙏", "👌", "🕊", "🤡", "🥱", "🥴", "😍", "🐳", "❤‍🔥", "🌚", "🌭", "💯", "🤣", "⚡", "🍌", "🏆",
    "💔", "🤨", "😐", "🍓", "🍾", "💋", "🖕", "😈", "😴", "😭", "🤓", "👻", "👨‍💻", "👀", "🎃", "🙈",
    "😇", "😨", "🤝", "✍", "🤗", "🫡", "🎅", "🎄", "☃", "💅", "🤪", "🗿", "🆒", "💘", "🙉", "🦄",
    "😘", "💊", "🙊", "😎", "👾", "🤷‍♂", "🤷", "🤷‍♀", "😡",
)

# ---- Reactions ----
# A reaction on one bubble of a conversation is put on its twin in the other chat, by the bot. The requirement: the most
# important information has to be readable.
REACTION_NOTE_SECONDS = float(os.environ.get("ABOT_REACTION_NOTE_SECONDS", "8"))
REACTION_NOTE_EVERY_SECONDS = int(os.environ.get("ABOT_REACTION_NOTE_EVERY_SECONDS", "30"))
_reaction_notes: "OrderedDict[int, float]" = OrderedDict()


def _reaction_id(reaction) -> "tuple[str, str]":
    kind = getattr(reaction, "type", None) or "emoji"
    if kind == "emoji":
        return kind, getattr(reaction, "emoji", "") or ""
    if kind == "custom_emoji":
        return kind, getattr(reaction, "custom_emoji_id", "") or ""
    return kind, ""


# What to put on the twin, and which note the reactor needs, if any.
def pick_reaction(old, new) -> "tuple[list[str], str | None]":
    before = {_reaction_id(r) for r in old or ()}
    after = [_reaction_id(r) for r in new or ()]
    standard = [value for kind, value in after if kind == "emoji" and value]
    added = [(kind, value) for kind, value in after if (kind, value) not in before]
    added_standard = [value for kind, value in added if kind == "emoji" and value]
    if added_standard:
        chosen = [added_standard[-1]]
    else:
        chosen = standard[:1]
    note = None
    if any(kind != "emoji" for kind, _ in added):
        note = "reaction_not_passed"
    elif added_standard and len(standard) > 1:
        note = "reaction_one_only"
    return chosen, note


# True at most once per REACTION_NOTE_EVERY_SECONDS for one person.
def reaction_note_allowed(user_id: int) -> bool:
    now = time.monotonic()
    last = _reaction_notes.get(user_id)
    if last is not None and now - last < REACTION_NOTE_EVERY_SECONDS:
        return False
    _reaction_notes[user_id] = now
    _reaction_notes.move_to_end(user_id)
    _trim(_reaction_notes)
    return True


# The bot's own header, the person's own words as a quote, and the bot's own last line (how to answer).
def compose(header: "str | None", body: "str | None", footer: "str | None" = None) -> str:
    parts = []
    if header:
        parts.append(html.escape(header))
    if body:
        parts.append(quote(body))
    if footer:
        parts.append(html.escape(footer))
    return "\n".join(parts)


class EditTooLong(ValueError):
    pass


def _edited_media(message, caption: "str | None"):
    common = {"caption": caption, "parse_mode": ParseMode.HTML}
    if message.photo:
        return InputMediaPhoto(message.photo[-1].file_id, **common)
    if message.animation is not None:
        return InputMediaAnimation(message.animation.file_id, **common)
    if message.video is not None:
        return InputMediaVideo(message.video.file_id, **common)
    if message.audio is not None:
        return InputMediaAudio(message.audio.file_id, **common)
    if message.document is not None:
        return InputMediaDocument(message.document.file_id, **common)
    return None


# Carries an edit onto its one copy in the other chat.
async def edit_relayed(bot, message, to_chat_id, twin_id, header=None, reply_markup=None, footer=None) -> None:
    if message.text is not None:
        text = compose(header, message.text, footer)
        if len(text) > TEXT_LIMIT:
            raise EditTooLong()
        await bot.edit_message_text(chat_id=to_chat_id, message_id=twin_id, text=text,
                                    parse_mode=ParseMode.HTML, reply_markup=reply_markup)
        return
    caption = compose(header, message.caption, footer) or None
    if caption is not None and len(caption) > CAPTION_LIMIT:
        raise EditTooLong()
    media = _edited_media(message, caption)
    if media is not None:
        await bot.edit_message_media(chat_id=to_chat_id, message_id=twin_id, media=media,
                                     reply_markup=reply_markup)
        return
    await bot.edit_message_caption(chat_id=to_chat_id, message_id=twin_id, caption=caption,
                                   parse_mode=ParseMode.HTML, reply_markup=reply_markup)


# Delivers `message`'s content into `to_chat_id`.
async def relay_content(
    bot, message, to_chat_id,
    reply_to_message_id=None, reply_markup=None, header=None, footer=None,
):

    async def _send_text(text, reply_to, markup):
        try:
            return await bot.send_message(
                chat_id=to_chat_id, text=text, reply_to_message_id=reply_to,
                reply_markup=markup, parse_mode=ParseMode.HTML,
            )
        except BadRequest as exc:
            if reply_to and "repl" in str(exc).lower():
                return await bot.send_message(
                    chat_id=to_chat_id, text=text, reply_markup=markup,
                    parse_mode=ParseMode.HTML,
                )
            raise

    async def _copy(reply_to, markup, caption=None):
        kwargs = {}
        if caption is not None:
            kwargs = {"caption": caption, "parse_mode": ParseMode.HTML}
        try:
            return await bot.copy_message(
                chat_id=to_chat_id,
                from_chat_id=message.chat_id,
                message_id=message.message_id,
                reply_to_message_id=reply_to,
                reply_markup=markup,
                **kwargs,
            )
        except BadRequest as exc:
            if reply_to and "repl" in str(exc).lower():
                return await bot.copy_message(
                    chat_id=to_chat_id, from_chat_id=message.chat_id,
                    message_id=message.message_id, reply_markup=markup, **kwargs,
                )
            raise

    header_cost = len(html.escape(header)) + 1 if header else 0
    # Kept free in every piece, since which one turns out to be the last is not known while cutting.
    footer_cost = len(html.escape(footer)) + 1 if footer else 0

    def _pieces(body: str, limit: int) -> list[str]:
        return split_to_fit(body, limit - header_cost - footer_cost - SAFETY, limit - footer_cost - SAFETY)

    # One piece of several: the header on the first, the footer on the last.
    def _piece(part: str, n: int, count: int) -> str:
        return compose(header if n == 0 else None, part, footer if n == count - 1 else None)

    if message.text is not None:
        parts = _pieces(message.text, TEXT_LIMIT)
        sent = []
        for n, part in enumerate(parts):
            # The header goes on the first bubble only, and the swipe line and the buttons on the last.
            sent.append(await _send_text(
                _piece(part, n, len(parts)),
                reply_to_message_id if n == 0 else None,
                reply_markup if n == len(parts) - 1 else None,
            ))
        return sent

    if message.caption is not None:
        composed = compose(header, message.caption, footer)
        if len(composed) <= CAPTION_LIMIT:
            return [await _copy(reply_to_message_id, reply_markup, caption=composed)]
        # Too long to ride along under the picture.
        parts = _pieces(message.caption, TEXT_LIMIT)
        sent = []
        for n, part in enumerate(parts):
            sent.append(await _send_text(
                _piece(part, n, len(parts)),
                reply_to_message_id if n == 0 else None,
                None,
            ))
        sent.append(await _copy(None, reply_markup))
        return sent

    sent = []
    if header:
        sent.append(await _send_text(compose(header, None, footer), reply_to_message_id, None))
        reply_to_message_id = None

    sent.append(await _copy(reply_to_message_id, reply_markup))
    return sent
