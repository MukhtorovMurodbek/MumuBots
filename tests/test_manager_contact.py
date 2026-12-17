"""ManagerBot as the contact bot (3.0.0): a stranger's message reaches the operator with a 👤 button,
a reply to that copy goes back to the stranger, and nothing about either is stored."""
import asyncio
from types import SimpleNamespace

import pytest
from telegram import InlineKeyboardMarkup
from telegram.ext import ApplicationHandlerStop

from conftest import load

contact = load("manager_bot", "contact")
i18n = load("manager_bot", "i18n")


class Bot:
    def __init__(self, fail_for=()):
        self.copies = []
        self.fail_for = set(fail_for)

    async def copy_message(self, chat_id, from_chat_id, message_id, reply_markup=None):
        if chat_id in self.fail_for:
            raise RuntimeError("chat not found")
        self.copies.append((chat_id, from_chat_id, message_id, reply_markup))


class Message:
    def __init__(self, text="hello", message_id=5, chat_id=7, reply_to=None, reaction_ok=True):
        self.text = text
        self.message_id = message_id
        self.chat_id = chat_id
        self.reply_to_message = reply_to
        self.replies = []
        self.reactions = []
        self.reaction_ok = reaction_ok

    async def reply_text(self, text, **kwargs):
        self.replies.append(text)

    async def set_reaction(self, reaction):
        if not self.reaction_ok:
            raise RuntimeError("reactions are off here")
        self.reactions.append(reaction)


def stranger(language="en", **kwargs):
    return SimpleNamespace(id=7, first_name="Ali", last_name=None, username="ali", language_code=language, **kwargs)


def update_for(message, user=None, chat_type="private"):
    return SimpleNamespace(callback_query=None, message=message, effective_user=user or stranger(),
                           effective_chat=SimpleNamespace(id=7, type=chat_type))


@pytest.fixture(autouse=True)
def fresh_limits():
    contact._recent.clear()
    contact._told_too_fast.clear()


def test_a_message_reaches_every_operator_with_its_sender_button():
    bot, message = Bot(), Message()
    asyncio.run(contact.from_stranger(update_for(message), SimpleNamespace(bot=bot), {1, 2}, "@a"))
    assert [copy[0] for copy in bot.copies] == [1, 2]
    button = bot.copies[0][3].inline_keyboard[0][0]
    assert button.callback_data == "ct:7" and "Ali" in button.text and "@ali" in button.text
    assert message.reactions and not message.replies


def test_a_reaction_that_cannot_be_set_becomes_a_short_text():
    bot, message = Bot(), Message(reaction_ok=False)
    asyncio.run(contact.from_stranger(update_for(message), SimpleNamespace(bot=bot), {1}, "@a"))
    assert message.replies == [i18n.t("en", "contact_delivered")]


def test_nothing_delivered_is_said():
    bot, message = Bot(fail_for={1}), Message()
    asyncio.run(contact.from_stranger(update_for(message, stranger("ru")), SimpleNamespace(bot=bot), {1}, "@a"))
    assert message.replies == [i18n.t("ru", "contact_not_delivered")]


def test_a_pin_by_the_bot_itself_is_not_passed_on():
    """2026-12-17 22:00: the nightly copy's pin came back as a service message from the bot, and the
    operator got "Not delivered" for it."""
    bot, message = Bot(fail_for={1}), Message(text=None)
    message.pinned_message = Message()
    me = SimpleNamespace(id=99, first_name="Manager", last_name=None, username="mumu_manager_bot",
                         language_code=None, is_bot=True)
    asyncio.run(contact.from_stranger(update_for(message, me), SimpleNamespace(bot=bot), {1}, "@a"))
    asyncio.run(contact.from_stranger(update_for(message), SimpleNamespace(bot=bot), {1}, "@a"))
    assert not bot.copies and not message.replies


@pytest.mark.parametrize("text, key", [("/start", "contact_welcome"), ("/help", "contact_welcome"),
                                       ("/sql select 1", "contact_welcome"), ("/privacy", "contact_privacy")])
def test_commands_are_answered_and_never_passed_on(text, key):
    bot, message = Bot(), Message(text=text)
    asyncio.run(contact.from_stranger(update_for(message, stranger("uz")), SimpleNamespace(bot=bot), {1}, "@a"))
    assert not bot.copies
    assert message.replies[0].startswith(i18n.t("uz", key, bots="@a")[:20])


def test_groups_and_edits_are_ignored():
    bot = Bot()
    message = Message()
    asyncio.run(contact.from_stranger(update_for(message, chat_type="group"), SimpleNamespace(bot=bot), {1}, "@a"))
    asyncio.run(contact.from_stranger(update_for(None), SimpleNamespace(bot=bot), {1}, "@a"))
    assert not bot.copies and not message.replies


def test_a_flood_is_cut_and_said_once():
    bot = Bot()
    messages = [Message(message_id=n) for n in range(contact.PER_MINUTE + 3)]
    for message in messages:
        asyncio.run(contact.from_stranger(update_for(message), SimpleNamespace(bot=bot), {1}, "@a"))
    assert len(bot.copies) == contact.PER_MINUTE
    told = [m for m in messages if m.replies]
    assert len(told) == 1 and told[0].replies == [i18n.t("en", "contact_too_fast")]


def test_the_limit_lets_go_after_a_minute_and_an_hour():
    for n in range(contact.PER_MINUTE):
        assert contact.allowed(9, now=1000.0 + n)
    assert not contact.allowed(9, now=1010.0)
    assert contact.allowed(9, now=1070.0)
    for n in range(contact.PER_HOUR):
        contact.allowed(10, now=2000.0 + n * 61)
    assert not contact.allowed(10, now=2000.0 + contact.PER_HOUR * 61)
    assert contact.allowed(10, now=2000.0 + 3600 + 61 * 2)


def copied(user_id=7):
    return SimpleNamespace(reply_markup=contact.sender_keyboard(stranger()) if user_id == 7 else
                           InlineKeyboardMarkup([]))


def test_an_operator_reply_goes_back_to_the_sender_and_stops():
    bot = Bot()
    reply = Message(text="thanks", message_id=50, chat_id=1, reply_to=copied())
    update = SimpleNamespace(message=reply)
    with pytest.raises(ApplicationHandlerStop):
        asyncio.run(contact.operator_reply(update, SimpleNamespace(bot=bot)))
    assert bot.copies == [(7, 1, 50, None)]


def test_replies_to_anything_else_and_commands_go_on():
    bot = Bot()
    for message in (Message(text="hm", chat_id=1, reply_to=copied(0)),
                    Message(text="/status", chat_id=1, reply_to=copied())):
        assert asyncio.run(contact.operator_reply(SimpleNamespace(message=message), SimpleNamespace(bot=bot))) is None
    assert not bot.copies


def test_the_texts_exist_in_every_language_and_fit_telegram():
    for lang in i18n.SUPPORTED_LANGUAGES:
        assert set(i18n.STRINGS[lang]) == set(i18n.STRINGS["en"])
        assert len(i18n.t(lang, "short_description")) <= 120
        assert len(i18n.t(lang, "description", bots="@mumu_sticker_bot, @mumu_convert_bot, "
                                                     "@mumu_downloader_bot, @mumu_chat_bot")) <= 512
    assert i18n.language_of(SimpleNamespace(language_code="ru-RU")) == "ru"
    assert i18n.language_of(SimpleNamespace(language_code=None)) == "en"
