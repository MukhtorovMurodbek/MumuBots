"""3.0.0: saved cookies are handed to yt-dlp as a private copy per run. yt-dlp writes its cookie file back
when a run ends (YoutubeDL.close, a plain open(..., 'w')), so two downloads ending together could garble
the one file on the volume, and a crash mid-write would empty it. Each run now works on its own copy, and
a sound, changed copy replaces the saved file in one step. A refusal while cookies were in use tells the
operator, at most once in DBOT_COOKIE_ALERT_EVERY_S."""
import threading

from conftest import load, unadvertised

video = load("downloader_bot", "video")

HEADER = "# Netscape HTTP Cookie File\n"


def cookie_line(name, value):
    return f".example.com\tTRUE\t/\tTRUE\t2000000000\t{name}\t{value}\n"


class FakeYoutubeDL:
    seen = []
    writes = {}

    def __init__(self, opts):
        self.opts = opts
        FakeYoutubeDL.seen.append(opts.get("cookiefile"))

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        path = self.opts.get("cookiefile")
        if path:
            with open(path, "w") as out:
                out.write(FakeYoutubeDL.writes.get(threading.current_thread().name, HEADER + cookie_line("SID", "new")))
        return False


class FakeModule:
    YoutubeDL = FakeYoutubeDL


def saved(tmp_path):
    path = tmp_path / "yt_cookies.txt"
    path.write_text(HEADER + cookie_line("SID", "old"))
    path.chmod(0o600)
    return path


def test_each_run_gets_its_own_copy_and_a_refreshed_one_is_saved_back(tmp_path):
    path = saved(tmp_path)
    FakeYoutubeDL.seen.clear()
    with video._ydl(FakeModule, {"cookiefile": str(path)}):
        pass
    assert FakeYoutubeDL.seen[0] != str(path)
    assert "new" in path.read_text() and (path.stat().st_mode & 0o777) == 0o600
    assert not [p for p in tmp_path.iterdir() if p.name != "yt_cookies.txt"]  # nothing staged left behind


def test_a_garbled_write_back_never_replaces_the_saved_cookies(tmp_path):
    path = saved(tmp_path)
    FakeYoutubeDL.writes = {threading.current_thread().name: ""}
    try:
        with video._ydl(FakeModule, {"cookiefile": str(path)}):
            pass
    finally:
        FakeYoutubeDL.writes = {}
    assert "old" in path.read_text()


def test_runs_ending_together_leave_one_whole_file(tmp_path):
    path = saved(tmp_path)
    FakeYoutubeDL.writes = {f"run{i}": HEADER + cookie_line("SID", f"v{i}") * 200 for i in range(8)}
    barrier = threading.Barrier(8)

    def one():
        with video._ydl(FakeModule, {"cookiefile": str(path)}):
            barrier.wait()

    threads = [threading.Thread(target=one, name=f"run{i}") for i in range(8)]
    try:
        for t in threads:
            t.start()
        for t in threads:
            t.join()
    finally:
        FakeYoutubeDL.writes = {}
    text = path.read_text()
    assert text in {HEADER + cookie_line("SID", f"v{i}") * 200 for i in range(8)}


def test_without_cookies_yt_dlp_is_given_none(tmp_path):
    FakeYoutubeDL.seen.clear()
    with video._ydl(FakeModule, {}):
        pass
    assert FakeYoutubeDL.seen == [None]


def test_a_refusal_with_cookies_in_use_tells_the_operator_once(tmp_path, monkeypatch):
    site = unadvertised()[0]
    sf = load("downloader_bot", "shared_features")
    events = []
    sf.set_event_hook(lambda level, kind, msg, details=None, keep=False: events.append((level, kind, msg)))
    monkeypatch.setitem(video.SITE_COOKIEFILES, site, str(saved(tmp_path)))
    monkeypatch.setattr(video, "_cookie_alerted_at", {})
    try:
        for _ in range(3):
            assert isinstance(video._blocked(Exception("Sign in to confirm you're not a bot"), site),
                              video.BlockedBySource)
    finally:
        sf.set_event_hook(None)
    assert [(level, kind) for level, kind, _ in events] == [("warning", "cookies")]
    assert site not in events[0][2]  # the site is not named, even to the operator


def test_a_refusal_without_cookies_is_not_about_cookies(monkeypatch):
    site = unadvertised()[0]
    sf = load("downloader_bot", "shared_features")
    events = []
    sf.set_event_hook(lambda *args, **kwargs: events.append(args))
    monkeypatch.setitem(video.SITE_COOKIEFILES, site, None)
    monkeypatch.setattr(video, "_cookie_alerted_at", {})
    monkeypatch.delenv("DBOT_YT_COOKIES", raising=False)
    monkeypatch.delenv("DBOT_COOKIES", raising=False)
    monkeypatch.setattr(video, "COOKIEFILE", None)
    try:
        video._blocked(Exception("Sign in to confirm you're not a bot"), site)
    finally:
        sf.set_event_hook(None)
    assert events == []
