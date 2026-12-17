# The texts the people writing to the contact bot read (contact.py), and ManagerBot's public profile
# and menu, in en, uz and ru. The operator's own texts stay in English in bot.py: they have one reader.
#
# ---- `language_of()` ----
# Telegram's language_code, cut to two letters; anything but uz or ru is en. The language is not
# stored: nothing about a sender is.
#
# ---- `t()` ----
# A missing key in uz or ru falls back to en. No problem code is added, unlike the public bots'
# `t()`: these texts are not error messages.
SUPPORTED_LANGUAGES = ("en", "uz", "ru")

STRINGS = {
    "en": {
        "contact_welcome": (
            "✉️ This is the contact bot of MumuBots: {bots}.\n\n"
            "A message sent here (text, a photo, a file or a voice message) is passed on to the "
            "operator of these bots, and the reply arrives in this chat.\n\n"
            "The name, @username and Telegram ID are shown with each message, so that the reply "
            "can find its way back. Nothing is stored by this bot: /privacy"
        ),
        "contact_delivered": "✅ Delivered. The reply arrives in this chat.",
        "contact_not_delivered": "⚠️ Not delivered just now. Please try again later.",
        "contact_too_fast": "⏳ Too many messages at once. Wait a few minutes, then write again.",
        "contact_privacy": (
            "🔒 Privacy\n\n"
            "A message sent here is copied straight into the operator's Telegram chat, together "
            "with the sender's name, @username and Telegram ID, so that a reply can be sent back.\n\n"
            "This bot keeps no copy, no list of senders and no record of the conversation. The "
            "conversation exists only in the two Telegram chats, where each side can delete its "
            "own copy."
        ),
        "contact_privacy_link": "Full text: {url}",
        "contact_privacy_contact": "Contact: {contact}",
        "short_description": "The contact bot of MumuBots: a message sent here reaches the operator.",
        "description": (
            "Write here to reach the operator of MumuBots ({bots}): questions, ideas, problems. "
            "A message is passed on as it is, and the reply arrives in this chat. Nothing is "
            "stored by this bot."
        ),
        "menu_start": "What this bot is",
        "menu_privacy": "What happens to messages sent here",
    },
    "uz": {
        "contact_welcome": (
            "✉️ Bu MumuBots bilan bog'lanish boti: {bots}.\n\n"
            "Bu yerga yuborilgan xabar (matn, rasm, fayl yoki ovozli xabar) shu botlar "
            "operatoriga yetkaziladi, javob esa shu chatga keladi.\n\n"
            "Javob to'g'ri manzilga yetib kelishi uchun har bir xabar bilan ism, @username va "
            "Telegram ID ko'rsatiladi. Bu bot hech narsani saqlamaydi: /privacy"
        ),
        "contact_delivered": "✅ Yetkazildi. Javob shu chatga keladi.",
        "contact_not_delivered": "⚠️ Hozir yetkazib bo'lmadi. Keyinroq qayta urinib ko'ring.",
        "contact_too_fast": "⏳ Bir vaqtda juda ko'p xabar. Bir necha daqiqa kutib, qayta yozing.",
        "contact_privacy": (
            "🔒 Maxfiylik\n\n"
            "Bu yerga yuborilgan xabar javob qaytarish mumkin bo'lishi uchun yuboruvchining "
            "ismi, @username va Telegram ID bilan birga to'g'ridan-to'g'ri operatorning Telegram "
            "chatiga nusxalanadi.\n\n"
            "Bu bot na nusxa, na yuboruvchilar ro'yxati, na suhbat yozuvini saqlaydi. Suhbat "
            "faqat ikki Telegram chatida bo'ladi va har bir tomon o'z nusxasini o'chira oladi."
        ),
        "contact_privacy_link": "To'liq matn: {url}",
        "contact_privacy_contact": "Aloqa: {contact}",
        "short_description": "MumuBots bilan bog'lanish boti: bu yerdagi xabar operatorga yetadi.",
        "description": (
            "MumuBots ({bots}) operatoriga yozish uchun: savollar, g'oyalar, muammolar. Xabar "
            "o'zgarishsiz yetkaziladi, javob shu chatga keladi. Bu bot hech narsani saqlamaydi."
        ),
        "menu_start": "Bu bot nima",
        "menu_privacy": "Bu yerga yuborilgan xabarlar bilan nima bo'ladi",
    },
    "ru": {
        "contact_welcome": (
            "✉️ Это бот для связи с MumuBots: {bots}.\n\n"
            "Сообщение, отправленное сюда (текст, фото, файл или голосовое), передаётся "
            "оператору этих ботов, а ответ приходит в этот чат.\n\n"
            "С каждым сообщением показываются имя, @username и Telegram ID, чтобы ответ нашёл "
            "дорогу обратно. Этот бот ничего не хранит: /privacy"
        ),
        "contact_delivered": "✅ Доставлено. Ответ придёт в этот чат.",
        "contact_not_delivered": "⚠️ Сейчас не доставлено. Попробуйте позже.",
        "contact_too_fast": "⏳ Слишком много сообщений сразу. Подождите несколько минут и напишите снова.",
        "contact_privacy": (
            "🔒 Конфиденциальность\n\n"
            "Сообщение, отправленное сюда, сразу копируется в Telegram-чат оператора вместе с "
            "именем, @username и Telegram ID отправителя, чтобы на него можно было ответить.\n\n"
            "Этот бот не хранит ни копий, ни списка отправителей, ни записей переписки. Переписка "
            "есть только в двух чатах Telegram, где каждая сторона может удалить свою копию."
        ),
        "contact_privacy_link": "Полный текст: {url}",
        "contact_privacy_contact": "Контакт: {contact}",
        "short_description": "Бот для связи с MumuBots: сообщение отсюда доходит до оператора.",
        "description": (
            "Здесь можно написать оператору MumuBots ({bots}): вопросы, идеи, проблемы. "
            "Сообщение передаётся как есть, ответ приходит в этот чат. Этот бот ничего не хранит."
        ),
        "menu_start": "Что это за бот",
        "menu_privacy": "Что происходит с сообщениями здесь",
    },
}


def language_of(user) -> str:
    code = str(getattr(user, "language_code", None) or "").lower()[:2]
    return code if code in SUPPORTED_LANGUAGES else "en"


def t(lang: "str | None", key: str, **kwargs) -> str:
    table = STRINGS.get(lang) or STRINGS["en"]
    template = table.get(key) or STRINGS["en"][key]
    return template.format(**kwargs) if kwargs else template
