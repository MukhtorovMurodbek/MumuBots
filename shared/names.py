# Every bot, by the one name the code uses for it: its folder in bots/.
import os
from collections import namedtuple

Names = namedtuple("Names", "key title prefix schema bus_id")

STICKER = Names("sticker", "StickerBot", "SBOT", "sticker_bot", "stickerbot")
CONVERT = Names("convert", "ConvertBot", "CBOT", "convert_bot", "convertbot")
DOWNLOAD = Names("download", "DownloaderBot", "DBOT", "downloader_bot", "downloaderbot")
ANON = Names("anon", "AnonBot", "ABOT", "anon_bot", "anonbot")
MANAGER = Names("manager", "ManagerBot", "MBOT", "manager_bot", "managerbot")

BOTS = (STICKER, CONVERT, DOWNLOAD, ANON, MANAGER)

# BRAND goes in front of what the bots call their own things: "Mumu" gives MumuCredits.
BRAND = os.environ.get("BRAND", "").strip()
CREDITS = f"{BRAND}Credits"


# `texts` (a string, or dicts, lists and tuples of them) with %CREDITS% filled in.
def branded(texts):
    if isinstance(texts, str):
        return texts.replace("%CREDITS%", CREDITS)
    if isinstance(texts, dict):
        return {key: branded(value) for key, value in texts.items()}
    if isinstance(texts, (list, tuple)):
        return type(texts)(branded(value) for value in texts)
    return texts
