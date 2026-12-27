# Downloads over 48 MB: fetched anyway, sent over MTProto, and paid for.
from __future__ import annotations

import math
import os

import big_files
import pricing

MB = 1024 * 1024
big_files.configure("DBOT", "download")

# What is free: the most a download may be when it goes through the Bot API.
FREE_MAX_MB = int(os.environ.get("DBOT_MAX_DOWNLOAD_MB", "48"))
# What a large download may be: Telegram's own limit for a bot over MTProto, or less if DBOT_LARGE_MAX_MB says so.
LARGE_MAX_MB = min(int(os.environ.get("DBOT_LARGE_MAX_MB") or big_files.MTPROTO_MAX_BYTES // MB),
                   big_files.MTPROTO_MAX_BYTES // MB)
# Free large downloads per person a week, how many of them can be held at a time, the size over which one takes two.
FREE_COUNT = max(0, int(os.environ.get("DBOT_FREE_LARGE") or 1))
FREE_KEEP = max(FREE_COUNT, int(os.environ.get("DBOT_FREE_LARGE_KEEP") or 3))
FREE_BIG_MB = max(1, int(os.environ.get("DBOT_FREE_LARGE_BIG_MB") or 1024))
FREE_WEEK_MB = max(0, int(os.environ.get("DBOT_FREE_LARGE_WEEK_MB") or 3072))
RUNNING_SECONDS = 60
# Past this, a file goes over MTProto rather than the Bot API.
BOT_API_SEND_BYTES = big_files.BOT_API_SEND_BYTES
CONFIGURED = big_files.CONFIGURED


# Telegram refused the API id and hash (big_files.verify): no switch, and FREE_MAX_MB is the limit.
def _refused() -> None:
    global CONFIGURED
    CONFIGURED = False


big_files.on_disabled(_refused)


# ⚡ for a large download of this size, by the 100 MB begun.
def price_for(size_bytes: int) -> int:
    blocks = max(1, math.ceil(size_bytes / (100 * MB)))
    return pricing.price(pricing.cost(RUNNING_SECONDS, blocks * 100 * MB))


# What the first 100 MB cost, and the least any large download does.
def first_price() -> int:
    return price_for(1)


# What the largest download there is costs.
def top_price() -> int:
    return price_for(LARGE_MAX_MB * MB)


# Whether a file over the free ceiling can be had in this chat at all: the route is on, and this is a private chat.
def available(chat_id: int) -> bool:
    return big_files.usable(chat_id)
