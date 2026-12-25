"""3.1.0 (2026-12-25): in a group, whoever added DownloaderBot may change its settings, and an admin may
change any of them; what an admin has set, only an admin changes."""
import asyncio
from types import SimpleNamespace

import pytest

from conftest import load

DOWNLOADER = "downloader_bot"
CHAT, ADDER, ADMIN, MEMBER = -100777, 501, 502, 503


@pytest.fixture()
def groups():
    return load(DOWNLOADER, "groups")


def test_who_may_change_what(groups):
    fresh = groups.normalize({"added_by": ADDER})
    assert groups.refusal(fresh, "q", "480", groups.ADDER) is None
    assert groups.refusal(fresh, "q", "480", groups.MEMBER) == "adder"
    assert groups.refusal(fresh, "admins", "", groups.ADDER) == "admins"
    by_admin = groups.apply(fresh, "q", "480", groups.ADMIN)
    assert by_admin["by_admin"] == ["q"] and by_admin["added_by"] == ADDER
    assert groups.refusal(by_admin, "q", "720", groups.ADDER) == "locked"
    assert groups.refusal(by_admin, "q", "720", groups.ADMIN) is None
    assert groups.refusal(by_admin, "as_file", "", groups.ADDER) is None, "only what the admin set is theirs"
    one_site = groups.apply(fresh, "p", "tiktok", groups.ADMIN)
    assert groups.refusal(one_site, "p", "tiktok", groups.ADDER) == "locked"
    assert groups.refusal(one_site, "p", "reddit", groups.ADDER) is None
    assert groups.apply(fresh, "q", "480", groups.ADDER)["by_admin"] == []


def test_the_switch_for_who_goes_round_and_an_old_row_reads(groups):
    who = groups.normalize(None)
    seen = []
    for _ in range(3):
        who = groups.apply(who, "admins", "", groups.ADMIN)
        seen.append(who["who"])
    assert seen == ["anyone", "admins", "adder"] and who["by_admin"] == []
    assert groups.refusal(dict(who, who="anyone"), "on", "", groups.MEMBER) is None
    assert groups.refusal(dict(who, who="admins"), "on", "", groups.ADDER) == "admins"
    assert groups.normalize({"admins_only": True})["who"] == "admins"
    assert groups.normalize({"admins_only": False})["who"] == "adder"
    assert groups.normalize({"added_by": "x", "by_admin": "q", "who": 3}) == groups.normalize(None)


class Bot:
    can_read_all_group_messages = True
    id = 1

    def __init__(self):
        self.said = []

    async def get_chat_member(self, chat_id, user_id):
        return SimpleNamespace(status="administrator" if user_id == ADMIN else "member")

    async def send_message(self, chat_id, text, **kwargs):
        self.said.append(text)


@pytest.fixture()
def group(monkeypatch):
    bot, db = load(DOWNLOADER, "bot"), load(DOWNLOADER, "db")
    db.init_db()
    db.forget_group(CHAT)

    async def english(*_a, **_k):
        return "en"

    monkeypatch.setattr(bot.i18n, "get_lang", english)
    monkeypatch.setattr(bot, "note_active", lambda *a, **k: None)
    telegram = Bot()

    def user(who):
        return SimpleNamespace(id=who, is_bot=False)

    def add(who):
        change = SimpleNamespace(chat=SimpleNamespace(id=CHAT, type="supergroup"), from_user=user(who),
                                 old_chat_member=SimpleNamespace(status="left"),
                                 new_chat_member=SimpleNamespace(status="member"))
        asyncio.run(bot.bot_membership_changed(
            SimpleNamespace(my_chat_member=change, effective_user=user(who), effective_chat=change.chat),
            SimpleNamespace(bot=telegram)))

    def tap(who, data):
        answers = []

        async def answer(text=None, show_alert=False):
            answers.append((text, show_alert))

        async def edit(text, reply_markup=None):
            pass

        asyncio.run(bot.group_settings_callback(
            SimpleNamespace(callback_query=SimpleNamespace(data=data, answer=answer, edit_message_text=edit),
                            effective_chat=SimpleNamespace(id=CHAT, type="supergroup"), effective_user=user(who)),
            SimpleNamespace(bot=telegram)))
        return answers[-1]

    yield SimpleNamespace(bot=bot, db=db, add=add, tap=tap,
                          settings=lambda: bot.groups.normalize(db.get_group_settings(CHAT)))
    db.forget_group(CHAT)


def test_the_adder_an_admin_and_a_member_in_a_real_group(group):
    group.add(ADDER)
    assert group.settings()["added_by"] == ADDER
    assert group.tap(ADDER, "gs:q:480") == ("Saved ✅", False) and group.settings()["quality"] == 480
    assert group.tap(MEMBER, "gs:q:360")[1] is True and group.settings()["quality"] == 480
    assert group.tap(ADMIN, "gs:q:720") == ("Saved ✅", False) and group.settings()["quality"] == 720
    text, alert = group.tap(ADDER, "gs:q:480")
    assert alert and "An admin of this group has set that" in text and group.settings()["quality"] == 720


def test_erasing_the_adder_forgets_who_it_was_and_keeps_the_settings(group):
    group.add(ADDER)
    group.tap(ADDER, "gs:q:480")
    group.db.erase_user(ADDER)
    assert group.settings()["added_by"] is None and group.settings()["quality"] == 480
    assert group.tap(ADDER, "gs:q:360")[1] is True


def test_the_screen_says_who_may_change_it(group):
    for lang in ("en", "uz", "ru"):
        for who in group.bot.groups.WHO:
            text, markup = group.bot._group_settings_view(lang, dict(group.settings(), who=who))
            assert "720p" in text and "{" not in text
            assert markup.inline_keyboard[-1][0].callback_data == "gs:admins"
        for key in ("group_adder_alert", "group_locked_alert", "group_who_adder"):
            assert group.bot.i18n.t(lang, key) != key
