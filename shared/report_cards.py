# AnonBot's reports as the operator sees them, without either account.
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, InputFile, LinkPreviewOptions
from telegram.constants import ParseMode

# The family command ManagerBot takes a part with, and the one AnonBot takes a bar with.
SHOW, BAR = "showreport", "bar"
KINDS = ("photo", "video", "animation", "voice", "video_note", "audio", "document", "sticker")
_NO_CAPTION = ("video_note", "sticker")
_CAPTION_ROOM = 1000
SIDES = {"d": "the reported side", "r": "the reporter"}
BUTTONS = r"^aq_(ban|unban):\d+:[dr]$"


def keyboard(report_id: int, barred) -> InlineKeyboardMarkup:
    rows = []
    for side, label in SIDES.items():
        if side in barred:
            rows.append([InlineKeyboardButton(f"↩️ Lift the bar on {label}",
                                              callback_data=f"aq_unban:{report_id}:{side}")])
        else:
            rows.append([InlineKeyboardButton(f"🚫 Bar {label}", callback_data=f"aq_ban:{report_id}:{side}")])
    return InlineKeyboardMarkup(rows)


# (barring, the report's number, the side) of a pressed button or a bus command's fields.
def pressed(action: str, report_id: str, side: str) -> "tuple[bool, int, str] | None":
    if action not in ("ban", "unban") or not report_id.isdigit() or side not in SIDES:
        return None
    return action == "ban", int(report_id), side


# `file` is a file id in the bot that has it, or its bytes in the other one.
async def show(bot, chat_id: int, part: dict, file=None, file_name: "str | None" = None) -> None:
    kind, text = part.get("kind"), part["text"]
    markup = keyboard(part["report"], part["barred"]) if part.get("barred") is not None else None
    words = {"parse_mode": ParseMode.HTML, "reply_markup": markup}
    captioned = kind in KINDS and file is not None and kind not in _NO_CAPTION and len(text) <= _CAPTION_ROOM
    if not captioned:
        await bot.send_message(chat_id=chat_id, text=text,
                               link_preview_options=LinkPreviewOptions(is_disabled=True), **words)
    if kind in KINDS and file is not None:
        if isinstance(file, (bytes, bytearray, memoryview)):
            file = InputFile(bytes(file), filename=file_name)
        await getattr(bot, f"send_{kind}")(chat_id=chat_id, **{kind: file},
                                           **({"caption": text, **words} if captioned else {}))
