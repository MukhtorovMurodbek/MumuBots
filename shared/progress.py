# What a waiting person is shown about work under way: a bar, a clock, and how long is left.
from __future__ import annotations

import time

BAR_CELLS = 10
# How often the message is redrawn.
EVERY_S = 3.0


# Ten cells and the percentage. Never 100% before the work is done: a full bar with the file still to come reads as a
# hang.
def progress_bar(fraction: float) -> str:
    fraction = max(0.0, min(fraction, 0.99))
    filled = int(fraction * BAR_CELLS + 0.5)
    return "🟩" * filled + "⬜" * (BAR_CELLS - filled) + f" {int(fraction * 100)}%"


# 0:07, 1:42, 12:05 -- a waiting time somebody can read at a glance.
def clock(seconds: float) -> str:
    seconds = max(0, int(seconds))
    return f"{seconds // 60}:{seconds % 60:02d}"


# Seconds still to go, from the rate so far.
def time_left(done: float, total: float, elapsed: float) -> float | None:
    if not total or done <= 0 or elapsed < 3:
        return None
    fraction = done / total
    if fraction < 0.03 or fraction >= 1:
        return None
    return elapsed * (1 - fraction) / fraction


# How much of a download is here, added up over its files (a video and its sound come as two).
class Moving:
    def __init__(self):
        self.began = time.monotonic()
        self._files: dict = {}
        self._expected = 0

    # A route begins: what an earlier one had fetched counts no more.
    def start(self) -> None:
        self.began, self._files, self._expected = time.monotonic(), {}, 0

    def expect(self, total) -> None:
        self._expected = int(total or 0)

    def note(self, name, done, total) -> None:
        self._files[name] = (int(done or 0), int(total or 0))

    # (bytes here, bytes in all; 0 when the size is not known)
    def numbers(self) -> "tuple[int, int]":
        files = list(self._files.values())
        done = sum(d for d, _ in files)
        known = self._expected or (sum(t for _, t in files) if files and all(t for _, t in files) else 0)
        return done, max(known, done) if known else 0
