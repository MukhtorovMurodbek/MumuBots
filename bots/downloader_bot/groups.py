# DownloaderBot in a group chat: what a group's settings are, and how a tap changes them.
#
# Asked for on 2026-10-28: added to a group chat, the bot downloads and sends the video to that
# chat by itself. Links are downloaded as videos (not as files), and the settings say from which
# platforms and in which quality. The other video sites are off until somebody turns them on (the
# operator, 2026-12-25); a group that saved its settings before that keeps its own list.
#
# So a group has, in db.group_settings, one row of these settings:
#
# on          download links at all (a group can pause the bot without removing it)
# platforms   which sites' links are downloaded
# quality     the tallest picture to fetch, 0 for the best that fits; only where the site
#             offers a choice (yt-dlp and cobalt routes), the rest send what the site gives
# as_file     send as files (uncompressed) instead of as playable videos and photos
# credit      the "via @bot" line under what is sent
# who         who may change these: "adder", "anyone" or "admins"
# by_admin    which of them an admin set last (lock_key)
# added_by    the Telegram id of whoever added the bot, None when it is not known
#
# Who may change what (the operator, 2026-12-25; until 3.0.0 anybody in the group could, unless
# `admins_only` was on). An admin of the group may change everything. Whoever added the bot may too,
# admin or not, except what an admin has set: an admin's choice stands until an admin changes it.
# Everybody else may only when an admin has set `who` to "anyone", under the same exception. `who`
# itself is the admins' alone; with "admins", nobody else changes anything. The row is deleted when
# the bot leaves or is removed from the group, and `added_by` with /deletemydata.
#
# Pure: no Telegram, no database.
import platforms

# The order the settings screen lists them in. The last one is shown as "other video sites":
# the bot handles those links quietly and never names the site (see platforms.UNADVERTISED_RE).
PLATFORMS = ("instagram", "tiktok", "twitter", "pinterest", "reddit", platforms.UNADVERTISED)
BEST = "best"
QUALITIES = (0, BEST, 720, 480, 360)

ON_AT_FIRST = tuple(site for site in PLATFORMS if site != platforms.UNADVERTISED)

WHO = ("adder", "anyone", "admins")
ADMIN, ADDER, MEMBER = "admin", "adder", "member"

DEFAULTS = {
    "on": True,
    "platforms": list(ON_AT_FIRST),
    "quality": 0,
    "as_file": False,
    "credit": True,
    "who": "adder",
    "by_admin": [],
    "added_by": None,
}

# Callback data: "gs:<action>[:<value>]", well under Telegram's 64 bytes.
PREFIX = "gs:"


# A complete, valid settings dict from whatever was stored (or None): unknown keys
# dropped, missing or invalid ones at their default. A stored row from a later version
# with a setting this one does not know still reads.
def normalize(raw) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    settings = dict(DEFAULTS, platforms=list(ON_AT_FIRST), by_admin=[])
    for key in ("on", "as_file", "credit"):
        if isinstance(raw.get(key), bool):
            settings[key] = raw[key]
    if isinstance(raw.get("platforms"), list):
        settings["platforms"] = [p for p in PLATFORMS if p in raw["platforms"]]
    if raw.get("quality") in QUALITIES:
        settings["quality"] = raw["quality"]
    if raw.get("who") in WHO:
        settings["who"] = raw["who"]
    elif raw.get("admins_only") is True:
        # a row from before `who`
        settings["who"] = "admins"
    if isinstance(raw.get("by_admin"), list):
        settings["by_admin"] = sorted({key for key in raw["by_admin"] if isinstance(key, str)})
    if isinstance(raw.get("added_by"), int) and not isinstance(raw["added_by"], bool):
        settings["added_by"] = raw["added_by"]
    return settings


# What a tap changes, as `by_admin` names it: each site on its own, everything else by its action.
def lock_key(action: str, value: str = "") -> str:
    return f"p:{value}" if action == "p" else action


# Why somebody with this role may not make this change: "admins" (only admins may), "adder" (only
# they and whoever added the bot may), "locked" (an admin set it); None when they may.
def refusal(settings: dict, action: str, value: str, role: str) -> "str | None":
    if role == ADMIN:
        return None
    if action == "admins" or settings["who"] == "admins":
        return "admins"
    if role != ADDER and settings["who"] != "anyone":
        return "adder"
    return "locked" if lock_key(action, value) in settings["by_admin"] else None


# The settings after one tap, or None for a tap that means nothing (an old or made-up
# button). Never changes `settings` itself. The quality is 0 (Auto: the highest that plays
# inside the chat, up to 1080p; shown as "Best" until 3.0.0), `"best"` (Best available, as a
# file, since 3.0.0), or a height. `role` is that of whoever tapped (refusal() has let them): what
# an admin sets is marked as theirs.
def apply(settings: dict, action: str, value: str = "", role: str = MEMBER) -> "dict | None":
    changed = dict(settings, platforms=list(settings["platforms"]), by_admin=list(settings["by_admin"]))
    if action in ("on", "as_file", "credit"):
        changed[action] = not settings[action]
    elif action == "admins":
        changed["who"] = WHO[(WHO.index(settings["who"]) + 1) % len(WHO)]
    elif action == "p" and value in PLATFORMS:
        if value in changed["platforms"]:
            changed["platforms"].remove(value)
        else:
            changed["platforms"] = [p for p in PLATFORMS if p in changed["platforms"] or p == value]
    elif action == "q" and value == BEST:
        changed["quality"] = BEST
    elif action == "q" and value.isdigit() and int(value) in QUALITIES:
        changed["quality"] = int(value)
    else:
        return None
    if role == ADMIN and action != "admins":
        changed["by_admin"] = sorted({*changed["by_admin"], lock_key(action, value)})
    return changed


# ("p", "tiktok") from "gs:p:tiktok"; None for anything else.
def parse(data: str) -> "tuple[str, str] | None":
    if not data.startswith(PREFIX):
        return None
    action, _, value = data[len(PREFIX):].partition(":")
    return (action, value) if action else None
