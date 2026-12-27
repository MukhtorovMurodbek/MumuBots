# Inline mode: the bot's name and a link typed in any chat, even one the bot is not in, puts the video there.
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
