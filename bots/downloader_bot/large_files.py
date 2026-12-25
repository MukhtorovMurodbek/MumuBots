# Downloads over 48 MB: fetched anyway, sent over MTProto, and paid for --
# only for somebody who has said yes.
#
# The cloud Bot API will not let a bot send anything over 50 MB, which is why
# DownloaderBot stops at 48 (DBOT_MAX_DOWNLOAD_MB): a download that cannot be
# sent is a download wasted. shared/big_files.py lifts that the way it does for
# ConvertBot -- MTProto, logged in as this same bot, in private chats -- and a
# file past the Bot API's limit costs real egress, so it is not free.
#
# Asked for on 2026-09-28: DownloaderBot downloads and sends files over 50 MB, not for free,
# behind a switch that allows or refuses those large files and is off by default, so that nobody
# spends credit unwillingly; and the bot says beforehand that a download this big costs credit.
#
# So:
#
# off by default, per person, on the /settings screen;
# with it off, a file over the free ceiling is refused with the price that
# would have applied and a button to switch it on -- nothing past 48 MB is
# fetched, and nothing is charged;
# with it on, the bot says before it starts that this one costs credit,
# fetches up to LARGE_MAX_MB, and charges once the file is here and its size
# is known, by the hundred megabytes begun. A balance that does not cover it
# is charged nothing and the file is deleted; a send that fails gives the
# credit back.
#
# Since 2026-12-18 a large file leaves its Bot API file id behind (big_files.bot_file_id), and the
# file-id store keeps it like any other delivery: the next request for the post, from anybody, is
# sent by that id at once, with nothing fetched and nothing sent over MTProto. To somebody new it costs
# the same as a fetched one (the operator, 2026-12-24: too few people send the same link for a lower price
# yet; to be lowered as the store fills). /cancel stops one in progress (bot._large_download).
#
# FREE_COUNT large downloads a week are free for each person (the operator, 2026-12-25: one, to fit the
# $5 a month the plan includes): no switch and no credit needed, any size a large download may have,
# sent again or fetched. One that is not used stays for the next week, FREE_KEEP at a time in all (the
# operator: "two transfers max, max 3 free downloads at a time"). One over FREE_BIG_MB takes two, the
# second from next week when there is no other (the operator: a size "that will use both usages, say a gb
# video"). One that is not delivered is not counted. The week starts on Monday at 00:00 UTC, for
# everybody at once.
#
# The same link sent again by the same person takes nothing, neither a free one nor credit, as long as it can
# be sent by its stored id (the operator, 2026-12-25; db.had_large). When it has to be fetched again -- /refresh,
# or an id that is gone -- it is paid for like the first time, and asked about first (bot._ask_again). To
# anybody else a stored file costs what it cost the first person.
# What bounds the cost is FREE_WEEK_MB, sent in a
# week for everybody's free ones together: egress is $0.05 a GB and the included usage is already used up
# by the five services, so 3 GB a week is at most about $0.65 a month on the bill (the last one let in can
# go up to LARGE_MAX_MB over it). Past it a large download is the paid kind until Monday, and the free
# ones that are left wait for the next week.
#
# The price is shared/pricing.py's rule -- cost plus a markup equal to it while
# it is small, growing more slowly after -- over what sending the file costs:
# egress, mostly, since coming in is free. So the first 100 MB cost the most,
# and each 100 MB after costs less than they did. Until 2.0.0 it was a flat
# ⚡10 for every 100 MB; tests/test_pricing.py holds every size up to
# LARGE_MAX_MB to the rule.
from __future__ import annotations

import math
import os

import big_files
import pricing

MB = 1024 * 1024
big_files.configure("DBOT", "downloaderbot")

# What is free: the most a download may be when it goes through the Bot API.
FREE_MAX_MB = int(os.environ.get("DBOT_MAX_DOWNLOAD_MB", "48"))
# What a large download may be: Telegram's own limit for a bot over MTProto,
# or less if DBOT_LARGE_MAX_MB says so -- never more.
LARGE_MAX_MB = min(int(os.environ.get("DBOT_LARGE_MAX_MB") or big_files.MTPROTO_MAX_BYTES // MB),
                   big_files.MTPROTO_MAX_BYTES // MB)
# Free large downloads per person a week, how many of them can be held at a time, the size over which one
# takes two, and megabytes a week for everybody's. DBOT_FREE_LARGE=0: none.
FREE_COUNT = max(0, int(os.environ.get("DBOT_FREE_LARGE") or 1))
FREE_KEEP = max(FREE_COUNT, int(os.environ.get("DBOT_FREE_LARGE_KEEP") or 3))
FREE_BIG_MB = max(1, int(os.environ.get("DBOT_FREE_LARGE_BIG_MB") or 1024))
FREE_WEEK_MB = max(0, int(os.environ.get("DBOT_FREE_LARGE_WEEK_MB") or 3072))
# What a large download holds besides the sending: a minute of a job's
# resources covers the fetch and the hand-over, which are mostly waiting.
RUNNING_SECONDS = 60
# Past this, a file goes over MTProto rather than the Bot API.
BOT_API_SEND_BYTES = big_files.BOT_API_SEND_BYTES
CONFIGURED = big_files.CONFIGURED


# Telegram refused the API id and hash (big_files.verify): no switch, and
# FREE_MAX_MB is the limit, as if they had never been set.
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


# Whether a file over the free ceiling can be had in this chat at all:
# the route is on, and this is a private chat.
def available(chat_id: int) -> bool:
    return big_files.usable(chat_id)
