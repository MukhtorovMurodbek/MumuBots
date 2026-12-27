# Limits of the machine: SERVICE_MEMORY_MB, SERVICE_CPUS and SERVICE_MEMORY_RESERVE_MB, else the cgroup's. A bad value
# is ignored.
import logging
import math
import os
from pathlib import Path

import names

logger = logging.getLogger(__name__)

CGROUP = Path("/sys/fs/cgroup")

# The bots, in the order main.py lists them, and how much of the memory left over after the reserve each is planned for.
ALL_BOTS = tuple(bot.key for bot in names.BOTS)
WEIGHTS = {"convert": 4, "download": 2, "sticker": 1}

_MB = 1024 * 1024
# A cgroup that has no limit reports a number near 2^63, "the whole machine".
_NO_LIMIT = 1 << 62


def _read(*parts: str) -> "str | None":
    try:
        return CGROUP.joinpath(*parts).read_text(encoding="utf-8").strip()
    except Exception:
        return None


# A whole number from a cgroup file; None for a missing file, "max" or nonsense.
def _read_int(*parts: str) -> "int | None":
    text = _read(*parts)
    if text is None:
        return None
    try:
        return int(text)
    except ValueError:
        return None


# The positive number in the environment variable `name`, else None.
def _override(name: str, whole: bool = False) -> "float | int | None":
    try:
        text = (os.environ.get(name) or "").strip()
        if not text:
            return None
        value = int(text) if whole else float(text)
        if whole:
            return value if value > 0 else None
        return value if value > 0 and math.isfinite(value) else None
    except Exception:
        return None


def _bytes_to_mb(value: "int | None") -> "int | None":
    return None if value is None or value < 0 else value // _MB


# The cgroup's memory limit in MB, v2 first and then v1.
def _limit_from_cgroup() -> "int | None":
    for parts in (("memory.max",), ("memory", "memory.limit_in_bytes")):
        value = _read_int(*parts)
        if value is not None and 0 < value < _NO_LIMIT:
            return value // _MB or None
    return None


# The memory this service may use, in MB.
def memory_limit_mb() -> "int | None":
    try:
        return _override("SERVICE_MEMORY_MB", whole=True) or _limit_from_cgroup()
    except Exception:
        return None


def _cpu_count() -> int:
    try:
        if hasattr(os, "sched_getaffinity"):
            return max(1, len(os.sched_getaffinity(0)))
    except Exception:
        pass
    return os.cpu_count() or 1


# The cgroup's CPU quota as a number of vCPUs; None when there is none.
def _cpu_quota() -> "float | None":
    # v2: "<quota> <period>"
    text = _read("cpu.max")
    if text is not None:
        fields = text.split()
        if len(fields) >= 1 and fields[0] != "max":
            try:
                quota = float(fields[0])
                period = float(fields[1]) if len(fields) > 1 else 100000.0
                if quota > 0 and period > 0:
                    return quota / period
            except ValueError:
                pass
        return None
    # v1: -1 means none
    quota = _read_int("cpu", "cpu.cfs_quota_us")
    period = _read_int("cpu", "cpu.cfs_period_us")
    if quota is not None and period and quota > 0 and period > 0:
        return quota / period
    return None


# The vCPUs this service may use.
def cpu_limit() -> float:
    try:
        override = _override("SERVICE_CPUS")
        if override:
            return float(override)
        count = float(_cpu_count())
        quota = _cpu_quota()
        return min(quota, count) if quota else count
    except Exception:
        return 1.0


def _memory_stat(*parts: str) -> dict:
    text = _read(*parts)
    found = {}
    for line in (text or "").splitlines():
        fields = line.split()
        if len(fields) == 2 and fields[1].isdigit():
            found[fields[0]] = int(fields[1])
    return found


def _reclaimable_cache(stat: dict, prefix: str = "") -> int:
    files = stat.get(f"{prefix}active_file", 0) + stat.get(f"{prefix}inactive_file", 0)
    return max(0, files - stat.get(f"{prefix}shmem", 0))


def _memory_bytes() -> "tuple[int, int] | None":
    total = _read_int("memory.current")
    if total is not None:
        return total, _reclaimable_cache(_memory_stat("memory.stat"))
    total = _read_int("memory", "memory.usage_in_bytes")
    if total is None:
        return None
    stat = _memory_stat("memory", "memory.stat")
    prefix = "total_" if "total_inactive_file" in stat else ""
    return total, _reclaimable_cache(stat, prefix)


_window_peak_mb: "int | None" = None


def memory_used_mb() -> "int | None":
    global _window_peak_mb
    try:
        found = _memory_bytes()
        if found is None:
            return None
        total, cache = found
        used = _bytes_to_mb(max(0, total - cache))
    except Exception:
        return None
    if used is not None and (_window_peak_mb is None or used > _window_peak_mb):
        _window_peak_mb = used
    return used


def memory_cache_mb() -> "int | None":
    try:
        found = _memory_bytes()
        return None if found is None else _bytes_to_mb(found[1])
    except Exception:
        return None


def note_memory() -> None:
    memory_used_mb()


# ---- Cached files ----
# The host bills cached files as memory, so what is not needed is let go.
IMAGE_FILES = Path("/usr/local/share/image-files")
CACHE_KEPT_MB = 8
_LARGE_FILE = 64 * 1024


def _module_files() -> "list[str]":
    import sys

    named = (getattr(module, name, None) for module in list(sys.modules.values()) for name in ("__file__", "__cached__"))
    return [path for path in named if isinstance(path, str)]


def _volume_files() -> "list[str]":
    top = os.environ.get("RAILWAY_VOLUME_MOUNT_PATH") or os.environ.get("VOLUME_PATH")
    paths = [os.path.join(folder, name) for folder, _, names in os.walk(top) for name in names] if top else []
    return [path for path in paths if os.path.isfile(path) and os.path.getsize(path) > _LARGE_FILE]


def _image_files() -> "list[str]":
    return IMAGE_FILES.read_text(encoding="utf-8").splitlines() if IMAGE_FILES.is_file() else []


def _forget_files(paths) -> None:
    for path in paths:
        try:
            handle = os.open(path, os.O_RDONLY)
        except OSError:
            continue
        try:
            os.posix_fadvise(handle, 0, 0, os.POSIX_FADV_DONTNEED)
        except OSError:
            pass
        finally:
            os.close(handle)


# Blocking, a few milliseconds.
def drop_file_cache() -> int:
    try:
        before = left = memory_cache_mb() or 0
        for files in (_module_files, _volume_files, _image_files):
            if left <= CACHE_KEPT_MB or not hasattr(os, "posix_fadvise"):
                break
            _forget_files(files())
            left = memory_cache_mb() or 0
        return max(0, before - left)
    except Exception as exc:
        logger.debug("The cached files could not be let go (%s)", type(exc).__name__)
        return 0


def memory_peak_mb() -> "int | None":
    return _window_peak_mb


def reset_memory_peak() -> None:
    global _window_peak_mb
    _window_peak_mb = None


# CPU seconds the whole service has used since it started (v2 `cpu.stat`'s usage_usec, v1 `cpuacct/cpuacct.usage` in
# nanoseconds).
def cpu_used_seconds() -> "float | None":
    try:
        text = _read("cpu.stat")
        if text is not None:
            for line in text.splitlines():
                fields = line.split()
                if len(fields) == 2 and fields[0] == "usage_usec":
                    return int(fields[1]) / 1_000_000
        value = _read_int("cpuacct", "cpuacct.usage")
        return None if value is None or value < 0 else value / 1_000_000_000
    except Exception:
        return None


# The bot folders this service runs: SERVICE_BOTS (main.py sets it), else all five.
def service_bots() -> "list[str]":
    try:
        found = [name.strip() for name in (os.environ.get("SERVICE_BOTS") or "").split(",")]
        found = list(dict.fromkeys(name for name in found if name))
        return found or list(ALL_BOTS)
    except Exception:
        return list(ALL_BOTS)


# This bot's part of what the service has for work: its weight over the weights of the bots the service runs. A bot that
# asks is counted among them even if the list forgot it, so a share never passes 1.
def share(folder: "str | None") -> float:
    try:
        weight = WEIGHTS.get(folder or "", 0)
        if not weight:
            return 0.0
        running = set(service_bots()) | {folder}
        total = sum(WEIGHTS.get(name, 0) for name in running)
        return weight / total if total else 0.0
    except Exception:
        return 0.0


# What is kept back from `limit` for the bots themselves, their database pool and the interpreters.
def memory_reserve_mb(limit: int) -> int:
    return _override("SERVICE_MEMORY_RESERVE_MB", whole=True) or min(1024, limit // 4)


# The memory this bot's work (conversions, downloads) may count on, in MB.
def job_memory_mb(folder: "str | None") -> "int | None":
    try:
        limit = memory_limit_mb()
        if limit is None:
            return None
        return int(max(0, limit - memory_reserve_mb(limit)) * share(folder))
    except Exception:
        return None


# The folder of the bot this copy of the module belongs to. main.py loads a bot's modules as `<folder>.<module>`.
def own_folder() -> "str | None":
    package = __name__.partition(".")[0]
    return package if package in ALL_BOTS else None


# True when this process runs every bot of the service.
def holds_whole_service() -> bool:
    return not os.environ.get("BOT_PROCESSES_CHILD")


def service_ledger():
    import sys
    import threading
    import types

    found = sys.modules.get("_service_ledger")
    if found is None:
        made = types.ModuleType("_service_ledger")
        made.lock = threading.Lock()
        made.disk = {}
        made.slots = {}
        found = sys.modules.setdefault("_service_ledger", made)
    return found


def reserve_disk(owner: str, nbytes: int) -> object:
    ledger = service_ledger()
    token = object()
    with ledger.lock:
        ledger.disk[token] = (owner, max(0, int(nbytes or 0)))
    return token


def release_disk(token) -> None:
    if token is None:
        return
    ledger = service_ledger()
    with ledger.lock:
        ledger.disk.pop(token, None)


def reserved_disk_bytes(owner: "str | None" = None) -> int:
    ledger = service_ledger()
    with ledger.lock:
        return sum(size for who, size in ledger.disk.values() if owner is None or who == owner)


def shared_slots(name: str, count: int):
    import asyncio

    ledger = service_ledger()
    loop = asyncio.get_running_loop()
    with ledger.lock:
        held = ledger.slots.get(name)
        if held is None or held[0] is not loop:
            held = ledger.slots[name] = (loop, asyncio.Semaphore(max(1, count)), max(1, count))
    return held[1]


def _display_name(folder: str) -> str:
    return "".join(part.capitalize() for part in folder.split("_"))


# Where the numbers in describe() came from.
def _where() -> str:
    set_by = [name for name, whole in (("SERVICE_MEMORY_MB", True), ("SERVICE_CPUS", False))
              if _override(name, whole=whole)]
    if set_by:
        return "set by " + " and ".join(set_by)
    if _limit_from_cgroup() is not None or _cpu_quota() is not None:
        return "read from the container"
    return "not known here"


# One line for /status: the limits this service has and this bot's share of them.
def describe(folder: "str | None") -> str:
    try:
        limit = memory_limit_mb()
        text = (f"Service limits: {'unknown' if limit is None else limit} MB memory, "
                f"{cpu_limit():g} vCPU ({_where()}); "
                f"bots in this service: {', '.join(_display_name(name) for name in service_bots())}")
        if folder and WEIGHTS.get(folder, 0):
            job = job_memory_mb(folder)
            text += f"; {_display_name(folder)}'s share for its work: {'unknown' if job is None else job} MB"
        return text + "."
    except Exception:
        return "Service limits: not readable here."
