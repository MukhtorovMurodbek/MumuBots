# What main.py and the modules every bot shares do.
import ast
import asyncio
import base64
import contextvars
import json
import logging
import os
import signal
import subprocess
import sys
import textwrap
import time
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import main
import psycopg
import pytest
from telegram import BotCommand, CallbackQuery, Chat, Message, Update, User, Video
from telegram.error import BadRequest, Forbidden, RetryAfter, TimedOut

from conftest import ROOT, connect, load, unadvertised


# ── walls, secrets and TLS ──

sandbox = main.own_module("sandbox")
redact = main.own_module("redact")
LINUX = sys.platform == "linux"
LANDLOCK = LINUX and sandbox.landlock_abi() > 0
SECCOMP = LINUX and sandbox.describe().find("seccomp") >= 0 and "no seccomp" not in sandbox.describe()

PROBE = textwrap.dedent("""
    import json, os, socket, sys
    out = {}
    def attempt(name, fn):
        try:
            fn(); out[name] = "allowed"
        except Exception as exc:
            out[name] = type(exc).__name__
    attempt("secret", lambda: open(sys.argv[1]).read())
    attempt("own", lambda: open(os.path.join(sys.argv[2], "out.txt"), "w").write("ok"))
    attempt("parent_environ", lambda: open("/proc/%d/environ" % os.getppid(), "rb").read())
    attempt("tcp", lambda: socket.socket(socket.AF_INET, socket.SOCK_STREAM).close())
    attempt("udp", lambda: socket.socket(socket.AF_INET6, socket.SOCK_DGRAM).close())
    attempt("unix", lambda: socket.socket(socket.AF_UNIX, socket.SOCK_STREAM).close())
    print(json.dumps(out))
""")


@pytest.fixture
def places(tmp_path):
    secret_dir, job = tmp_path / "volume", tmp_path / "job"
    secret_dir.mkdir()
    job.mkdir()
    secret = secret_dir / "secret"
    secret.write_text("not for strangers\n")
    return secret, job


def _walled(secret, job):
    argv = sandbox.wrap([sys.executable, "-c", PROBE, str(secret), str(job)], [str(job)])
    done = subprocess.run(argv, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout.strip().splitlines()[-1])


@pytest.mark.skipif(not LANDLOCK, reason="this kernel has no Landlock")
def test_a_walled_in_program_keeps_to_its_own_folder(places):
    secret, job = places
    seen = _walled(secret, job)
    assert seen["own"] == "allowed" and (job / "out.txt").read_text() == "ok"
    assert seen["secret"] == "PermissionError"
    assert seen["parent_environ"] == "PermissionError"


@pytest.mark.skipif(not SECCOMP, reason="no seccomp filter for this machine")
def test_a_walled_in_program_has_no_internet_sockets(places):
    seen = _walled(*places)
    assert seen["tcp"] == "PermissionError" and seen["udp"] == "PermissionError"
    assert seen["unix"] == "allowed"


def test_the_walls_can_be_switched_off(monkeypatch):
    monkeypatch.setenv("SANDBOX", "0")
    assert sandbox.wrap(["ffprobe", "x"], ["/tmp"]) == ["ffprobe", "x"]
    assert sandbox.restrict(["/tmp"]) == []


@pytest.mark.skipif(not LINUX, reason="Linux only")
def test_a_protected_process_hides_its_environment_from_its_own_children():
    code = textwrap.dedent(f"""
        import os, subprocess, sys
        sys.path.insert(0, {str(ROOT / "shared" / "security")!r})
        import sandbox
        assert sandbox.protect_this_process()
        child = "import os\\ntry:\\n    open('/proc/%d/environ' % os.getppid(), 'rb').read(); print('read')\\nexcept PermissionError:\\n    print('refused')"
        print(subprocess.run([sys.executable, "-c", child], capture_output=True, text=True).stdout.strip())
    """)
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60,
                          env=dict(os.environ, SOME_TEST_SECRET="x" * 20))
    assert done.stdout.strip() == "refused", done.stderr


def test_secrets_leave_the_environment_but_still_reach_the_bots(monkeypatch):
    monkeypatch.setattr(main, "_SECRETS", {})
    monkeypatch.setenv("SBOT_TOKEN", "123456:" + "A" * 35)
    monkeypatch.setenv("CBOT_PAYMENT_PROVIDER_TOKEN_USD", "provider-token-123")
    monkeypatch.setenv("TELEGRAM_API_HASH", "f" * 32)
    monkeypatch.setenv("DBOT_YT_PROXY", "http://user:pass@proxy.example:8080")
    monkeypatch.setenv("FLOOD_UPDATES_PER_MINUTE", "40")
    real = os.environ["DATABASE_URL"]
    try:
        main._hold_secrets()
        for name in ("SBOT_TOKEN", "CBOT_PAYMENT_PROVIDER_TOKEN_USD", "TELEGRAM_API_HASH",
                     "DBOT_YT_PROXY", "DATABASE_URL"):
            assert name not in os.environ
        assert os.environ["FLOOD_UPDATES_PER_MINUTE"] == "40"
        bot = next(b for b in main.discover()[0] if b.folder == "sticker")
        assert main.setting(bot, "SBOT_TOKEN") == "123456:" + "A" * 35
        assert main.setting(bot, "DATABASE_URL") == real
        child = subprocess.run([sys.executable, "-c", "import os; print(sorted(os.environ))"],
                               capture_output=True, text=True).stdout
        assert "SBOT_TOKEN" not in child and "DATABASE_URL" not in child
        command, env = main.child_command([bot])
        assert env["SBOT_TOKEN"] == "123456:" + "A" * 35
    finally:
        os.environ["DATABASE_URL"] = real


def test_secret_settings_are_told_apart():
    for name in ("SBOT_TOKEN", "DATABASE_URL", "LOCAL_DATABASE_URL", "TELEGRAM_API_HASH", "DBOT_COBALT_API_KEY",
                 "DBOT_PROXY", "DBOT_YT_PROXY", "SBOT_PAYMENT_PROVIDER_TOKEN_USD"):
        assert main.is_secret_setting(name), name
    for name in ("SBOT_USERNAME", "ADMIN_ID", "BACKUP_PUBLIC_KEY", "DBOT_COOKIES_FILE",
                 "TELEGRAM_API_ID", "FLOOD_UPDATES_PER_MINUTE"):
        assert not main.is_secret_setting(name), name


def test_a_remote_database_is_reached_over_tls(monkeypatch):
    monkeypatch.delenv("DATABASE_SSLMODE", raising=False)
    monkeypatch.delenv("DATABASE_SSLROOTCERT", raising=False)
    remote = "postgresql://postgres.ref:pw@aws-0-eu-central-1.pooler.supabase.com:5432/postgres"
    assert main.with_tls(remote) == remote + "?sslmode=require"
    assert main.with_tls(remote + "?application_name=x") == remote + "?application_name=x&sslmode=require"
    assert main.with_tls(remote + "?sslmode=disable") == remote + "?sslmode=disable"
    for local in ("postgresql://postgres@localhost:5433/postgres", "postgresql://p:p@127.0.0.1/db"):
        assert main.with_tls(local) == local
    monkeypatch.setenv("DATABASE_SSLROOTCERT", "/etc/ssl/supabase.crt")
    assert main.with_tls(remote) == remote + "?sslmode=verify-full&sslrootcert=%2Fetc%2Fssl%2Fsupabase.crt"
    monkeypatch.setenv("DATABASE_SSLMODE", "prefer")
    monkeypatch.delenv("DATABASE_SSLROOTCERT")
    assert main.with_tls(remote) == remote + "?sslmode=prefer"


def test_secrets_are_taken_out_of_text(monkeypatch):
    monkeypatch.setattr(main.FAMILY_PROCESS, "secret_values", frozenset({"cookie-value-0123456789"}), raising=False)
    tail = "AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw"
    said = (f"GET https://api.telegram.org/bot123456789:{tail}/getMe failed; "
            "postgresql://postgres.ref:hunter2hunter2@db.example:5432/postgres; api_hash=0123456789abcdef; "
            "AGE-SECRET-KEY-1" + "Q" * 58 + "; cookie cookie-value-0123456789")
    cleaned = redact.redact(said)
    for secret in (tail, "hunter2hunter2", "0123456789abcdef",
                   "AGE-SECRET-KEY-1", "cookie-value-0123456789"):
        assert secret not in cleaned, secret
    assert "db.example:5432" in cleaned and "api.telegram.org" in cleaned


def test_the_log_filter_cleans_a_traceback_too():
    try:
        raise RuntimeError("connect to postgresql://u:topsecretpw@db.example/x failed")
    except RuntimeError:
        record = logging.getLogger("t").makeRecord("t", logging.ERROR, __file__, 1, "token %s",
                                                   ("123456789:" + "B" * 35,), sys.exc_info())
    assert redact.RedactingFilter().filter(record)
    text = logging.Formatter().format(record)
    assert "topsecretpw" not in text and "B" * 35 not in text and "[redacted]" in text


def test_strangers_stop_at_managerbots_outer_wall(monkeypatch):
    bot = load("manager", "bot")
    from telegram.ext import ApplicationHandlerStop
    monkeypatch.setattr(bot, "ADMIN_IDS", {42})
    handled = []

    async def from_stranger(update, context, admin_ids, bots):
        handled.append(update.effective_user.id if update.effective_user else None)
        if update.message == "boom":
            raise RuntimeError("the contact flow failed")

    monkeypatch.setattr(bot.contact, "from_stranger", from_stranger)
    operator = SimpleNamespace(effective_user=SimpleNamespace(id=42), message=object(), callback_query=None)
    assert asyncio.run(bot.strangers_stop_here(operator, None)) is None
    for update in (SimpleNamespace(effective_user=SimpleNamespace(id=7), message=object(), callback_query=None),
                   SimpleNamespace(effective_user=SimpleNamespace(id=7), message="boom", callback_query=None),
                   SimpleNamespace(effective_user=SimpleNamespace(id=7), message=None,
                                   callback_query=SimpleNamespace()),
                   SimpleNamespace(effective_user=None, message=None, callback_query=None)):
        with pytest.raises(ApplicationHandlerStop):
            asyncio.run(bot.strangers_stop_here(update, None))
    assert handled == [7, 7, 7, None]


def test_no_plain_copy_of_the_database_goes_to_telegram_in_production(monkeypatch):
    bot = load("manager", "bot")
    offline_key = load("manager", "offline_key")
    monkeypatch.delenv("BACKUP_PUBLIC_KEY", raising=False)
    monkeypatch.setenv("RAILWAY_ENVIRONMENT", "production")
    with pytest.raises(offline_key.OfflineKeyError):
        bot._for_telegram(b"PK...", {"size": 5}, "copy.zip")
    monkeypatch.setenv("MBOT_ALLOW_PLAIN_BACKUPS", "1")
    data, _, name, line = bot._for_telegram(b"PK...", {"size": 5}, "copy.zip")
    assert data == b"PK..." and name == "copy.zip" and "Not encrypted" in line


@pytest.mark.skipif(not LANDLOCK, reason="this kernel has no Landlock")
def test_the_walled_in_worker_still_converts_office_files(tmp_path):
    office = load("convert", "office_convert")
    if not office.soffice_path():
        pytest.skip("LibreOffice is not installed")
    from docx import Document
    document = Document()
    document.add_paragraph("Walls up, and the document still converts.")
    source = tmp_path / "in.docx"
    document.save(source)
    job = {"in_paths": [str(source)], "src_ext": "docx", "target_ext": "pdf", "work_dir": str(tmp_path),
           "stem": "walls", "max_pixels": 50_000_000, "max_memory_mb": 0}
    done = subprocess.run([sys.executable, "-u", str(ROOT / "main.py"), "--module", "convert.convert_worker",
                           json.dumps(job)], capture_output=True, text=True, timeout=300, cwd=str(ROOT))
    outcome = json.loads([line for line in done.stdout.splitlines() if line.strip()][-1])
    assert outcome["ok"], (outcome, done.stderr[-2000:])
    assert open(outcome["path"], "rb").read(5) == b"%PDF-"
    assert not [p for p in tmp_path.iterdir() if p.name.startswith("walls-") and p.name.endswith("-contents")]


# ── people counts, payments and process groups ──

SITE, SHORT, MEDIA = unadvertised()

STICKER = "sticker"
ANON = "anon"
MANAGER = "manager"


@pytest.fixture(scope="module")
def family():
    sticker_db = load(STICKER, "db")
    sticker_db.init_db()
    load(ANON, "db").init_db()
    load(MANAGER, "db").init_db()
    link = load(STICKER, "family_link")
    link.init_family_schema()
    return link


# ── unique people ────────────────────────────────────────────────────────────

BOTS = [(STICKER, "sticker_bot"), (ANON, "anon_bot"), (MANAGER, "manager_bot")]
EVERYONE_SCHEMAS = ["sticker_bot", "anon_bot"]


def _activity(schema: str, users, when: datetime) -> None:
    with connect() as conn:
        conn.execute(
            f'INSERT INTO "{schema}".activity_events (user_id, occurred_at) '
            f"SELECT unnest(%s::bigint[]), %s", (list(users), when))


@pytest.fixture(scope="module")
def activity(family):
    now = datetime.now(timezone.utc)
    _activity("sticker_bot", range(1, 301), now - timedelta(days=2))
    _activity("sticker_bot", range(1, 11), now - timedelta(days=1))
    _activity("sticker_bot", [1, 1, 1], now - timedelta(days=1))
    load(ANON, "db").record_activity_batch([5, 400])
    _activity("manager_bot", [777000, 9], now)
    return now


def test_people_live_counts_each_person_once(activity):
    manager_db = load(MANAGER, "db")
    today = activity.date()
    two_days_ago = today - timedelta(days=2)
    assert manager_db.people_live(BOTS, EVERYONE_SCHEMAS, two_days_ago, two_days_ago)[STICKER] == 300

    counts = manager_db.people_live(BOTS, EVERYONE_SCHEMAS, two_days_ago, today)
    assert counts[STICKER] == 300
    assert counts[ANON] == 2
    assert counts[MANAGER] == 2
    # 5 used both bots, 400 only AnonBot; the anon pseudonyms open to the same people.
    assert counts[manager_db.EVERYONE] == 301

    counts = manager_db.people_live(BOTS, EVERYONE_SCHEMAS, today, today)
    assert counts.get(STICKER, 0) == 0 and counts[ANON] == 2


def test_people_counts_keep_numbers_and_nothing_about_who(activity):
    manager_db = load(MANAGER, "db")
    today = activity.date()
    two_days_ago = today - timedelta(days=2)
    with connect() as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS family.people_by_day (day DATE, marks BYTEA)")

    assert manager_db.record_people_counts(BOTS, EVERYONE_SCHEMAS, now=activity) > 0
    days = manager_db.people_stored(manager_db.DAY, two_days_ago, today)
    assert days[two_days_ago][STICKER] == 300
    assert today not in days                       # not over yet
    assert manager_db.record_people_counts(BOTS, EVERYONE_SCHEMAS, now=activity) == 0

    # Once the month is over, its count is written too.
    month = two_days_ago.replace(day=1)
    after = datetime.combine(manager_db._next_month(month), datetime.min.time(),
                             tzinfo=timezone.utc) + timedelta(hours=2)
    manager_db.record_people_counts(BOTS, EVERYONE_SCHEMAS, now=after)
    assert manager_db.people_stored(manager_db.MONTH, month, month)[month][STICKER] == 300

    with connect() as conn:
        columns = {name: kind for name, kind in conn.execute(
            "SELECT column_name, data_type FROM information_schema.columns "
            "WHERE table_schema = 'family' AND table_name = 'people_counts'").fetchall()}
        old_table = conn.execute("SELECT to_regclass('family.people_by_day')").fetchone()[0]
    assert columns == {"period": "text", "start": "date", "bot": "text", "people": "integer"}
    assert old_table is None


def test_people_range_arguments():
    bot = load(MANAGER, "bot")
    today = datetime(2026, 10, 24).date()
    assert bot._people_range([], today) is None
    assert bot._people_range(["7"], today) == (datetime(2026, 10, 18).date(), today, False)
    assert bot._people_range(["2026-02"], today) == (
        datetime(2026, 2, 1).date(), datetime(2026, 2, 28).date(), True)
    assert bot._people_range(["2026-09-15", "2026-09-01"], today) == (
        datetime(2026, 9, 1).date(), datetime(2026, 9, 15).date(), False)
    assert bot._people_range(["2026-10-01"], today) == (datetime(2026, 10, 1).date(), today, False)
    with pytest.raises(ValueError):
        bot._people_range(["soon"], today)


# ── payments ─────────────────────────────────────────────────────────────────

def test_refunded_payment_stays_refunded(family):
    db = load(STICKER, "db")
    db.record_star_invoice(11, "someone", 50, "donation", "pay-refund")
    db.update_star_transaction("pay-refund", "refunded", "charge-r")
    db.update_star_transaction("pay-refund", "paid", "charge-r")
    with connect() as conn:
        status, username = conn.execute(
            "SELECT status, username FROM sticker_bot.star_transactions WHERE payload = %s",
            ("pay-refund",)).fetchone()
    assert (status, username) == ("refunded", "someone")


def test_topup_whose_answer_was_lost_is_not_credited_twice(family, monkeypatch):
    real = family._connect
    commits = {"n": 0}

    class LosesFirstAnswer:
        def __enter__(self):
            self._cm = real()
            self._conn = self._cm.__enter__()
            return self

        def __exit__(self, *exc):
            return self._cm.__exit__(*exc)

        def __getattr__(self, name):
            return getattr(self._conn, name)

        def commit(self):
            self._conn.commit()
            commits["n"] += 1
            if commits["n"] == 1:
                raise psycopg.OperationalError("server closed the connection unexpectedly")

    monkeypatch.setattr(family, "_connect", LosesFirstAnswer)
    monkeypatch.setattr(family, "_TOPUP_BACKOFF_SECONDS", (0, 0))
    result = family.topup(4242, 100, "test", charge_id="charge-lost")
    monkeypatch.setattr(family, "_connect", real)

    assert result["recovered"] is True and result["credited"] > 0
    assert family.star_balance(4242) == result["credited"] + result["bonus"]
    assert family.topup(4242, 100, "test", charge_id="charge-lost") is None
    assert family.star_balance(4242) == result["credited"] + result["bonus"]
    assert json.loads(family.charge_claim("charge-lost"))["credited"] == result["credited"]


def test_alert_made_while_the_database_is_down_is_sent_later(family, monkeypatch):
    real = family._connect

    def down():
        raise psycopg.OperationalError("could not connect to server")

    monkeypatch.setattr(family, "_enabled", True)
    monkeypatch.setattr(family, "_bot_id", STICKER)
    monkeypatch.setattr(family, "_connect", down)
    family.report_event_soon("critical", "payment", "fix this charge by hand", keep=True)
    family.report_event_soon("info", "noise", "may be lost", keep=False)
    assert len(family._outbox) == 1

    monkeypatch.setattr(family, "_connect", real)
    assert family.flush_outbox() == 1 and not family._outbox
    with connect() as conn:
        message, = conn.execute("SELECT message FROM family.events WHERE kind = 'payment'").fetchone()
    assert message.startswith("fix this charge by hand (held")


def test_free_conversion_never_reads_the_wallet(monkeypatch):
    runner = load("convert", "convert_runner")
    link = load("convert", "family_link")

    def wallet(*args, **kwargs):
        raise AssertionError("the wallet was touched")

    monkeypatch.setattr(link, "spend_stars", wallet)
    job = type("Job", (), {"price": 0, "user_id": 1, "size": 10})()
    assert asyncio.run(runner.ConvertRunner.charge(None, job)) == 0


def test_process_groups(monkeypatch):
    import main
    everything = main.discover()[0]
    monkeypatch.delenv("BOT_PROCESSES_CHILD", raising=False)

    def groups(setting, bots=everything, flags=()):
        monkeypatch.setenv("BOT_PROCESSES", setting)
        found = main.process_groups(bots, everything, set(flags))
        return None if found is None else [[bot.folder for bot in group] for group in found]

    assert groups("manager;convert") == [["manager"], ["convert"], ["sticker", "download", "anon"]]
    assert groups("manager;convert;sticker,anon") == [["manager"], ["convert"], ["sticker", "anon"], ["download"]]
    assert groups("one") is None and groups("") is None
    assert groups("separate") == [[bot.folder] for bot in everything]
    assert groups("", flags=["--separate"]) == groups("separate")
    chosen = main.select(everything, ["convert", "sticker"])
    assert groups("manager;convert", bots=chosen) == [["convert"], ["sticker"]]
    for wrong in ("manager;manager,convert", "manager;nobody"):
        with pytest.raises(SystemExit):
            groups(wrong)

    command, env = main.child_command(main.select(everything, ["sticker", "anon"]))
    assert command[-2:] == ["sticker", "anon"] and env["BOT_PROCESSES_CHILD"] == "1" and "BOT_PROCESSES" not in env


def test_startup_waits_for_the_database_instead_of_ending(monkeypatch):
    import main
    clock = {"now": 0.0}
    pauses = []

    class GaveUp(Exception):
        pass

    def sleep(seconds):
        pauses.append(seconds)
        clock["now"] += seconds
        if len(pauses) == 40:
            raise GaveUp

    def refused(*args, **kwargs):
        raise psycopg.OperationalError("connection to server at 10.0.0.1 failed: Connection refused")

    monkeypatch.setattr(psycopg, "connect", refused)
    with pytest.raises(GaveUp):
        main._database_problem("postgresql://u:p@db.internal:5432/x", sleep=sleep, clock=lambda: clock["now"])
    assert max(pauses) == main.DB_RETRY_MAX_SECONDS and clock["now"] > 25 * 60

    def wrong_password(*args, **kwargs):
        raise psycopg.OperationalError('FATAL:  password authentication failed for user "u"')

    monkeypatch.setattr(psycopg, "connect", wrong_password)
    assert "password" in main._database_problem("postgresql://u:p@db.internal:5432/x", sleep=sleep)


# ── downloader ───────────────────────────────────────────────────────────────

def _token(payload: dict) -> str:
    part = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
    return f"eyJhbGciOiJIUzI1NiJ9.{part}.c2ln"


def test_instagram_post_photos_come_once(monkeypatch):
    resolvers = load("download", "resolvers")
    tokens = []
    for n in (1, 2):
        for force in (False, True):
            tokens.append(_token({"url": f"https://scontent.cdninstagram.com/p{n}.jpg?stp=x{force}",
                                  "filename": f"photo{n}.jpg", "force": force}))
    body = " ".join(f'"https://cdn.downloadgram.org/?token={t}"' for t in tokens)

    class Response:
        status_code = 200
        text = body

        def raise_for_status(self):
            pass

    async def fake_get(*args, **kwargs):
        return Response()

    monkeypatch.setattr(resolvers, "_get", fake_get)
    found = asyncio.run(resolvers._ig_downloadgram("https://www.instagram.com/p/De2cXNogTft/"))
    assert [item.filename for item in found.items] == ["photo1.jpg", "photo2.jpg"]
    assert all(item.url.endswith(tokens[i]) for item, i in zip(found.items, (1, 3)))


def test_format_picker_fits_the_budget_and_prefers_h264():
    video = load("download", "video")
    mb = 1024 * 1024
    info = {"duration": 3600, "formats": [
        {"format_id": "137", "vcodec": "avc1.640028", "acodec": "none", "height": 1080, "filesize": 400 * mb},
        {"format_id": "248", "vcodec": "vp9", "acodec": "none", "height": 1080, "filesize": 300 * mb},
        {"format_id": "136", "vcodec": "avc1.4d401f", "acodec": "none", "height": 720, "filesize": 150 * mb},
        {"format_id": "140", "vcodec": "none", "acodec": "mp4a.40.2", "abr": 129, "filesize": 20 * mb},
        {"format_id": "251", "vcodec": "none", "acodec": "opus", "abr": 160, "filesize": 18 * mb},
        {"format_id": "sb0", "vcodec": "none", "acodec": "none", "ext": "mhtml", "format_note": "storyboard"},
    ]}
    assert video.pick_format(info, 1000 * mb) == "137+140"
    # H.264 plays in every Telegram app, so it wins over a sharper VP9 that also fits.
    assert video.pick_format(info, 340 * mb) == "136+140"
    info["formats"] = [fmt for fmt in info["formats"] if fmt["format_id"] != "136"]
    assert video.pick_format(info, 340 * mb) == "248+140"
    assert video.pick_format(info, 10 * mb) is None
    assert video.sizes_known(info)


def test_delivery_cache_reuses_and_evicts(tmp_path, monkeypatch):
    cache = load("download", "delivery_cache")
    clock = {"now": 1000.0}
    monkeypatch.setattr(cache, "_clock", lambda: clock["now"])
    cache.configure(str(tmp_path))
    user = 31337

    def deliver(url: str) -> None:
        cache.note_link(user, SITE, url)
        path = tmp_path / f"{abs(hash(url))}.mp4"
        path.write_bytes(b"x" * 1000)
        assert cache.keep(user, SITE, url, [("item", str(path))])

    for n in range(cache.PER_USER + 1):
        deliver(f"https://{SHORT}/{n}")
        clock["now"] += 1
    assert not cache.has(user, SITE, f"https://{SHORT}/0")
    assert cache.has(user, SITE, f"https://{SHORT}/{cache.PER_USER}")

    entry = cache.take(user, SITE, f"https://{SHORT}/1")
    assert entry is not None and os.path.exists(entry.items[0][1])
    cache.release(entry)

    clock["now"] += cache.MAX_LIFE_SECONDS + 1
    assert cache.take(user, SITE, f"https://{SHORT}/1") is None
    cache.drop(user)


# ── resources and updates ────────────────────────────────────────────────────

def test_memory_leaves_out_the_disk_cache():
    resources = load(STICKER, "resources")
    assert resources._reclaimable_cache({"active_file": 100, "inactive_file": 50, "shmem": 30}) == 120
    assert resources._reclaimable_cache(
        {"total_active_file": 10, "total_inactive_file": 5, "total_shmem": 0}, "total_") == 15


def test_per_user_updates_drop_extras_but_keep_payments():
    features = load(STICKER, "shared_features")

    class Thing:
        def __init__(self, **kw):
            self.__dict__.update(kw)

    def update(paid=False, checkout=False):
        return Thing(effective_user=Thing(id=7), effective_chat=Thing(id=7),
                     message=Thing(successful_payment=object() if paid else None),
                     pre_checkout_query=object() if checkout else None)

    async def scenario():
        processor = features.PerUserUpdateProcessor(waiting_max=2)
        gate = asyncio.Event()
        ran = []

        async def work(name):
            await gate.wait()
            ran.append(name)

        tasks = [asyncio.create_task(processor.do_process_update(update(), work(n))) for n in range(5)]
        tasks.append(asyncio.create_task(processor.do_process_update(update(paid=True), work("paid"))))
        await asyncio.sleep(0)
        await processor.do_process_update(update(checkout=True), asyncio.sleep(0))
        gate.set()
        await asyncio.gather(*tasks)
        return processor.dropped, ran

    dropped, ran = asyncio.run(scenario())
    assert dropped == 2
    assert "paid" in ran and len(ran) == 4


# ── problem reports and daily counts ──

sf = load("convert", "shared_features")
problems = load("convert", "problems")
i18n = load("convert", "i18n")


@pytest.fixture()
def fresh(monkeypatch):
    monkeypatch.setattr(sf, "_repeats", type(sf._repeats)())
    monkeypatch.setattr(sf, "note_occurrence", lambda *a: None)
    sf.remember_chat_lang(1, "en")
    sf.remember_chat_lang(2, "en")


def send(chat, code):
    kwargs = {}
    _, _, text = asyncio.run(sf.note_problem(chat, None, "It broke." + problems.code_line(code), kwargs))
    return text, sf._has_report(kwargs.get("reply_markup"))


def test_a_download_timeout_asks_for_details_only_once_it_keeps_happening(fresh):
    first, button = send(1, "CV-DOWNLOAD")
    assert not button
    assert first == "It broke.\nAnonymous technical report saved.\n🆔 CV-DOWNLOAD"
    assert not send(1, "CV-DOWNLOAD")[1]
    assert not send(2, "CV-DOWNLOAD")[1]               # someone else's count is their own
    third, button = send(1, "CV-DOWNLOAD")
    assert button and "More details can be sent, by choice." in third


def test_crash_erase_feedback_and_a_stray_reply_always_ask(fresh):
    for code in ("FM-CRASH", "CV-CRASH", "FM-ERASE", "FM-FEEDBACK-FAILED", "AN-REPLY-NO-MATCH"):
        text, button = send(1, code)
        assert button, code
        assert text.endswith(i18n.t("en", "problem_logged_note_optin") + "\n" + problems.MARK + code)


def test_a_message_that_explains_itself_never_asks_and_has_no_report_line(fresh):
    for _ in range(5):
        text, button = send(1, "CV-NO-EXTENSION")
        assert not button and "report" not in text.lower()


def test_report_markup_counts_the_occurrence_it_is_for(fresh):
    """ConvertBot builds the button before the message goes out: the third time already has it."""
    for _ in range(2):
        send(1, "CV-TIMEOUT")
    assert sf.report_markup("en", "CV-TIMEOUT", "ABCDEF", chat_id=1) is not None
    assert sf.report_markup("en", "CV-TIMEOUT", "ABCDEF", chat_id=2) is None
    assert sf.report_markup("en", "CV-RESTARTED", "ABCDEF") is None    # refunded already: nobody needed
    assert sf.report_markup("en", "FM-CRASH", "ABCDEF") is not None


def test_an_edit_does_not_count_again(fresh):
    asyncio.run(sf.note_problem(1, 7, "x" + problems.code_line("ST-TG-TIMEOUT"), {}))
    for _ in range(4):
        asyncio.run(sf.note_problem(1, 7, "x" + problems.code_line("ST-TG-TIMEOUT"), {}))
    assert len(sf._repeats[(1, "ST-TG-TIMEOUT")]) == 1


def test_a_note_is_replaced_not_doubled_when_the_button_comes(fresh):
    once = sf._with_logged_note("It broke." + problems.code_line("CV-TIMEOUT"), "CV-TIMEOUT", "en")
    again = sf._with_logged_note(once, "CV-TIMEOUT", "en", offered=True)
    assert again.count("Anonymous technical report saved.") == 1
    assert "More details can be sent, by choice." in again


def test_every_bot_and_language_has_the_new_words_and_none_mention_the_owner():
    for folder in ("sticker", "convert", "download", "anon"):
        tr = load(folder, "i18n")
        for lang in ("en", "uz", "ru"):
            for key in ("problem_logged_note", "problem_logged_note_optin", "report_button", "report_disclaimer"):
                assert tr.t(lang, key, code="X", incident="Y") != key, (folder, lang, key)
            assert "owner" not in tr.t(lang, "problem_logged_note").lower()
    for key in ("job_reason_timeout", "job_reason_crash", "job_reason_send_failed"):
        assert "owner" not in i18n.t("en", key, minutes=5).lower()
    assert "owner" not in i18n.t("en", "job_reason_too_large", target="PNG", mb=60, limit=50).lower()


def test_every_code_that_always_asks_is_a_known_fault():
    for code in problems.WANTS_DETAILS:
        assert problems.is_code(code) and problems.reportable(code), code
        assert problems.brief(code), code


def test_a_code_renamed_in_220_is_still_read_under_its_old_name():
    for old, new in problems.RENAMED.items():
        assert new in problems.PROBLEMS and old not in problems.PROBLEMS, old
        assert problems.lookup(old) is problems.PROBLEMS[new]
        assert problems.is_code(old) and problems.brief(old) == problems.brief(new)
        assert (problems.level(old), problems.kind(old)) == (problems.level(new), problems.kind(new))
        assert problems.decode(old) == problems.decode(new)
        assert problems.lookup(new) is problems.PROBLEMS[new]
    assert problems.lookup("XX-NOT-A-CODE") is None


@pytest.fixture()
def family_stats(monkeypatch):
    link = load("download", "family_link")
    link.init_family_schema()
    monkeypatch.setattr(link, "_enabled", True)
    monkeypatch.setattr(link, "_bot_id", "downloaderbot")
    with connect() as conn:
        conn.execute("DELETE FROM family.daily_stats")
        conn.commit()
    stats = load("download", "shared_features")
    stats.take_stats()
    return stats


def test_counts_add_up_per_day_and_say_nothing_about_who(family_stats):
    for site in ("tiktok", "tiktok", "instagram"):
        family_stats.note_stat("link_site", site)
    family_stats._flush_stats_now()
    family_stats.note_stat("link_site", "tiktok")
    family_stats._flush_stats_now()
    with connect() as conn:
        columns = [r[0] for r in conn.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_schema='family' "
            "AND table_name='daily_stats'").fetchall()]
        rows = dict(conn.execute("SELECT key, n FROM family.daily_stats WHERE metric='link_site'").fetchall())
    assert sorted(columns) == ["bot_id", "day", "key", "metric", "n"]
    assert rows == {"tiktok": 3, "instagram": 1}


def test_too_many_keys_fold_into_other(family_stats):
    for i in range(family_stats.STAT_MAX_KEYS + 5):
        family_stats.note_stat("conversion", f"k{i}")
    stats = family_stats.take_stats()
    assert len(stats) == family_stats.STAT_MAX_KEYS + 1 and stats[("conversion", "other")] == 5


def test_managerbot_reports_them(family_stats, monkeypatch):
    family_stats.note_stat("link_site", "tiktok", 3)
    family_stats.note_stat("link_site", "instagram")
    family_stats._flush_stats_now()
    manager = load("manager", "bot")
    monkeypatch.setattr(manager.family_link, "_enabled", True)
    report = manager._stats_report(30)
    assert "Links delivered, by site — 4" in report and "tiktok: 3 (75%)" in report


def _media(file_name=None, mime_type=None, file_size=1):
    return types.SimpleNamespace(file_name=file_name, mime_type=mime_type, file_size=file_size, file_id="x")


def test_ext_of_file():
    bot = load("convert", "bot")
    assert bot._ext_of_file(_media(None, "video/mp4"), "") == "mp4"
    assert bot._ext_of_file(_media(None, "image/gif"), "") == "gif"
    assert bot._ext_of_file(_media("clip.webm", "video/mp4"), "") == "webm"   # the name wins
    assert bot._ext_of_file(_media(None, "application/octet-stream"), "") == ""
    assert bot._ext_of_file(_media(None, None), "mp4") == "mp4"


def test_a_gif_with_no_name_is_taken(monkeypatch):
    """A forwarded GIF: animation AND document set, no file name."""
    bot = load("convert", "bot")
    replies = []

    async def reply_text(text, **_):
        replies.append(text)

    async def lang(*_):
        return "en"

    gif = _media(None, "video/mp4", file_size=10 ** 12)   # too big on purpose: stops before downloading
    msg = types.SimpleNamespace(document=gif, animation=gif, photo=None, video=None, audio=None,
                                voice=None, chat_id=1, reply_text=reply_text)
    update = types.SimpleNamespace(message=msg, effective_user=types.SimpleNamespace(id=1),
                                   effective_chat=types.SimpleNamespace(id=1, type="private"))
    monkeypatch.setattr(bot.i18n, "get_lang", lang)
    monkeypatch.setattr(bot, "max_file_mb_in", lambda chat_id: 1)
    asyncio.run(bot.convert_receive_file(update, types.SimpleNamespace(user_data={})))
    assert replies and replies[0] != bot.i18n.t("en", "unknown_extension")


# ── whose fault an error is ──

sf_levels = load("sticker", "shared_features")

PERSON = User(id=77, first_name="P", is_bot=False)
PRIVATE = Chat(id=77, type="private")


class FakeBot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id, text, **kwargs):
        self.sent.append({"chat_id": chat_id, "text": text, **kwargs})


class Context:
    def __init__(self, error):
        self.error = error
        self.bot = FakeBot()
        self.user_data, self.chat_data, self.bot_data = {}, {}, {}


def message(**kwargs):
    msg = Message(message_id=1, date=datetime.now(timezone.utc), chat=PRIVATE, from_user=PERSON, **kwargs)
    msg.set_bot(None)
    return msg


def raised_here(exc):
    try:
        raise exc
    except Exception as caught:
        return caught


def handle(error, update):
    events = []
    sf_levels.set_event_hook(lambda level, kind, msg, details, keep=False: events.append((level, kind, msg)))
    ctx = Context(error)
    try:
        asyncio.run(sf_levels.error_handler(update, ctx))
    finally:
        sf_levels.set_event_hook(None)
    return events, ctx.bot.sent


def test_whose_side_each_refusal_is_on():
    assert sf_levels.fault_side(BadRequest("File is too big")) == sf_levels.PERSON_SIDE
    assert sf_levels.fault_side(Forbidden("Forbidden: bot was blocked by the user")) == sf_levels.PERSON_SIDE
    assert sf_levels.fault_side(BadRequest("Not enough rights to send photos to the chat")) == sf_levels.PERSON_SIDE
    assert sf_levels.fault_side(BadRequest("Message is not modified: specified new message content ...")) == sf_levels.HARMLESS
    assert sf_levels.fault_side(BadRequest("Query is too old and response timeout expired")) == sf_levels.HARMLESS
    assert sf_levels.fault_side(TimedOut()) == sf_levels.TELEGRAM_SIDE
    assert sf_levels.fault_side(RetryAfter(5)) == sf_levels.TELEGRAM_SIDE
    assert sf_levels.fault_side(BadRequest("Can't parse entities")) == sf_levels.CRASH  # our text, our bug
    assert sf_levels.fault_side(KeyError("x")) == sf_levels.CRASH


def test_a_file_too_big_is_explained_to_the_person_and_raises_no_alert():
    update = Update(update_id=1, message=message(video=Video("f", "u", 1, 1, 1)))
    events, sent = handle(raised_here(BadRequest("File is too big")), update)
    assert events == []
    assert len(sent) == 1 and "20 MB" in sent[0]["text"] and sent[0]["chat_id"] == 77


def test_a_harmless_refusal_says_nothing_to_anyone():
    update = Update(update_id=1, message=message(text="hi"))
    assert handle(raised_here(BadRequest("Message is not modified")), update) == ([], [])


def test_a_person_who_blocked_the_bot_is_not_a_crash():
    update = Update(update_id=1, message=message(text="hi"))
    events, _ = handle(raised_here(Forbidden("Forbidden: bot was blocked by the user")), update)
    assert events == []


def test_a_telegram_timeout_asks_for_a_retry_and_is_not_a_crash():
    update = Update(update_id=1, message=message(text="hi"))
    events, sent = handle(raised_here(TimedOut()), update)
    assert all(kind != "crash" for _, kind, _ in events)
    assert len(sent) == 1 and "try again" in sent[0]["text"].lower()


def test_a_crash_alert_names_our_line_and_the_kind_of_update_but_not_its_text():
    update = Update(update_id=1, message=message(text="/start secret-payload"))
    events, sent = handle(raised_here(KeyError("pack")), update)
    crash = [msg for level, kind, msg in events if kind == "crash"]
    assert len(crash) == 1 and level_of(events) == "error"
    assert "tests/test_main.py:" in crash[0] and "in raised_here" in crash[0]
    assert "private · command /start" in crash[0] and "secret-payload" not in crash[0]
    assert len(sent) == 1  # the person is told, with the report button, as before


def test_a_button_is_named_by_its_prefix_only():
    query = CallbackQuery(id="q", from_user=PERSON, chat_instance="c", data="pack:12345:edit",
                          message=message(text="x"))
    assert sf_levels.update_kind(Update(update_id=1, callback_query=query)) == "private · button pack"


def level_of(events):
    return next(level for level, kind, _ in events if kind == "crash")


# ── the bound on updates in memory ──

def _update(n: int, user: int) -> Update:
    chat = Chat(id=user, type="private")
    return Update(update_id=n, message=Message(message_id=n, date=datetime.now(timezone.utc), chat=chat,
                                                from_user=User(id=user, first_name="U", is_bot=False),
                                                text="/start"))


def test_polling_waits_at_the_bound_and_resumes():
    shared = load("sticker", "shared_features")

    async def scenario():
        processor = shared.PerUserUpdateProcessor()
        queue = shared.UpdateQueue(processor, limit=3)
        release = asyncio.Event()

        async def handled():
            await release.wait()

        # Three updates of three people are being handled: the bound is reached.
        running = [asyncio.create_task(processor.do_process_update(_update(n, 100 + n), handled()))
                   for n in range(3)]
        await asyncio.sleep(0)
        assert processor.in_flight == 3 and queue.full_now()
        putting = asyncio.create_task(queue.put(_update(9, 200)))
        await asyncio.sleep(0.05)
        assert not putting.done() and queue.qsize() == 0 and queue.held_back == 1
        # python-telegram-bot's stop signal is not an Update: it never waits.
        await asyncio.wait_for(queue.put(object()), timeout=0.5)
        assert queue.qsize() == 1
        await queue.get()
        # One is done: polling goes on at once (well within the one-second fallback).
        release.set()
        await asyncio.wait_for(putting, timeout=0.5)
        await asyncio.gather(*running)
        assert processor.in_flight == 0 and queue.qsize() == 1

    asyncio.run(scenario())


def test_the_bound_can_be_switched_off():
    shared = load("sticker", "shared_features")

    async def scenario():
        processor = shared.PerUserUpdateProcessor()
        processor.in_flight = 10_000
        queue = shared.UpdateQueue(processor, limit=0)
        await asyncio.wait_for(queue.put(_update(1, 1)), timeout=0.5)
        assert queue.qsize() == 1

    asyncio.run(scenario())


def test_a_dropped_or_failed_update_still_counts_down():
    shared = load("sticker", "shared_features")

    async def scenario():
        processor = shared.PerUserUpdateProcessor()

        async def fails():
            raise RuntimeError("handler failed")

        try:
            await processor.do_process_update(_update(1, 1), fails())
        except RuntimeError:
            pass
        assert processor.in_flight == 0 and processor.done.is_set()

    asyncio.run(scenario())


# ── stopping without interrupting anybody ──

OWNER, SOMEONE = 111, 222


def fake_app(**user_data):
    return types.SimpleNamespace(update_queue=asyncio.Queue(), user_data=dict(user_data), handlers={})


def sql(query, *params):
    with connect() as conn:
        cur = conn.execute(query, params or None)
        rows = cur.fetchall() if cur.description else None
        conn.commit()
        return rows


@pytest.fixture()
def bots(monkeypatch):
    """StickerBot's and ConvertBot's lifecycles, as two bots of one process, both idle."""
    load("sticker", "family_link").init_family_schema()
    sql("DELETE FROM family.settings WHERE key LIKE 'stopped:%%'")
    sql("DELETE FROM family.commands")
    sticker, convert = load("sticker", "lifecycle"), load("convert", "lifecycle")
    for module, bot_id in ((sticker, "stickerbot"), (convert, "convertbot")):
        monkeypatch.setattr(module, "_app", fake_app())
        monkeypatch.setattr(module, "_bot_id", bot_id)
        monkeypatch.setattr(module, "_admins", frozenset({OWNER}))
        monkeypatch.setattr(module, "_closing", False)
        monkeypatch.setattr(module, "_stop_requested", False)
        monkeypatch.setattr(module, "_draining", False)
        monkeypatch.setattr(module, "_in_flight", {})
        monkeypatch.setattr(module, "_in_flight_since", {})
        monkeypatch.setattr(module, "_work_sources", {})
        monkeypatch.setattr(module, "STOP_DELAY_SECONDS", 0.01)
    killed = []
    fake_os = types.SimpleNamespace(kill=lambda pid, sig: killed.append(sig), getpid=lambda: 4242,
                                    environ=__import__("os").environ)
    monkeypatch.setattr(sticker, "os", fake_os)
    process = sys.modules["family_process"]
    monkeypatch.setattr(process, "exit_code", 0)
    return types.SimpleNamespace(sticker=sticker, convert=convert, killed=killed, process=process)


async def stop(module, exit_code=0, issued=None):
    answer = await module.soft_stop(exit_code, issued)
    await asyncio.sleep(0.05)
    return answer


async def stop_one(module, issued=None):
    answer = await module.soft_stop_bot(issued)
    await asyncio.sleep(0.05)
    return answer


def test_one_exit_code_for_the_whole_process():
    assert isinstance(sys.modules.get("family_process"), types.ModuleType)
    assert main.FAMILY_PROCESS is sys.modules["family_process"]


def test_idle_bot_is_not_in_use(bots):
    assert bots.sticker.usage_here() == []


def test_somebody_active_lately_is_use(bots):
    bots.sticker._app.user_data[SOMEONE] = {"_last_seen": time.time() - 60}
    reasons = bots.sticker.usage_here()
    assert len(reasons) == 1 and "active" in reasons[0]
    assert str(SOMEONE) not in " ".join(reasons)


def test_the_owner_is_not_use(bots):
    bots.sticker._app.user_data[OWNER] = {"_last_seen": time.time()}
    assert bots.sticker.usage_here() == []


def test_somebody_gone_quiet_is_not_use(bots):
    bots.sticker._app.user_data[SOMEONE] = {"_last_seen": time.time() - 10 * 60}
    assert bots.sticker.usage_here() == []


def test_work_in_progress_is_use(bots):
    async def run():
        async with bots.sticker.busy(5, "interrupted"):
            return bots.sticker.usage_here()
    reasons = asyncio.run(run())
    assert any("slow work" in r for r in reasons) and any("oldest" in r for r in reasons)
    assert bots.sticker.usage_here() == []


def test_a_work_source_is_use(bots):
    bots.convert.add_work_source("conversion(s)", lambda: 2)
    assert bots.convert.usage_here() == ["2 conversion(s) in progress"]


def test_updates_waiting_are_use(bots):
    bots.sticker._app.update_queue.put_nowait(object())
    assert any("waiting" in r for r in bots.sticker.usage_here())


def test_a_conversation_part_way_is_use_for_a_while(bots):
    from telegram.ext import CommandHandler, ConversationHandler

    async def noop(update, context):
        return None
    handler = ConversationHandler(entry_points=[CommandHandler("x", noop)], states={}, fallbacks=[])
    handler._conversations[(SOMEONE, SOMEONE)] = 1
    bots.sticker._app.handlers = {0: [handler]}
    bots.sticker._app.user_data[SOMEONE] = {"_last_seen": time.time() - 12 * 60}
    assert any("conversation" in r for r in bots.sticker.usage_here())
    bots.sticker._app.user_data[SOMEONE] = {"_last_seen": time.time() - 40 * 60}
    assert bots.sticker.usage_here() == []


def test_closing_declines_new_work(bots):
    assert not bots.sticker.is_paused()
    bots.sticker._closing = True
    assert bots.sticker.is_paused()


def test_every_bot_of_the_process_is_a_peer(bots):
    peers = bots.sticker._peers()
    assert bots.sticker in peers and bots.convert in peers
    assert len(peers) == len({id(p) for p in peers})


def test_refused_while_another_bot_of_the_process_is_in_use(bots):
    bots.convert.add_work_source("conversion(s)", lambda: 1)
    answer = asyncio.run(stop(bots.sticker))
    assert answer.startswith("Not stopping") and "convertbot: 1 conversion(s)" in answer
    assert not bots.sticker._closing and not bots.convert._closing
    assert bots.killed == [] and bots.process.exit_code == 0


def test_refused_while_a_bus_command_runs(bots):
    sql("INSERT INTO family.commands (target_bot, command, args, status, claimed_at) "
        "VALUES ('convertbot', 'broadcast', '', 'running', now() - interval '20 seconds')")
    answer = asyncio.run(stop(bots.sticker))
    assert answer.startswith("Not stopping") and "broadcast" in answer and bots.killed == []


def test_a_command_running_in_this_process_is_use(bots):
    link = load("convert", "family_link")
    link._running_here[999] = "broadcast"
    try:
        bots.convert.add_work_source("family command(s)", link.running_here)
        assert any("family command" in r for r in bots.convert.usage_here())
        link._running_here[999] = "softstop"
        assert bots.convert.usage_here() == []
    finally:
        link._running_here.pop(999, None)


def test_a_stale_request_is_refused(bots):
    answer = asyncio.run(stop(bots.sticker, issued=str(time.time() - 3600)))
    assert "old" in answer and bots.killed == [] and not bots.sticker._closing


def test_idle_stop_stays_down(bots):
    answer = asyncio.run(stop(bots.sticker, 0, str(time.time())))
    assert "Stopping" in answer
    assert bots.killed == [signal.SIGTERM] and bots.process.exit_code == 0
    notes = dict(sql("SELECT key, value FROM family.settings WHERE key LIKE 'stopped:%%'"))
    assert set(notes) == {"stopped:stickerbot", "stopped:convertbot"}
    assert bots.sticker.is_paused() and bots.convert.is_paused()
    assert asyncio.run(bots.sticker.soft_stop(0, None)) == "Already stopping."


def test_idle_restart_asks_to_be_started_again(bots):
    answer = asyncio.run(stop(bots.sticker, 1))
    assert "Restarting" in answer and bots.process.exit_code == 1
    assert sql("SELECT count(*) FROM family.settings WHERE key LIKE 'stopped:%%'")[0][0] == 0


def test_never_with_managerbot_in_the_process(bots, monkeypatch):
    monkeypatch.setattr(bots.convert, "_bot_id", "managerbot")
    answer = asyncio.run(stop(bots.sticker))
    assert "ManagerBot" in answer and bots.killed == []


def test_a_stop_signal_waits_for_work_then_goes(bots):
    count = {"n": 1}
    bots.convert.add_work_source("conversion(s)", lambda: count["n"])

    async def run():
        asyncio.get_running_loop().call_later(0.3, count.update, {"n": 0})
        started = time.monotonic()
        await bots.convert._wait_for_work(5)
        return time.monotonic() - started
    waited = asyncio.run(run())
    assert 0.25 < waited < 2.5
    count["n"] = 1
    started = time.monotonic()
    asyncio.run(bots.convert._wait_for_work(0.2))
    assert time.monotonic() - started < 1.5


def test_restart_goes_through_the_soft_stop_unless_forced(bots, monkeypatch):
    link = load("sticker", "family_link")
    asked = []

    async def fake_soft_stop(code, issued=None):
        asked.append((code, issued))
        return "checked"
    monkeypatch.setattr(link.lifecycle, "soft_stop", fake_soft_stop)
    out = asyncio.run(link._cmd_restart(None, ["1700000000"]))
    assert out[0] == "checked" and asked == [(1, "1700000000")]
    out = asyncio.run(link._cmd_softstop(None, ["1700000001"]))
    assert asked[-1] == (0, "1700000001")
    assert "softstop" in link.COMMANDS and "softstop" in link.COMMAND_HELP
    assert "softstopbot" in link.COMMANDS and "softstopbot" in link.COMMAND_HELP


def test_one_bot_alone_stops_when_it_is_idle_even_if_another_is_busy(bots, monkeypatch):
    bots.sticker.add_work_source("sticker run(s)", lambda: 1)
    stopped = []
    bots.convert._app.stop_running = lambda: stopped.append("convert")
    answer = asyncio.run(stop_one(bots.convert))
    assert "Stopping it alone" in answer and "stickerbot carry on" in answer
    assert stopped == ["convert"] and bots.process.exit_code == 0
    assert [k for k, in sql("SELECT key FROM family.settings WHERE key LIKE 'stopped:%%'")] == ["stopped:convertbot"]
    assert not bots.sticker._closing


def test_one_bot_alone_is_refused_while_it_is_in_use(bots):
    bots.convert._app.user_data[SOMEONE] = {"_last_seen": time.time() - 30}
    stopped = []
    bots.convert._app.stop_running = lambda: stopped.append("convert")
    answer = asyncio.run(stop_one(bots.convert))
    assert answer.startswith("Not stopping convertbot") and stopped == [] and not bots.convert._closing


def test_the_stop_requests_themselves_do_not_count_as_use(bots):
    for command in ("softstop", "softstopbot", "restart"):
        sql("INSERT INTO family.commands (target_bot, command, args, status, claimed_at) "
            "VALUES ('convertbot', %s, '', 'running', now())", command)
    stopped = []
    bots.convert._app.stop_running = lambda: stopped.append("convert")
    assert "Stopping it alone" in asyncio.run(stop_one(bots.convert))
    bots.convert._app.running = False
    answer = asyncio.run(stop(bots.sticker))
    assert "Stopping" in answer and "convertbot" not in answer


def test_a_stop_signal_stops_polling_before_it_waits_for_work(bots, monkeypatch):
    """With no poll lease, the old copy must let go of the token at once: a new one may be polling."""
    order = []

    class Updater:
        running = True

        async def stop(self):
            order.append("polling stopped")
            self.running = False

    async def wait_for_work(limit):
        order.append("waited for work")

    app = bots.convert._app
    app.updater = Updater()
    app.bot = types.SimpleNamespace()
    app.stop_running = lambda: order.append("stopped")
    monkeypatch.setattr(bots.convert, "_wait_for_work", wait_for_work)
    monkeypatch.setattr(bots.convert, "mark_expected_restart", lambda bot_id: None)
    asyncio.run(bots.convert._drain_and_stop(app))
    assert order == ["polling stopped", "waited for work", "stopped"]


def _fake_bot(name):
    bot = types.SimpleNamespace(name=name, folder=f"{name}_bot", state="running", retry=None, failures=0,
                                restarting=False, task=None, context=contextvars.copy_context())
    bot.app = types.SimpleNamespace(name=name)
    return bot


def test_a_bot_stopped_alone_stays_stopped_and_the_others_carry_on(monkeypatch):
    first, second = _fake_bot("first"), _fake_bot("second")
    family = main.Family([first, second])
    torn_down = []

    async def teardown(bot):
        torn_down.append(bot.name)
    monkeypatch.setattr(family, "teardown", teardown)
    monkeypatch.setattr(family, "hand_over_memory_reports", lambda: None)

    async def go():
        family.loop = asyncio.get_running_loop()
        family.stop_event = asyncio.Event()
        family.on_stop_running(first.app)
        await asyncio.sleep(0.05)
        alone = family.stop_event.is_set()
        family.on_stop_running(second.app)
        await asyncio.sleep(0.05)
        return alone, family.stop_event.is_set()
    alone, all_stopped = asyncio.run(go())
    assert torn_down == ["first", "second"]
    assert not alone and all_stopped
    assert first.state == "stopped" and first.retry is None and family.exit_code == 0


@pytest.mark.parametrize("asked", [0, 1])
def test_the_process_ends_with_the_code_the_soft_stop_asked_for(monkeypatch, asked):
    monkeypatch.setattr(main.FAMILY_PROCESS, "exit_code", asked)
    monkeypatch.setattr(main, "STATUS_MINUTES", 0)
    monkeypatch.setattr(main.gc, "freeze", lambda: None)
    family = main.Family([])
    # Not the process's real signal handlers: the stop arrives as the call SIGTERM would make.
    monkeypatch.setattr(family, "take_signals", lambda: None)

    async def go():
        asyncio.get_running_loop().call_later(0.2, family.on_signal, signal.SIGTERM)
        return await family.run()
    assert asyncio.run(go()) == asked


# ── /userview ──

ADMIN, OTHER_ADMIN, SOMEONE_view = 111, 112, 222


@pytest.fixture()
def view(monkeypatch):
    sf = load("sticker", "shared_features")
    link = load("sticker", "family_link")
    link.init_family_schema()
    monkeypatch.setattr(link, "_enabled", True)   # as when the bot runs: the settings are in the database
    for user_id in (ADMIN, OTHER_ADMIN):
        link.set_setting(sf.USER_VIEW_PREFIX + str(user_id), "")
    monkeypatch.setattr(sf, "_USER_VIEW", set())
    monkeypatch.setitem(sf._MENU, "public", [BotCommand("start", "Start")])
    monkeypatch.setitem(sf._MENU, "admin_only", [BotCommand("stats", "Numbers")])
    monkeypatch.setitem(sf._MENU, "admin_ids", {ADMIN, OTHER_ADMIN})
    yield SimpleNamespace(sf=sf, link=link)
    for user_id in (ADMIN, OTHER_ADMIN):
        link.set_setting(sf.USER_VIEW_PREFIX + str(user_id), "")


class Bot:
    def __init__(self):
        self.menus = {}

    async def set_my_commands(self, commands, scope=None, **_):
        self.menus[scope.chat_id] = [c.command for c in commands]


def test_the_switch_is_read_from_the_family_settings_and_changes_the_menu_at_once(view):
    sf, link = view.sf, view.link
    assert sf._menu_for(ADMIN, "en")[-1].command == "stats"
    manager = load("manager", "db")
    manager.set_setting("user_view:" + str(ADMIN), "on")   # what /userview on writes
    bot = Bot()
    app = SimpleNamespace(bot=bot, user_data={ADMIN: {}})
    asyncio.run(sf._apply_user_view(app))
    assert sf.in_user_view(ADMIN) and not sf.in_user_view(OTHER_ADMIN)
    assert bot.menus == {ADMIN: ["start"]}, "only the account that changed gets a new menu"
    assert [c.command for c in sf._menu_for(ADMIN, "en")] == ["start"]
    assert sf._menu_for(OTHER_ADMIN, "en")[-1].command == "stats"
    assert app.user_data[ADMIN][sf.MENU_SIGNATURE_KEY] == sf._menu_signature(sf._menu_for(ADMIN, "en"))
    link.set_setting(sf.USER_VIEW_PREFIX + str(ADMIN), "")
    asyncio.run(sf._apply_user_view(app))
    assert not sf.in_user_view(ADMIN) and bot.menus[ADMIN] == ["start", "stats"]


def test_an_admin_in_user_view_is_not_an_admin_to_the_public_bots(view, monkeypatch):
    monkeypatch.setattr(view.sf, "_USER_VIEW", {ADMIN})
    for folder in ("sticker", "convert", "download", "anon"):
        bot = load(folder, "bot")
        shared = load(folder, "shared_features")
        monkeypatch.setattr(bot, "ADMIN_IDS", {ADMIN, OTHER_ADMIN})
        monkeypatch.setattr(shared, "_USER_VIEW", {ADMIN})
        assert not bot._is_admin(ADMIN) and bot._is_admin(OTHER_ADMIN) and not bot._is_admin(SOMEONE_view), folder


def test_the_flood_gate_counts_an_admin_in_user_view(view, monkeypatch):
    sf = view.sf
    gates = []
    app = SimpleNamespace(add_handler=lambda handler, group=0: gates.append(handler.callback))
    sf.attach_flood_gate(app, {ADMIN})
    counted = []
    monkeypatch.setattr(sf, "in_group_chat", lambda update: counted.append(update.effective_user.id) or True)
    update = SimpleNamespace(effective_user=SimpleNamespace(id=ADMIN))
    asyncio.run(gates[0](update, None))
    assert counted == [], "an admin passes the gate uncounted"
    monkeypatch.setattr(sf, "_USER_VIEW", {ADMIN})
    asyncio.run(gates[0](update, None))
    assert counted == [ADMIN], "in user view the gate looks at the admin like anybody else"


# ── profile texts within Telegram's limits ──

LIMITS = {"bot_description": 512, "bot_short_description": 120}
BOTS_texts = Path(__file__).resolve().parents[1] / "bots"


def _texts():
    for path in sorted(BOTS_texts.glob("*/i18n.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Dict):
                continue
            for key, value in zip(node.keys, node.values):
                if isinstance(key, ast.Constant) and key.value in LIMITS:
                    try:
                        yield path.parent.name, key.value, ast.literal_eval(value)
                    except ValueError:
                        continue


TEXTS = list(_texts())


def test_every_public_bot_has_its_profile_texts():
    assert len({bot for bot, _, _ in TEXTS}) == 4
    assert len(TEXTS) >= 4 * 2 * 3


@pytest.mark.parametrize("bot,key,text", TEXTS, ids=[f"{b}:{k}:{t[:12]}" for b, k, t in TEXTS])
def test_fits_telegrams_limit(bot, key, text):
    assert len(text) <= LIMITS[key], f"{bot} {key} is {len(text)} characters: {text!r}"
