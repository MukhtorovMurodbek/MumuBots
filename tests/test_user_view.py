"""3.1.0: user view. An admin account switched with ManagerBot's /userview is answered by the four public
bots as anybody else's (menu, admin commands, flood gate), and ManagerBot still answers it as the operator."""
import asyncio
from types import SimpleNamespace

import pytest
from telegram import BotCommand

from conftest import load

ADMIN, OTHER_ADMIN, SOMEONE = 111, 112, 222


@pytest.fixture()
def view(monkeypatch):
    sf = load("sticker_bot", "shared_features")
    link = load("sticker_bot", "family_link")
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
    manager = load("manager_bot", "db")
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
    for folder in ("sticker_bot", "convert_bot", "downloader_bot", "anon_bot"):
        bot = load(folder, "bot")
        shared = load(folder, "shared_features")
        monkeypatch.setattr(bot, "ADMIN_IDS", {ADMIN, OTHER_ADMIN})
        monkeypatch.setattr(shared, "_USER_VIEW", {ADMIN})
        assert not bot._is_admin(ADMIN) and bot._is_admin(OTHER_ADMIN) and not bot._is_admin(SOMEONE), folder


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
