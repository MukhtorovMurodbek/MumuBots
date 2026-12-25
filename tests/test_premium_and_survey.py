"""3.1.0: what a donation says and gives (premium, MumuCredits that do not expire), /cancel for any download,
one name for every file, inline mode's premium site, the technical survey, and memory given back."""
import asyncio
import datetime as dt
import os
from types import SimpleNamespace

import pytest

from conftest import connect, load, unadvertised
from test_inline_mode import PERSON, _ask, inlined
from test_quality_picker import FakeLive, context_for, picker, update_for
from test_sent_files import db, store

assert db and inlined and picker and store

BOTS = ("downloader_bot", "convert_bot", "sticker_bot", "anon_bot")
LANGS = ("en", "uz", "ru")


# ── donations ────────────────────────────────────────────────────────────────

@pytest.fixture()
def family():
    link = load("downloader_bot", "family_link")
    link.init_family_schema()
    with connect() as conn:
        for table in ("star_balances", "star_ledger", "star_bonus_lots"):
            conn.execute(f"DELETE FROM {link.FAMILY_SCHEMA}.{table}")
        conn.commit()
    return link


def test_the_first_fifty_stars_give_three_times_and_nothing_bought_expires(family):
    assert family.quote_credit(0, 50) == {"stars": 50, "base": 100, "bonus": 200, "total": 300}
    assert family.quote_credit(40, 20)["total"] == 10 * 6 + 10 * 2 and family.quote_credit(50, 500)["bonus"] == 0
    family.topup(PERSON, 50)
    with connect() as conn:
        assert conn.execute(f"SELECT count(*) FROM {family.FAMILY_SCHEMA}.star_bonus_lots").fetchone()[0] == 0
    totals = family.star_totals(PERSON)
    assert (totals["balance"], totals["bonus"], totals["stars_paid"]) == (300, 0, 50) and family.has_paid(PERSON)
    # A gift still runs out, and is spent first.
    soon = dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=2)
    family.grant_bonus_once(PERSON, 40, "a-gift", soon)
    assert family.star_totals(PERSON)["bonus"] == 40
    family.spend_stars(PERSON, 30)
    assert family.star_totals(PERSON)["bonus"] == 10


def _donate(folder, paid, lang="en"):
    features = load(folder, "shared_features")
    said = []

    async def reply(text, reply_markup=None):
        said.append(text)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(features.family_link, "star_totals", lambda user_id: {"stars_paid": paid})
        update = SimpleNamespace(effective_user=SimpleNamespace(id=1), message=SimpleNamespace(reply_text=reply))
        asyncio.run(features.donate_command(update, SimpleNamespace(args=[], user_data={"lang": lang})))
    return said[0]


def test_donate_says_what_was_asked_for_word_for_word():
    assert _donate("downloader_bot", 0) == (
        "Thanks for considering to help with hosting costs.\n\n"
        "Any donation unlocks* higher resolutions and heavy files permanently.\n\n"
        "Each donated star gets converted to MumuCredits. First 50 stars get 3 times the usual value - 6 MumuCredits "
        "per star, as a bonus.\n\n"
        "*Heavy files and better resolutions will be available but you might still be prompted to pay with MumuCredits")


@pytest.mark.parametrize("folder", BOTS)
def test_donate_and_the_reminder_in_every_bot_and_language(folder):
    i18n, features = load(folder, "i18n"), load(folder, "shared_features")
    for lang in LANGS:
        new, some, all_paid = (_donate(folder, paid, lang) for paid in (0, 15, 50))
        for text in (new, some, all_paid):
            assert "{" not in text and "MumuCredits" in text and "*" in text
        assert "50" in new and "35" in some and "50" not in all_paid and "2 MumuCredits" in all_paid
        assert "premium" in some.lower() or "премиум" in some.lower()
        nudge = i18n.t(lang, "donation_nudge", download="@dl")
        assert "{" not in nudge and ("/donate" in nudge or "/recharge" in nudge)
        assert ("@dl" in nudge) == (folder != "downloader_bot")
    assert "permanently" in i18n.t("en", "donation_nudge", download="@dl")
    assert features._download_bot_name().startswith("@") or features._download_bot_name() == "DownloaderBot"


@pytest.mark.parametrize("folder", BOTS)
def test_no_text_calls_them_credit_any_more(folder):
    strings = load(folder, "i18n").STRINGS
    import re
    for lang, word in (("en", r"⚡ ?credit"), ("uz", r"kredit"), ("ru", r"кредит")):
        assert [key for key, text in strings[lang].items() if isinstance(text, str) and re.search(word, text, re.I)] == []


# ── /cancel ──────────────────────────────────────────────────────────────────

def _cancel(bot, work, pending=()):
    """Start `work` as a link's job, /cancel it, and say what was said."""
    said, tasks = [], []
    update, context = update_for(), context_for()
    user = update.effective_user.id

    async def reply(text, reply_markup=None, **_k):
        said.append((text, reply_markup))

    update.effective_message.reply_text, update.effective_message.reply_to_message = reply, None
    context.application = SimpleNamespace(create_task=lambda job, update=None: tasks.append(asyncio.ensure_future(job)))
    context.user_data.update({key: "XTR" for key in pending})
    context.user_data["lang"] = "en"

    async def run():
        bot._spawn_download(context, update, work)
        await asyncio.sleep(0.05)
        assert len(bot._downloads[user]) == 1
        await bot.cancel_command(update, context)
        return await asyncio.gather(*tasks, return_exceptions=True)

    ended = asyncio.run(run())
    assert user not in bot._downloads and user not in bot._user_pending
    return said, ended


def test_cancel_stops_an_ordinary_download_at_once():
    bot = load("downloader_bot", "bot")
    status, reached = FakeLive(""), []
    status.deleted = False

    async def delete(_bot):
        status.deleted = True

    status.delete = delete

    async def work():
        bot._JOB.get().status = status
        await asyncio.sleep(30)
        reached.append(1)

    said, ended = _cancel(bot, work)
    assert [text for text, _ in said] == ["❌ Cancelled:\n• the download"] and ended == [None]
    assert status.deleted and reached == []


def test_a_question_still_waiting_is_asked_about_and_a_delivered_file_is_not_cancelled():
    bot = load("downloader_bot", "bot")

    async def slow():
        await asyncio.sleep(30)

    said, _ = _cancel(bot, slow, pending=("donate_custom_currency",))
    assert said[0][0].startswith("❌ Cancelled:") and "donation amount" in said[1][0] and said[1][1] is not None

    async def delivered():
        bot._delivered()
        await asyncio.sleep(0.2)

    said, ended = _cancel(bot, delivered)
    assert said[0][0] == "Nothing to cancel." and ended == [None]


def test_a_shutdown_still_ends_the_job():
    bot = load("downloader_bot", "bot")

    async def run():
        tasks = []
        context = SimpleNamespace(application=SimpleNamespace(
            create_task=lambda job, update=None: tasks.append(asyncio.ensure_future(job))), bot=None)
        bot._spawn_download(context, update_for(), lambda: asyncio.sleep(30))
        await asyncio.sleep(0.01)
        tasks[0].cancel()
        return await asyncio.gather(*tasks, return_exceptions=True)

    ended, = asyncio.run(run())
    assert isinstance(ended, asyncio.CancelledError)


# ── what a file is called ────────────────────────────────────────────────────

def test_every_file_has_the_bots_name_and_none_of_the_routes(monkeypatch, tmp_path):
    merge = load("downloader_bot", "merge")
    now = dt.datetime(2026, 12, 25, 17, 8, 31, tzinfo=dt.timezone.utc)
    assert merge.file_name("video", "/w/downloadgram_org_AQM.mp4", now=now) == "MumuDownloader_2026-12-25_22-08-31.mp4"
    assert merge.file_name("photo", "/w/x.webp", 3, now=now) == "MumuDownloader_2026-12-25_22-08-31_3.webp"
    assert merge.file_name("audio", "/w/x.m4a", title='A "song"/<1>') == "MumuDownloader_A song1.m4a"
    assert merge.file_name("photo", None, now=now).endswith(".jpg") and merge.entry_name(2, "a.mp4") == "MumuDownloader_02.mp4"

    bot, sent = load("downloader_bot", "bot"), []
    path = tmp_path / "downloadgram_org_1.jpg"
    path.write_bytes(b"x")
    item = bot.resolvers.MediaItem("photo", path=str(path), filename="downloadgram_org_1.jpg")
    update = update_for()

    async def document(handle, filename=None, **_k):
        sent.append(filename)
        return SimpleNamespace(document=SimpleNamespace(file_id="ID"))

    async def group(media, **_k):
        sent.extend(each.media.filename for each in media)
        return []

    update.effective_message.reply_document, update.effective_message.reply_media_group = document, group

    async def no_caption(*_a):
        return None

    monkeypatch.setattr(bot, "_caption_for", no_caption)
    for items in ([(item, str(path))], [(item, str(path))] * 3):
        asyncio.run(bot._send_media(update, context_for(), items, "en", lossless=True))
    assert len(sent) == 4 and all(name.startswith("MumuDownloader_2") and name.endswith(".jpg") for name in sent)
    assert sent[1].endswith("_1.jpg") and sent[3].endswith("_3.jpg")


# ── inline mode: the site for premium users ──────────────────────────────────

def test_the_unadvertised_site_is_there_for_premium_users(inlined, monkeypatch):
    link = f"https://www.{unadvertised()[0]}.com/watch?v=abcdefghijk"
    monkeypatch.setattr(inlined.bot.family_link, "has_paid", lambda user_id: False)
    results, kwargs = _ask(inlined, link)
    assert results == [] and kwargs["button"].text == "Not available in inline mode"
    monkeypatch.setattr(inlined.bot.family_link, "has_paid", lambda user_id: user_id == PERSON)
    results, kwargs = _ask(inlined, link)
    assert kwargs["button"] is None and results[0].id == "fetch"


# ── a link sent again ────────────────────────────────────────────────────────

def test_a_repeated_link_answered_from_what_is_kept_is_not_counted(db, picker):
    bot, _ = picker
    db.init_db()
    with connect() as conn:
        conn.execute(f"DELETE FROM {db.DB_SCHEMA}.download_events")
        conn.commit()

    def used():
        return db.download_allowance(PERSON)["day"]

    db.record_download(PERSON), db.record_download(PERSON)
    asyncio.run(bot._uncount_repeat(PERSON))
    assert used() == 2

    async def repeated():
        bot._REPEAT.set(True)
        await bot._uncount_repeat(PERSON)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(bot, "uncount_download", db.uncount_download)
        asyncio.run(repeated())
    assert used() == 1


def test_a_donation_in_another_bot_lifts_the_daily_limit_too(db, monkeypatch):
    bot = load("downloader_bot", "bot")
    db.init_db()
    monkeypatch.setattr(db, "DOWNLOADS_PER_DAY", 1)
    monkeypatch.setattr(bot, "download_allowance", db.download_allowance)
    monkeypatch.setattr(bot.family_link, "has_paid", lambda user_id: False)
    db.record_download(PERSON + 1)
    assert not bot._allowance_of(PERSON + 1)["allowed"]
    monkeypatch.setattr(bot.family_link, "has_paid", lambda user_id: True)
    allowance = bot._allowance_of(PERSON + 1)
    assert allowance["allowed"] and allowance["donor"] and allowance["day_max"] == 4


# ── the technical survey ─────────────────────────────────────────────────────

@pytest.fixture()
def survey(family, monkeypatch):
    features = load("downloader_bot", "shared_features")
    link = features.family_link
    for name, value in (("_enabled", True), ("_bot_id", "downloaderbot")):
        monkeypatch.setattr(link, name, value)
    monkeypatch.setattr(features, "_account_day", None)
    monkeypatch.setattr(features, "_accounts", {})
    monkeypatch.setattr(features, "_account_days", [])
    monkeypatch.setattr(features, "is_not_counted", lambda user_id: user_id == 1)
    with connect() as conn:
        conn.execute(f"DELETE FROM {link.FAMILY_SCHEMA}.daily_stats")
        conn.commit()
    features.take_stats()
    return features


def _stored(link):
    with connect() as conn:
        return {(str(day), metric, key): n for day, metric, key, n in conn.execute(
            f"SELECT day, metric, key, n FROM {link.FAMILY_SCHEMA}.daily_stats").fetchall()}


def test_the_most_one_account_uses_is_kept_and_not_whose(survey, monkeypatch):
    days = [dt.date(2026, 12, 25)]
    monkeypatch.setattr(survey, "_utc_today", lambda: days[-1])
    for user, n in ((10, 3), (11, 12), (12, 1), (1, 500)):
        for _ in range(n):
            survey.note_account(user, "downloads")
    survey.note_account(10, "kb_in", 900)
    survey._flush_stats_now()
    stored = _stored(survey.family_link)
    assert {key[1:]: n for key, n in stored.items()} == {("most_by_one", "downloads"): 12, ("most_by_one", "kb_in"): 900}
    # The next day: yesterday's numbers in full, under yesterday.
    days.append(dt.date(2026, 12, 26))
    survey.note_account(10, "downloads", 2)
    survey._flush_stats_now()
    stored = {key: n for key, n in _stored(survey.family_link).items() if key[0] == "2026-12-25"}
    assert stored[("2026-12-25", "most_by_one", "downloads")] == 12
    assert stored[("2026-12-25", "accounts_by_downloads", "<=1")] == 1
    assert stored[("2026-12-25", "accounts_by_downloads", "<=3")] == 1
    assert stored[("2026-12-25", "accounts_by_downloads", "<=19")] == 1


def test_the_operator_reads_it_with_survey(survey):
    manager = load("manager_bot", "bot")
    for metric, key, n in (("kb_in", "private", 3 * 1024), ("kb_in", "group", 1024), ("kb_out", "private", 2048),
                           ("sent_by", "private:fetched", 4), ("took_s", ">180", 1), ("took_s", "<=5", 2),
                           ("memory_mb", "used", 220), ("memory_mb", "cached_files", 30), ("memory_mb", "samples", 2),
                           ("link_site", "tiktok", 4)):
        survey.note_stat(metric, key, n)
    survey.note_account(77, "downloads", 9)
    survey._flush_stats_now()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(manager.family_link, "_enabled", True)
        report, plain = manager._survey_report(7), manager._stats_report(7)
    assert "Traffic: 4.0 MB in, 2.0 MB out" in report and "private: 3.0 MB in (75%), 2.0 MB out (100%)" in report
    assert "Most by one account in a day: 9 downloads" in report and "<=5: 2 · >180: 1" in report
    assert "110 MB used and 15 MB of cached files" in report and "77" not in report
    assert "tiktok" in plain and "took_s" not in plain and "tiktok" not in report


# ── memory given back ────────────────────────────────────────────────────────

def test_cached_files_are_let_go_only_when_there_are_many(monkeypatch, tmp_path):
    resources = load("downloader_bot", "resources")
    image, volume = tmp_path / "image", tmp_path / "volume"
    volume.mkdir()
    (volume / "big").write_bytes(b"x" * 100_000), (volume / "small").write_bytes(b"x")
    image.write_text("/usr/bin/first\n/no/such/file\n")
    forgotten, cached = [], [4]
    monkeypatch.setattr(resources, "IMAGE_FILES", image)
    monkeypatch.setenv("RAILWAY_VOLUME_MOUNT_PATH", str(volume))
    monkeypatch.setattr(resources, "memory_cache_mb", lambda: cached[0])
    forget = resources._forget_files
    monkeypatch.setattr(resources, "_forget_files", lambda paths: (forgotten.append(paths), forget(paths)))
    assert resources.drop_file_cache() == 0 and forgotten == []
    cached[0] = 300
    assert resources.drop_file_cache() == 0 and len(forgotten) == 3
    assert any(path.endswith("resources.py") for path in forgotten[0])
    assert forgotten[1] == [str(volume / "big")] and forgotten[2] == ["/usr/bin/first", "/no/such/file"]
    monkeypatch.setattr(resources, "memory_cache_mb", lambda: None)
    assert resources.drop_file_cache() == 0 and len(forgotten) == 3


def test_telegram_loads_without_the_passport_package():
    import subprocess
    import sys
    done = subprocess.run([sys.executable, "-c", (
        "import sys, main; main.load_telegram_without_passport(); import telegram.ext\n"
        "assert not [name for name in sys.modules if name.startswith('cryptography')]\n"
        "import cryptography.hazmat.primitives.ciphers.aead")], cwd=os.path.dirname(os.path.dirname(__file__)),
        capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
