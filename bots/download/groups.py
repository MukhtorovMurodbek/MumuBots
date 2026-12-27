# DownloaderBot in a group chat: what a group's settings are, and how a tap changes them.
import platforms

# The order the settings screen lists them in.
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


# A complete, valid settings dict from whatever was stored (or None).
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


# Why somebody with this role may not make this change.
def refusal(settings: dict, action: str, value: str, role: str) -> "str | None":
    if role == ADMIN:
        return None
    if action == "admins" or settings["who"] == "admins":
        return "admins"
    if role != ADDER and settings["who"] != "anyone":
        return "adder"
    return "locked" if lock_key(action, value) in settings["by_admin"] else None


# The settings after one tap, or None for a tap that means nothing (an old or made-up button). Never changes `settings`
# itself.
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
