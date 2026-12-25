# Inline mode (3.1.0): the bot's name and a link typed in any chat, even one the bot is not in, puts the
# video there. Asked for on 2026-12-25: under a channel's post the choice was to save the video and send it
# again, or to send the bare link. bot.py has the Telegram part ("Inline mode" there); this file has the
# answers and the rules.
#
# - **A post sent before** (sent_files.py) is offered as the video itself and lands at once.
# - **Any other** is offered as a line, "Downloading…" with the link. Once it is picked, Telegram says so
#   (inline feedback, which has to be on in BotFather, at 100%) and the bot fetches the post and turns that
#   line into the video. If it cannot, the line becomes the bare link, so it is never less than what the
#   person would have sent without the bot. Telegram names the message to the bot only when it carries a
#   button, so the line has one, to the bot's own chat.
# - **A new file cannot be uploaded into such a message**, only one Telegram has already. So the file is
#   first sent, silently, to a chat of the operator's (STORE_CHAT, else the first operator's own chat with
#   the bot), and deleted there as soon as it has been used.
# - **One file a message.** Of an album the first is sent, with a line that says how many there are.
# - **Ordinary downloads only**: the free limits of whoever sends it, 48 MB, and the same allowance an hour
#   and a day. No large downloads, no choice of quality.
# - **PREMIUM_ONLY**: a site for premium users only, that is, anybody who has donated (the operator,
#   2026-12-25). It is the one that is off in groups until somebody turns it on, and Telegram does not say
#   which chat a person is typing in, so a group's settings cannot be asked.
# - **Nothing happens until inline mode is turned on in BotFather**: Telegram sends a bot no inline queries
#   before that.
import os

from telegram import (InlineKeyboardButton, InlineKeyboardMarkup, InlineQueryResultArticle,
                      InlineQueryResultCachedMpeg4Gif, InlineQueryResultCachedPhoto, InlineQueryResultCachedVideo,
                      InlineQueryResultsButton, InputMediaAnimation, InputMediaPhoto, InputMediaVideo,
                      InputTextMessageContent, LinkPreviewOptions)
from telegram.constants import ParseMode

import i18n
import platforms

ENABLED = (os.environ.get("DBOT_INLINE") or "on").strip().lower() not in ("off", "0", "no", "false")
STORE_CHAT = int(os.environ.get("DBOT_INLINE_CHAT") or 0)
PREMIUM_ONLY = frozenset({platforms.UNADVERTISED})
# How long a stored post may be looked for before the ordinary line is offered instead, and how long
# Telegram may repeat an answer to the same person without asking.
LOOK_SECONDS = 4.0
CACHE_SECONDS = 5
# result ids: which of the two was picked
KEPT, FETCH = "kept", "fetch"
_NO_PREVIEW = LinkPreviewOptions(is_disabled=True)


# The button above the results, which opens the bot's chat: what to type, or why nothing is offered.
def hint(lang: str, key: str) -> InlineQueryResultsButton:
    return InlineQueryResultsButton(i18n.t(lang, key), start_parameter="inline")


def line_result(lang: str, url: str, username: str) -> InlineQueryResultArticle:
    return InlineQueryResultArticle(
        FETCH, i18n.t(lang, "inline_send_title"),
        InputTextMessageContent(f"{i18n.t(lang, 'inline_fetching')}\n{url}", link_preview_options=_NO_PREVIEW),
        description=i18n.t(lang, "inline_send_about"),
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(f"⬇️ @{username}", url=f"https://t.me/{username}")]]))


# A post kept as one file, as a result that is that file; None for an album or a kind that cannot be one.
def kept_result(lang: str, pairs, caption: "str | None"):
    if not pairs or len(pairs) != 1:
        return None
    kind, file_id = pairs[0]
    common = {"caption": caption, "parse_mode": ParseMode.HTML}
    title = i18n.t(lang, "inline_send_title")
    if kind == "video":
        return InlineQueryResultCachedVideo(KEPT, file_id, title, description=i18n.t(lang, "inline_kept_about"), **common)
    if kind == "photo":
        return InlineQueryResultCachedPhoto(KEPT, file_id, title=title, **common)
    if kind == "animation":
        return InlineQueryResultCachedMpeg4Gif(KEPT, file_id, title=title, **common)
    return None


def media(kind: str, file_id: str, caption: "str | None"):
    made = {"video": InputMediaVideo, "photo": InputMediaPhoto, "animation": InputMediaAnimation}[kind]
    return made(file_id, caption=caption, parse_mode=ParseMode.HTML)


# Where a file is uploaded to on its way: None when there is nowhere, and nothing can be fetched then.
def store_chat(admin_ids) -> "int | None":
    return STORE_CHAT or min(admin_ids, default=None)
