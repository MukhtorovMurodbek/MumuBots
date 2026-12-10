"""3.0.0, from production on 2026-12-01 and 12-08: DownloaderBot raised "62 updates from 0 person(s)
in 15 min" for a group's chatter, with nobody using the bot. Messages read in groups are counted apart
and kept out of the spike alarm, on both sides of its comparison; the stored window still counts them.
On a quiet bot, whose usual window is empty, the floor alone decides."""
from collections import deque

import pytest

from conftest import load

sf = load("downloader_bot", "shared_features")


@pytest.fixture()
def events(monkeypatch):
    said = []
    monkeypatch.setattr(sf.family_link, "report_event", lambda *args, **kwargs: said.append(args))
    monkeypatch.setattr(sf, "_usage_alarmed", {})
    monkeypatch.setattr(sf, "_usage_recent", deque([5] * 8, maxlen=24))
    monkeypatch.setattr(sf, "_usage_recent_served", deque([5] * 8, maxlen=24))
    monkeypatch.setattr(sf, "_monthly_users", lambda: None)
    return said


def spikes(said):
    return [args for args in said if args[1] == "activity_spike"]


def test_a_chatty_group_raises_no_spike(events):
    sf._check_usage_alarms({}, updates=62, users=0, group=62)
    assert not spikes(events)


def test_people_still_raise_one_and_the_group_messages_are_named_beside_them(events):
    sf._check_usage_alarms({}, updates=100, users=9, group=40)
    (spike,) = spikes(events)
    assert spike[2].startswith("60 updates from 9 person(s) in 15 min, against a recent median of 5.")
    assert spike[2].endswith("Group messages read besides: 40.")


def test_a_chatty_group_in_the_recent_windows_does_not_hide_a_real_spike(events, monkeypatch):
    monkeypatch.setattr(sf, "_usage_recent", deque([300] * 8, maxlen=24))
    sf._check_usage_alarms({}, updates=60, users=12)
    assert spikes(events)


def test_on_a_quiet_bot_the_floor_alone_decides(events, monkeypatch):
    # On a quiet bot most 15-minute windows are empty, so the median is 0; until 3.0.0 that meant
    # no alarm at all.
    monkeypatch.setattr(sf, "_usage_recent_served", deque([0] * 8, maxlen=24))
    sf._check_usage_alarms({}, updates=59, users=9)
    assert not spikes(events)
    sf._check_usage_alarms({}, updates=68, users=9, group=3)
    (spike,) = spikes(events)
    assert spike[2].startswith("65 updates from 9 person(s) in 15 min, where most recent windows had none.")


def test_group_messages_are_counted_apart_and_still_stored(monkeypatch):
    stored = []
    monkeypatch.setattr(sf, "_usage_updates", 0)
    monkeypatch.setattr(sf, "_usage_group_messages", 0)
    monkeypatch.setattr(sf, "_usage_users", set())
    monkeypatch.setattr(sf, "_usage_recent", deque(maxlen=24))
    monkeypatch.setattr(sf, "_usage_recent_served", deque(maxlen=24))
    monkeypatch.setattr(sf.family_link, "record_usage", lambda *args: stored.append(args))
    monkeypatch.setattr(sf.family_link, "record_taps", lambda taps: None)
    monkeypatch.setattr(sf.family_link, "report_event", lambda *args, **kwargs: None)
    monkeypatch.setattr(sf, "_flush_stats_now", lambda: None)
    for _ in range(3):
        sf.note_usage_update(None, group=True)
    sf.note_usage_update(7)
    sf._sample_usage_now(taps={})
    assert stored[-1][5:7] == (4, 1)  # updates and people, as the window is stored
    assert list(sf._usage_recent) == [4] and list(sf._usage_recent_served) == [1]
    assert sf._usage_group_messages == 0
