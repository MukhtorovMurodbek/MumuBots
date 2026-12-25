# Pure-ish logic for AnonBot -- StickerBot-family sibling #4 (see
# ARCHITECTURE.md). Same split as image_utils.py / convert_utils.py / video.py
# in the other bots: this file owns the parts that don't need to know about
# ApplicationBuilder/handlers, and bot.py owns the Telegram wiring.
#
# relay_content() delivers one message's content into another chat as a plain
# (non-forwarded) message, optionally as a native reply-to and/or with a header
# line, and optionally with buttons. It is the one piece that makes a reply
# "look like they actually replied" on the receiving end -- and it is also what
# lets either side's chat thread several simultaneous conversations via
# Telegram's native reply-quote instead of one flat, confusing feed.
#
# Everything a *person* wrote is relayed as a quote (Telegram's blockquote; italics until 3.1.0, and the
# operator asked for something that stands out more); everything the bot says for itself (headers, the
# swipe line, confirmations, prompts) stays plain. In a chat where both arrive in the same bubble stream,
# that one difference is what shows at a glance which words are somebody else's.
import html
import os
import time
from collections import OrderedDict, deque

from telegram import (InputMediaAnimation, InputMediaAudio, InputMediaDocument, InputMediaPhoto,
                      InputMediaVideo)
from telegram.constants import MessageEntityType, ParseMode
from telegram.error import BadRequest

# Telegram's own ceilings, and a little room. The limits are on the *parsed*
# text, so measuring the escaped-and-tagged string over-counts -- which is the
# direction to be wrong in: an occasional early split costs a second bubble,
# and getting it wrong the other way costs the message entirely. SAFETY covers quote()'s own tags (25).
TEXT_LIMIT = 4096
CAPTION_LIMIT = 1024
SAFETY = 40


# Someone else's words, marked as theirs. Escaped first: a guest who
# types <b>hi</b> should see <b>hi</b> arrive, not bold text, and should
# certainly not be able to close the tag this wraps them in.
def quote(text: str) -> str:
    return f"<blockquote>{html.escape(text)}</blockquote>"


# The other way round: the person's own words in a message this bot delivered, without its header and
# swipe line. They are what is quoted, or in italics in a message from before 3.1.0 (nothing else the bot
# relays carries either: a sender's formatting is not kept). "" for a message that holds nobody's words.
def words_of(message) -> str:
    kinds = [MessageEntityType.BLOCKQUOTE, MessageEntityType.EXPANDABLE_BLOCKQUOTE, MessageEntityType.ITALIC]
    if getattr(message, "text", None):
        found = message.parse_entities(kinds)
    elif getattr(message, "caption", None):
        found = message.parse_caption_entities(kinds)
    else:
        return ""
    return "\n".join(text for _, text in sorted(found.items(), key=lambda pair: pair[0].offset)).strip()


# `body` cut into pieces that will each survive escaping, preferring to
# break at a newline and then at a space.
#
# A header costs characters the sender never sees, so a guest who filled
# their message box exactly to Telegram's limit used to have the whole
# thing rejected -- and be told "Couldn't deliver that message: Message is
# too long", which reads as their fault. Splitting says everything they
# wrote, in the order they wrote it.
def split_to_fit(body: str, first_budget: int, later_budget: int) -> list[str]:
    pieces: list[str] = []
    rest = body
    budget = first_budget
    while rest:
        if len(html.escape(rest)) <= budget:
            pieces.append(rest)
            break
        # Walk back from the largest slice that could possibly fit until the
        # escaped form does, then back further to a sensible break.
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
# An inbox link is meant to be posted somewhere public, and until now nothing
# at all bounded how fast a stranger could write into it: Block was the only
# defence, and Block is per Telegram account. This is deliberately in memory
# rather than in the database -- one process polls for the bot, so there
# is exactly one counter to keep, and paying a round trip to a database in
# another continent on every message to enforce a per-minute limit would cost
# more than the limit saves. A redeploy forgets it, which is the right way to
# fail: the worst case is one burst getting through after a restart.
#
# 0 if this person may send now, otherwise the whole seconds to wait.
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


# 0 if this person may open another conversation now, otherwise the
# whole seconds to wait. Tapping a link is cheap for the tapper and costs
# the inbox holder a row and a notification each time.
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
# A reaction on one bubble of a conversation is put on its twin in the other
# chat, by the bot -- so it shows beside the bot's picture and says nothing
# about who reacted. Asked for on 2026-10-03 (a reaction put on a message in AnonBot should be visible to the other person), after a probe on TestBot showed that
# Telegram does tell a bot about reactions in its own private chats, whatever
# the Bot API's wording about administrators suggests.
#
# What a bot may react with is narrower than what a person may: one reaction
# per message, from the standard set below, never a custom emoji that is not
# already on the message (a Telegram Premium one, in practice), never a paid
# one. The list is Telegram's (Bot API 10.3, ReactionTypeEmoji) and is shown
# in /help; Telegram still has the last word, because a reaction it has added
# since is tried rather than refused, and one it has dropped comes back as
# REACTION_INVALID. Nothing matches against this list -- what is passed on is
# the exact emoji Telegram sent -- which is why it does not matter that four
# of these are written without the variation selector (U+FE0F) that
# python-telegram-bot's own list carries.
#
# How long the note about a reaction that could not be passed on stays up.
# Telegram's own pop-up -- the one a button tap can show -- only exists as an
# answer to a button, so a reaction cannot have one; a silent message that
# takes itself down again is the nearest thing a bot has. Eight seconds, not
# the few of a pop-up: it is two lines, it opens with what the reader has lost
# ("The other person won't see that reaction"), and somebody who reacted far
# up the chat has to scroll down to it first. The requirement: the most important information has to be readable.
REACTION_NOTE_SECONDS = float(os.environ.get("ABOT_REACTION_NOTE_SECONDS", "8"))
# And how often one person can be shown it, so a run of Premium reactions is
# one note rather than a note per tap.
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
#
# `old` and `new` are the person's reactions before and after, as Telegram
# sends them. The answer is a list of at most one emoji -- the bot shows
# one -- and an empty list means take the bot's reaction off. Of several
# standard reactions, the one just added is the one passed on, which is
# what the person was looking at when they tapped; taking one off passes on
# whichever standard one is left.
#
# The note is "reaction_not_passed" when what was just added cannot be shown
# at all (a custom emoji, a paid reaction), "reaction_one_only" when it can
# but the person now has more than one, and None otherwise.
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


# The bot's own header, the person's own words as a quote, and the bot's own last line (how to answer):
# shared by relay_content and edit_relayed so an edited copy looks exactly like the first one.
def compose(header: "str | None", body: "str | None", footer: "str | None" = None) -> str:
    parts = []
    if header:
        parts.append(html.escape(header))
    if body:
        parts.append(quote(body))
    if footer:
        parts.append(html.escape(footer))
    return "\n".join(parts)


# The edited message no longer fits in one message, so its single copy cannot take it.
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


# Carries an edit onto its one copy in the other chat (2.2.1). Text is edited as text. A photo, video,
# animation, audio or document is replaced through edit_message_media with the edited message's own file
# and caption, which also carries a swapped file; anything else (a voice message) has only its caption
# edited. The buttons are passed again: an edit without them would take them away.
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


# Delivers `message`'s content into `to_chat_id`, preserving whatever it
# is (text, photo, video, voice, sticker, document, ...) with no "Forwarded
# from" tag -- copy_message handles every content type Telegram lets a bot
# copy, so there is no need to branch on message.photo / message.video /
# etc. here, the way convert_bot's file handling does.
#
# Plain text gets its own path (send_message, not copy_message) purely so
# `header` can be prepended into the SAME bubble -- copy_message has no way
# to alter a text message's body. A captioned media message keeps one
# bubble too: copy_message *can* replace a caption, so the header and the
# quoted caption go together underneath it. Only media with no caption
# of its own needs the header as a separate line above.
#
# `reply_to_message_id` is what makes the delivered message show up as a
# genuine Telegram reply on the receiving end. If that anchor message was
# since deleted, Telegram rejects the whole send -- so this retries once
# without it rather than losing the message entirely.
#
# Returns the list of Message/MessageId objects actually sent, in send
# order (normally one; two for uncaptioned media with a header).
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
            # The header goes on the first bubble only, and the swipe line and the
            # buttons on the last, so a message split in three still reads as one.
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
        # Too long to ride along under the picture. The words go above it as
        # their own bubbles and the media follows, carrying the buttons --
        # which is the same shape uncaptioned media already uses, and beats
        # either truncating what somebody wrote or refusing the whole thing.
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
        # already visually anchored by the header line right above
        reply_to_message_id = None

    sent.append(await _copy(reply_to_message_id, reply_markup))
    return sent
