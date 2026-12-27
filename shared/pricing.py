# What a job costs the machine it runs on, and what it is sold for. The markup never stops rising, but the price per
# megabyte falls as files get bigger.
from __future__ import annotations

import math
import os

# ---- what the machine costs ----
# Railway's published usage prices: $20 a vCPU-month, $10 a GB-month of memory, $0.05 a GB out.
MONTH_SECONDS = 30 * 24 * 3600
USD_PER_VCPU_SECOND = 20 / MONTH_SECONDS
USD_PER_GB_SECOND = 10 / MONTH_SECONDS
USD_PER_GB_EGRESS = 0.05
# Telegram's payout to a bot's developer per Star, via Fragment.
USD_PER_STAR = float(os.environ.get("FAMILY_USD_PER_STAR") or 0.013)
# The most a job may hold: ffmpeg is held to two threads, and a 150 MP decode with an encoder's buffers is about 1.5 GB.
JOB_CPUS = 2
JOB_MEMORY_GB = 1.5

# ---- what it is sold for ----
# A few seconds of a database and Telegram's API around every job, in ⚡.
OVERHEAD = float(os.environ.get("FAMILY_PRICE_OVERHEAD") or 0.5)
# Where the markup stops being the whole cost, in ⚡.
KNEE = float(os.environ.get("FAMILY_PRICE_KNEE") or 5)
# How fast the markup grows past the knee: 1 would be a flat 100%, 0 a flat fee.
POWER = float(os.environ.get("FAMILY_PRICE_POWER") or 0.8)
# The least a paid job is sold for.
MINIMUM = int(os.environ.get("FAMILY_PRICE_MINIMUM") or 3)

GB = 1024 ** 3


# The most ⚡ one Star ever buys, from the family's own ladder.
def deepest_credits_per_star() -> float:
    import family_link
    ladder = [multiplier for _, multiplier in family_link.TOPUP_LADDER]
    return family_link.TOPUP_MULTIPLIER * max([1.0] + ladder)


# What one ⚡ is worth at the least it may have brought in.
def usd_per_credit() -> float:
    return USD_PER_STAR / deepest_credits_per_star()


# A job holding its two cores and 1.5 GB for `seconds`.
def running_usd(seconds: float) -> float:
    return seconds * (JOB_CPUS * USD_PER_VCPU_SECOND + JOB_MEMORY_GB * USD_PER_GB_SECOND)


def egress_usd(sent_bytes: float) -> float:
    return sent_bytes / GB * USD_PER_GB_EGRESS


# The most a job allowed to run `seconds` and send `sent_bytes` costs, in ⚡, overhead included.
def cost(seconds: float, sent_bytes: float) -> float:
    return OVERHEAD + (running_usd(seconds) + egress_usd(sent_bytes)) / usd_per_credit()


def markup(job_cost: float) -> float:
    if job_cost <= KNEE:
        return job_cost
    return KNEE * (job_cost / KNEE) ** POWER


# What a job of this cost is sold for, in whole ⚡.
def price(job_cost: float) -> int:
    return max(MINIMUM, math.ceil(job_cost + markup(job_cost) - 1e-9))


# How long a job sold for `sold_for` ⚡ may run, sending `sent_bytes`, before it would cost more than it was sold for.
def affordable_seconds(sold_for: int, sent_bytes: float) -> float:
    left = (sold_for - OVERHEAD) * usd_per_credit() - egress_usd(sent_bytes)
    return max(0.0, left / running_usd(1))
