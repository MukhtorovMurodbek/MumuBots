"""Since 2.2.0 (2026-11-18): the 220 ⚡ gift is claimed on purpose, with the offer's button or /gift,
within 3 days of its start, and every gift can be spent until 1 December 2026."""
import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from conftest import load

STARTED = datetime(2026, 11, 17, tzinfo=timezone.utc)
CLOSES = datetime(2026, 12, 1, tzinfo=timezone.utc)


class _DuringTheGift(datetime):
    # The offer compares the window with the clock; without this the test failed from 1 Dec 2026 on.
    @classmethod
    def now(cls, tz=None):
        return datetime(2026, 11, 25, 9, tzinfo=timezone.utc)


class _Bot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id, text, reply_markup=None, **_):
        self.sent.append((chat_id, text, reply_markup))


def _context():
    return SimpleNamespace(bot=_Bot(), user_data={})


@pytest.fixture
def gift(monkeypatch):
    sf = load("convert_bot", "shared_features")
    link = load("convert_bot", "family_link")
    given = set()
    monkeypatch.setattr(sf, "datetime", _DuringTheGift)
    monkeypatch.setattr(link, "promo_window", lambda fresh=False: (STARTED, CLOSES))
    monkeypatch.setattr(link, "promo_given_to", lambda uid: uid in given)
    monkeypatch.setattr(link, "_language_of", lambda uid: "en")

    def claim(uid):
        if uid in given:
            return link.PROMO_HAD, None
        given.add(uid)
        return link.PROMO_GIVEN, link.promo_expiry(datetime.now(timezone.utc))

    monkeypatch.setattr(link, "claim_promo_gift", claim)
    return sf, link, given


def test_claiming_and_every_gift_end_at_the_start_of_1_december():
    link = load("convert_bot", "family_link")
    start_of_december = datetime(2026, 12, 1, tzinfo=timezone.utc)
    assert link.PROMO_USERS == 220
    assert link.promo_closes_for(datetime(2026, 11, 25, 9, tzinfo=timezone.utc)) == start_of_december
    for claimed in (datetime(2026, 11, 25, tzinfo=timezone.utc), datetime(2026, 11, 30, 23, tzinfo=timezone.utc)):
        assert link.promo_expiry(claimed) == start_of_december
    assert link.promo_spend_by() == "30.11.2026"


def test_the_first_message_gets_an_offer_with_the_dates_and_a_button_not_the_credit(gift):
    sf, link, given = gift
    context = _context()
    asyncio.run(sf._offer_gift(context, 5, 5))
    (_, text, markup), = context.bot.sent
    assert "Claim it by 30.11.2026 (UTC)" in text and "spent until 30.11.2026" in text and "/gift" in text
    button = markup.inline_keyboard[0][0]
    assert button.text == "🎁 Claim 220 ⚡" and button.callback_data == sf.PROMO_CALLBACK and given == set()


def test_the_button_or_gift_claims_it_once(gift):
    sf, link, given = gift
    context = _context()
    asyncio.run(sf._claim_and_tell(context, 5, 5))
    asyncio.run(sf._claim_and_tell(context, 5, 5))
    first, second = (text for _, text, _ in context.bot.sent)
    assert "30.11.2026" in first and given == {5}
    assert second.startswith("🎁 This gift has already been claimed")


def test_nothing_is_offered_to_somebody_who_had_it_and_closed_says_so(gift, monkeypatch):
    sf, link, given = gift
    given.add(9)
    context = _context()
    asyncio.run(sf._offer_gift(context, 9, 9))
    assert context.bot.sent == []
    monkeypatch.setattr(link, "claim_promo_gift", lambda uid: (link.PROMO_CLOSED, None))
    asyncio.run(sf._claim_and_tell(context, 7, 7))
    assert context.bot.sent[0][1] == "🎁 No gift can be claimed right now."


@pytest.mark.parametrize("lang", ["en", "uz", "ru"])
def test_the_texts_name_both_dates_in_every_language(lang):
    for folder in ("convert_bot", "downloader_bot"):
        link = load(folder, "family_link")
        offer = link.promo_offer(lang, CLOSES)
        assert "30.11.2026" in offer and "01.12.2026" not in offer and "/gift" in offer and "{" not in offer
        for key in ("gift_claim_button", "gift_already_had", "gift_not_open"):
            assert link.phrase(key, lang, amount=220) != key
    ad = load("anon_bot", "family_link").promo_ad(lang, CLOSES)
    assert "/gift" in ad and "30.11.2026" in ad and "{" not in ad


def test_before_the_gift_anonbot_teases_it_once_from_11_kst(monkeypatch):
    bot = load("anon_bot", "bot")
    link = load("anon_bot", "family_link")
    seen = set()
    monkeypatch.setattr(link, "promo_window", lambda fresh=False: None)
    monkeypatch.setattr(bot, "claim_promo_seen", lambda uid, promo: not (seen.add((uid, promo)) if (uid, promo) not in seen else True))
    monkeypatch.setattr(bot, "get_user_language", lambda uid: "en")
    monkeypatch.setattr(bot, "_no_ad_after", lambda message: False)
    assert bot.PROMO_TEASER_FROM == datetime(2026, 11, 18, 2, tzinfo=timezone.utc)
    update = SimpleNamespace(message=SimpleNamespace(text="hi"), update_id=1,
                             effective_user=SimpleNamespace(id=31, is_bot=False),
                             effective_chat=SimpleNamespace(id=31, type="private"))
    context = _context()
    monkeypatch.setattr(bot, "PROMO_TEASER_FROM", datetime(2099, 1, 1, tzinfo=timezone.utc))
    asyncio.run(bot.promo_ad_note(update, context))
    assert context.bot.sent == []
    monkeypatch.setattr(bot, "PROMO_TEASER_FROM", datetime(2020, 1, 1, tzinfo=timezone.utc))
    asyncio.run(bot.promo_ad_note(update, context))
    asyncio.run(bot.promo_ad_note(update, _context()))
    (_, text, _), = context.bot.sent
    assert "Version 2.2.0 is live" in text and "https://t.me/MEaTiRT" in text
    for lang in ("uz", "ru"):
        assert "https://t.me/MEaTiRT" in load("anon_bot", "i18n").t(lang, "gift_teaser")
