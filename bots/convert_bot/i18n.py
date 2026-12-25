# Translation strings for ConvertBot's end-user-facing text (English,
# Uzbek, Russian). Deliberately duplicated per bot -- same "no shared files
# between bots" independence as shared_features.py -- but the STRINGS content
# here is specific to this bot's own commands and flows.
#
# Admin-only output (/stars, /dbdump, /status) is intentionally NOT
# translated -- only the operator reads it, same reasoning as
# downloader_bot's i18n.py.
#
# The keys below split into two groups:
#   - "Shared" keys (donate flow, sibling-bot blurb) exist under the exact
#     same names in every bot's i18n.py, since shared_features.py is
#     duplicated byte-identical across the family and calls t() with these
#     names regardless of which bot it's running in.
#   - Bot-specific keys, everything below the shared block, for this bot's
#     own bot.py/convert_utils.py strings only.
#
# ---- The slash menu, in the other two languages ----
# English lives in BOT_COMMANDS in bot.py, where the menu can be read by
# reading the file. These are the same commands for a client whose language is
# Uzbek or Russian; shared_features.publish_commands() sends one list per
# language and Telegram picks the matching one.
#
# Deliberately absent: /language, /en, /uz and /rus. Each of the three is
# written in the language it switches TO, and /language is written in all
# three at once, because they are the way back for somebody who chose the
# wrong one. Translating them would make the menu of a Russian client offer
# three lines of Russian, one of which is the only route out.
#
# A command missing from here keeps its English description rather than
# vanishing from that language's menu -- a half-translated menu is a menu
# with commands missing, and a missing command reads as a bot that cannot do
# the thing. Kept honest by tests/test_menu.py, which fails on a command that
# has no entry here and on an entry naming a command that no longer exists.
import asyncio

import db

SUPPORTED_LANGUAGES = ("en", "uz", "ru")
LANGUAGE_LABELS = {"en": "English 🇬🇧", "uz": "O'zbekcha 🇺🇿", "ru": "Русский 🇷🇺"}

# What every /start shows, whether or not the user already has a language.
# Deliberately not part of STRINGS: it is trilingual on purpose, so there
# is no single `lang` to look it up under.
LANGUAGE_PROMPT = (
    "👋 Welcome! / Xush kelibsiz! / Добро пожаловать!\n\n"
    "Please choose a language / Iltimos, tilni tanlang / "
    "Пожалуйста, выберите язык:"
)

STRINGS = {
    "en": {
        "animation_too_long_note": "🎞 {formats} aren't offered: the video is over {seconds} seconds. Trim it, or pick a video format.",
        "animation_too_long_alert": "This video is over {seconds} seconds — too long for an animation. Nothing was charged.",
        "animation_no_picture_note": "🎞 {formats} aren't offered: the file has sound only, no picture.",
        "animation_no_picture_alert": "This file has sound only, no picture — it can't become an animation. Nothing was charged.",
        "animation_length_unknown_note": "🎞 The length of this video can't be read, so {formats} cover at most its first {seconds} seconds.",
        "animation_too_many_frames": "That animation has {frames} frames; at most {max} can be converted. Nothing was charged. Try a shorter one.",
        "transfer_waiting": "⏳ Another big file is being moved. This one starts right after.",
        "flood_wait": "Too fast — wait about {seconds} s and carry on.",
        # ---- shared keys (same name in every bot's i18n.py) ----
        "sibling_blurb": "Also part of this bot family, see below \U0001f447",
        "donation_nudge": "⚡ Converting bigger files often? /recharge tops up MumuCredits ahead of time, and any amount unlocks higher resolutions in {download} permanently.",
        "donate_unknown_currency": 'Unknown currency "{currency}" — try xtr or usd.',
        "donate_currency_not_configured": "{currency} payments aren't set up on this bot yet — use Stars instead.",
        "donate_invalid_amount": "That's not a valid amount — try e.g. /recharge 500.",
        "donate_prompt": "Top up MumuCredits: pick an amount, or Custom for another one.\n\nAny donation unlocks* higher resolutions and heavy files in {download} permanently.\n\n{credit}\n\n*Heavy files and better resolutions will be available but you might still be prompted to pay with MumuCredits",
        "donate_prompt_premium": "Top up MumuCredits: pick an amount, or Custom for another one.\n\nThis account is already premium: higher resolutions and heavy files in {download} are unlocked* permanently.\n\n{credit}\n\n*Heavy files and better resolutions will be available but you might still be prompted to pay with MumuCredits",
        "donate_custom_button": "✏️ Custom {symbol}",
        "donate_too_many_stars": "That's a lot of Stars! Keep it under {max} ⭐ per top-up.",
        "donate_out_of_range": "{currency} donations need to be between {lo} and {hi} {symbol}.",
        "donate_invoice_title": 'Top up ⚡MumuCredits',
        "donate_invoice_description": "Adds {credited} ⚡MumuCredits to the balance.",
        "donate_invoice_label": '⚡MumuCredits top-up',
        "donate_invoice_description_fiat": "A one-time voluntary donation towards hosting costs. Thanks!",
        "donate_prompt_credit": "Each donated star gets converted to MumuCredits. The next {left} stars get {mult} times the usual value - {each} MumuCredits per star, as a bonus.",
        "donate_prompt_credit_first": "Each donated star gets converted to MumuCredits. First {left} stars get {mult} times the usual value - {each} MumuCredits per star, as a bonus.",
        "donate_prompt_credit_base": "Each donated star gets converted to {rate} MumuCredits.",
        "donate_invoice_error": "⚠️ Telegram wouldn't create that invoice: {error}",
        "stars_unit": "Stars",
        "donate_custom_ask": "How many {unit} to top up with? Reply with a number.",
        "donate_invalid_amount_retry": "That's not a valid amount — send /recharge to try again.",
        "donate_thanks": "🙏 Thanks for the {amount} ⭐ — genuinely appreciated!",
        "topup_thanks": "⚡ Recharged — {stars} ⭐ received. Thanks!\n\nAdded to the balance: +{total} ⚡\nBalance now: {balance} ⚡",
        "topup_thanks_bonus": "{bonus} ⚡ of them are the bonus for the first stars.",
        "credit_cannot_be_withdrawn": "⚡MumuCredits pay for conversions in ConvertBot and large downloads in DownloaderBot. Bought ones never expire; they can NOT be withdrawn or turned back into Stars. Payment problem? /paysupport",
        "topup_refunded": "⚠️ The {stars} ⭐ payment went through, but the MumuCredits didn't reach the balance, so the {stars} ⭐ were refunded. Please try again in a few minutes.",
        "topup_failed": "⚠️ The {stars} ⭐ payment went through, but the MumuCredits didn't reach the balance. Nothing is lost — it will be added by hand. Follow up: /paysupport",
        "paysupport_text": "💳 Help with a payment\n\nPayments are FINAL: Stars are NOT refunded, and MumuCredits can NOT be withdrawn or turned back into Stars. Only a payment that couldn't become MumuCredits is refunded, automatically and in full.\n\nCharged with no MumuCredits, or charged twice? Write to {contact} with the date, the amount and the Telegram ID, {user_id}. It's put right with MumuCredits.\n\n/balance lists the payments.",
        "report_button": "🐞 Send more details",
        "problem_logged_note": "Anonymous technical report saved.",
        "problem_logged_note_optin": "Anonymous technical report saved. More details can be sent, by choice.",
        "report_disclaimer": "📨 Send more details with incident {incident}?\n\nSaved already, with no personal details: the bot, code {code}, the time, the version.\n\nSend adds:\n• the Telegram ID\n• the @username, if there is one\n• the language\n• private chat or group\n\nNever messages or files. Cleared after 30 days, or now with /deletemydata.",
        "report_send": "📨 Send",
        "report_cancel": '✖️ Cancel',
        "report_sent": "✅ Thanks — added to incident {incident}.",
        "report_already": "The details are already on incident {incident}.",
        "report_cancelled": "Cancelled — nothing was sent.",
        "report_failed": "⚠️ The report couldn't be sent right now. Please try again later.",
        "report_invalid": 'This button no longer works.',
        "crash_notice": "⚠️ Something went wrong on the bot's side, so that wasn't done. Please try again.",
        "file_too_big_notice": "⚠️ Not done: the file is over 20 MB, and Telegram lets bots receive nothing bigger. A smaller file can be sent instead.",
        "sandbox_notice": "🧪 Test mode — no real Stars were charged for this.",
        "balance_header": "⚡ Balance: {balance}",
        "balance_totals": "Paid {paid} ⭐ in total · credited {credited} ⚡ · spent {spent} ⚡",
        "balance_rate": "The next {left} ⭐ earn {each} ⚡ each ({mult}×).",
        "balance_rate_base": '1 ⭐ buys {rate} ⚡.',
        "balance_bonus_line": "{bonus} ⚡ of them were a gift, and {soon} ⚡ of the gift expire on {date} if not spent.",
        "premium_line": "👑 Premium user, permanently: higher resolutions, longer videos and larger limits in {download}.",
        "balance_recent": "Recent:",
        "balance_empty_hint": "/recharge adds MumuCredits at any time.",
        "bot_short_description": (
            "Converts pictures, raw photos, video, audio, documents, slides, spreadsheets, subtitles, archives — about 100 formats."
        ),
        "bot_description": "Send a file and pick what to turn it into. Pictures, raw, video, audio, documents, slides, spreadsheets, subtitles, archives — about 100 formats in, 60 out.\n\nAn iPhone HEIC becomes a JPG. Several pictures become one PDF. A PDF becomes pictures or text. /formats has the rest.\n\nAnything under 3 MB is free. Above that it is priced by size in ⚡MumuCredits, bought with Stars and shown before the choice. If the bot fails, the MumuCredits come back.\n\nEnglish, Uzbek and Russian. /privacy says what is kept.",
        # ---- shared policy keys (/privacy, /terms, /deletemydata) ----
        "privacy_heading": "🔒 Privacy",
        "privacy_kept_heading": "What this bot keeps:",
        "privacy_stored": "• the Telegram ID and language\n• the file sent: deleted once converted, or up to 15 minutes after each conversion when \"keep file\" is on; anything a crash leaves behind is swept up automatically\n• the MumuCredits balance, and every top-up, charge and return: the amount, what it was for, and Telegram's payment ID for anything paid\n• a timestamp each time the bot is used, to count users\n• daily button-tap counts for the whole bot, not per person\n• daily counts of conversions, by format, and the most by any one account, for the whole bot, without saying whose\n• whatever the bot is in the middle of doing in the chat, until it's done",
        "privacy_problems_heading": "When something goes wrong:",
        "privacy_problems": (
            "Every error is logged without anyone's details: its code, an incident number, the time and the bot's version.\n\nUnder a crash, a failed /deletemydata or /feedback, or an error that keeps happening in one chat, \"Send more details\" attaches the Telegram ID, @username, language and chat type (private or group) to that one incident — only after a tap on Send. Never messages or files. They are cleared after 30 days, or at once with /deletemydata. Error records are deleted after 180 days."
        ),
        "privacy_seen_by_heading": "Who else sees it:",
        "privacy_seen_by": (
            "• Telegram, which carries every message\n• the hosting provider and the database the bot uses"
        ),
        "privacy_others": (
            "• nobody else — files are converted on the bot's own server and never handed to an outside service"
        ),
        "privacy_kept_for_heading": "How long it stays:",
        "privacy_kept_for": "Settings stay until they are erased or the bot is no longer used. Usage times go after about three months; daily counts of what was done, which say nothing about who, after 400 days. Payment records and the MumuCredits balance stay longer, for payment disputes. Reserve copies of the database are kept for emergencies only, and never used once older than 30 days. After /deletemydata, a note of the ID is kept for 30 days, so that restoring a copy erases the data again.\n\nNothing is sold, used for ads, or given to anyone not named above.",
        "privacy_your_choices": (
            "Options:\n/deletemydata — erase everything this bot holds about this account\n/terms — the rules\n\nBlocking the bot erases nothing, so send /deletemydata first."
        ),
        "terms_heading": "📜 Terms",
        "terms_use": (
            "Use it within the law and Telegram's terms. Harassing anyone or pushing past the bot's limits gets an account blocked."
        ),
        "terms_specific": "Files: convert only what the sender has the right to. Under 3 MB is free; above that, the price in ⚡ is shown before a format is chosen. ⚡ is taken when a conversion STARTS: it comes back if the bot fails, NOT if the conversion is cancelled.",
        "terms_money": "Money: /recharge buys ⚡MumuCredits: 2 ⚡ per ⭐, or 6 for the first 50 Stars. Bought ones never expire; ones given as a gift do. Any payment, once, also makes a premium user for good: higher resolutions, longer videos and larger limits in DownloaderBot (this has nothing to do with Telegram Premium). Payments are FINAL: Stars are NOT refunded and MumuCredits can NOT be withdrawn — except a payment that couldn't become MumuCredits, which is refunded automatically. Telegram handles payments; the bot never sees a card. Problems: /paysupport",
        "terms_no_warranty": (
            "No promises: one person runs this for free, and it can be slow, wrong or down without warning. Keep copies of anything that matters."
        ),
        "policy_full_text": "Full text: {url}",
        "policy_contact": "Questions, complaints or a data request: {contact}",
        "delete_data_confirm": "⚠️ Everything this bot holds about this account will be erased. There is no undo.",
        "delete_data_consequences": "The language, top-up reminder and usage records go. No files are involved: they were deleted after converting.\n\nPayment records stay, without the username, for payment disputes. The MumuCredits balance stays too (/balance).",
        "delete_data_button_yes": "🗑 Erase it",
        "delete_data_button_no": "↩️ Keep the data",
        "delete_data_kept": "Nothing was erased.",
        "delete_data_done": (
            "🗑 Done — {rows} record(s) erased. Send /start any time to begin fresh."
        ),
        "delete_data_failed": (
            "Couldn't erase it — something went wrong on the bot's side. Please try again in a few minutes."
        ),
        "language_set_confirmation": "✅ Language set to English.",
        "cancel_header": "\u274c Cancelled:",
        "cancel_nothing": "Nothing to cancel.",
        "cancel_ask": "Which one should be stopped? Waiting now:",
        "cancel_kept": "OK — nothing cancelled.",
        "cancel_reply_box_freed": "The reply box is free again.",
        "cancel_button_all": "❌ All of it",
        "cancel_button_none": "↩️ Nothing, keep going",
        "cancel_button_donation": '💸 Top-up amount',
        "cancel_item_donation": "the top-up amount that was asked for",
        "cancel_item_stale_prompt": "an old unanswered question",
        "feedback_ask": (
            "💬 A message for the operator of these bots: reply to this message.\n\nIt is sent without a name, so no answer can come back. /cancel to stop."
        ),
        "feedback_placeholder": "Feedback",
        "feedback_text_only": "Please send text as a reply to this message, or /cancel.",
        "feedback_thanks": "✅ Thanks — sent anonymously.",
        "feedback_limit": "That's {per_day} today, the daily limit. Thanks — write again tomorrow.",
        "feedback_failed": "Not sent — something went wrong on the bot's side. Please try again later.",
        "cancel_button_feedback": "💬 Feedback",
        "cancel_item_feedback": "the feedback asked for",
        "help_brief": (
            "How it works:\n\n• Send a file and choose what it should become. /formats lists everything.\n• 📝 Text from a photo or scanned PDF: send it and choose TXT or Searchable PDF.\n• The price in ⚡MumuCredits is shown before anything is taken. /recharge tops up; /balance shows what is left.\n• Ideas or problems: /feedback\n\nMain commands: /convert · /formats · /balance · /recharge · /cancel\nEvery command, and the prices: the full guide, below or /fullhelp.\n\n"
        ),
        "help_full_button": "📖 Full guide",
        "help_brief_button": "↩️ Short version",
        "help_page_everything": "The full guide: /fullhelp",
        "help_page_gone": "That help page is gone. Send /help.",
        "price_free_upto": "0–{mb} MB: ",
        "price_over": "over {mb} MB: ",
        "helppage_convert": (
            "🔄 /convert — turning a file into another format\n\n1. Send the file — or send /convert first, then the file. Up to {max_mb} MB.\n2. The formats it can become are listed. Tap one; \"⋯ More formats\" shows the rest.\n3. A free conversion starts at once. Otherwise the price is shown first, and only \"✅ Convert\" starts it — nothing is taken before that.\n\nPrice in ⚡MumuCredits:\n{pricing}\n\n• Free: the file sent and the file returned come to less than {free_mb} MB together.\n• The ⚡ is taken when the conversion starts, not while it waits its turn. If the bot fails it (the file is refused, it runs out of time, or the result can't be sent), the ⚡ goes back to the balance. A cancelled conversion doesn't get it back.\n• The price screen says how big the result may be. If it comes out bigger, it isn't sent, and the ⚡ goes back.\n• An album of pictures gets one menu for all of them (up to {batch} files). PDF puts one picture on each page; the other formats come back as a ZIP.\n• 📝 Text from a photo or a scanned PDF: choose TXT (just the text) or Searchable PDF (the same pages, with text that can be selected and searched). For a picture, both are under \"⋯ More formats\". A Searchable PDF can be made from up to {ocr_pages} scanned pages. \"🔤 Text language\" switches between English, Russian and Uzbek. Up to {ocr_free_pages} page(s), with the files under {free_mb} MB, reading the text is free.\n• \"📌 Keep file for more formats\" keeps the file {minutes} minutes after each conversion, so it can be converted again without sending it again. It is off at first: the file is deleted straight after.\n• The format menu waits {minutes} minutes for a choice.\n\nExample: send report.docx and tap PDF. A small document converts at once, for free. A bigger one first shows its price — {least} ⚡ or more — and \"✅ Convert\" starts it."
        ),
        "helppage_recharge": (
            "⭐ /recharge — topping up ⚡MumuCredits\n\nConversions are paid in ⚡MumuCredits, and ⚡ is bought with Telegram Stars (⭐).\n1. Send /recharge and tap an amount ({options} ⭐), or \"✏️ Custom ⭐\" for another one. Or straight away: /recharge 200.\n2. Telegram asks for the payment. The ⚡ is on the balance as soon as the payment arrives.\n\nWhat one ⭐ buys depends on how many Stars have been paid in all, ever, in any Mumu bot:\n{ladder}\n{bonus_rule}\n• MumuCredits given as a gift are spent first, the soonest-to-expire first. /balance shows how many of them there are, and when they run out.\n• Payments are final: Stars are not refunded, and MumuCredits can't be withdrawn or turned back into Stars.\n• /donate is the same command.\n\n{example}"
        ),
        "helppage_recharge_step_first": "  • the first {stars} ⭐: {each} ⚡ each{split}",
        "helppage_recharge_step_next": "  • the next {stars} ⭐: {each} ⚡ each{split}",
        "helppage_recharge_step_after": "  • after that: {rate} ⚡ each",
        "helppage_recharge_flat": "  • {rate} ⚡ for every ⭐",
        "helppage_recharge_bonus_part": " ({rate} + {bonus} bonus)",
        "helppage_recharge_bonus_rule": "Bought MumuCredits never expire, the bonus included. Only ones given as a gift do.",
        "helppage_recharge_example": "Example: a first payment of {stars} ⭐ gives {total} ⚡: {base} ⚡, and {bonus} ⚡ as the bonus.",
        "helppage_recharge_example_flat": "Example: {stars} ⭐ give {total} ⚡.",
        "helppage_balance": (
            "⚡ /balance — the MumuCredits, and where they went\n\n/balance shows:\n• the balance, and in all: the Stars paid, the ⚡ they gave, the ⚡ spent;\n• how much of the balance was a gift, how much of that runs out first, and on which day;\n• what the next Stars would buy;\n• the last {rows} movements, each with its date and one word:\n  topup — ⚡ for Stars paid\n  bonus — the extra ⚡ a top-up gave; it doesn't expire\n  grant — ⚡ given: a gift (it expires at the end of the day it names) or MumuCredits added by the operator of these bots (they don't expire)\n  spend — a conversion\n  returned — a conversion's ⚡ back, because the bot failed it\n  adjustment — a correction by the operator of these bots\n  expired — a gift that ran out unused\n• A gift is spent before the rest, the soonest-to-expire first.\n• One wallet: the same balance in all Mumu bots.\n\n{example}"
        ),
        "helppage_balance_example": "Example: a first payment of {stars} ⭐ shows as \"+{base} ⚡ topup\" and \"+{bonus} ⚡ bonus\".",
        "helppage_balance_example_one": "Example: a first payment of {stars} ⭐ shows as \"+{total} ⚡ topup\".",
        "privacy_feedback_heading": "After /feedback:",
        "privacy_feedback": (
            "It reaches the operator with the bot's name and the chosen language — no name, username or ID. No reply is possible. A copy is kept for 30 days."
        ),
        "cancel_item_conversion": "the .{ext} file waiting to be converted",
        "cancel_button_conversion": "🔄 The file waiting to convert",
        # ---- convert_bot-specific keys ----
        "start_greeting": "Hey! Send a file and it gets converted to another format.\n\n",
        "help_text": "Send a file and it gets converted to another format.\n\nCommands:\n/convert - start a conversion (or just send a file)\n/formats - every format read and written\n/balance (or /mystars) - ⚡MumuCredits and what it was spent on\n/recharge (or /donate) - top up ⚡MumuCredits\n/cancel - stop the current step\n/feedback - write to the operator of these bots (anonymous)\n/paysupport - trouble with a payment\n/en, /uz, /rus - switch language (or /language)\n/privacy - what is kept, and for how long\n/terms - what this bot may be used for\n/deletemydata - delete all stored data\n/start - start over\n/fullhelp - this guide (/help - the short one)\n\nPrice in ⚡MumuCredits:\n{pricing}\n\n⚠️ Payments are final — Stars are NOT refunded, and ⚡MumuCredits can NOT be withdrawn. ⚡ is taken when a conversion STARTS and comes back only if the bot fails it.\n\n",
        "convert_start_prompt": (
            "Send a file to convert, up to {max_mb} MB. Several pictures at once can become one PDF. /formats lists every format.\n\nPrice in ⚡MumuCredits:\n{pricing}\n\n/cancel to stop."
        ),
        "cancelled": "Cancelled.",
        "btn_cancel_conversion": "✖️ Cancel",
        "unknown_extension": (
            "Can't tell this file's format — send it as a document with an extension (e.g. photo.png)."
        ),
        "file_too_large_download": "That file is over {max_mb} MB — Telegram bots can't download anything bigger, sorry.",
        "file_too_large_in_group": "Files over {limit} MB come through only in a private chat with the bot. Send this one there: up to {max_mb} MB is accepted.",
        "big_download_unavailable": "Not downloaded: files over {limit} MB can't be received right now. Try again in a few minutes, or send a file under {limit} MB.",
        "card_downloading": "📥 Downloading the file…",
        "card_download_sizes": "{done} of {total}",
        "card_converting": "Converting…",
        "card_sending": "Sending the result…",
        "card_elapsed": "{elapsed} so far",
        "card_left": "about {left} left",
        "card_paid": "{price} ⚡ taken, {balance} ⚡ left.",
        "card_free": "Free conversion.",
        "download_too_slow": "it was still arriving after {minutes} minutes",
        "download_stalled": "it stopped arriving: nothing came through for {seconds} seconds",
        "restarting_send_again": "🔄 The bot is being updated — send that again in a few seconds.",
        "gift_granted": "🎁 Mumu bots passed 100 users — thanks! {amount} free ⚡MumuCredits have been added, good until {date}: about {conversions} paid conversions in {convert} or big downloads in {download}. /balance",
        "credit_updated": "🎁 The balance has been updated from {before} ⚡ to {after} ⚡!",
        "gift_claimed": "🎁 Gift: {amount} free ⚡MumuCredits — Mumu bots passed {users} users, thanks!\nGood until {date} (UTC): about {conversions} paid conversions in {convert} or big downloads in {download}.\n/balance",
        "gift_offer": "🎁 Mumu bots passed {users} users: {amount} free ⚡MumuCredits for everyone, once.\nClaim it by {claim_by} (UTC) with the button below or /gift. It can be spent until {spend_by}.",
        "gift_claim_button": "🎁 Claim {amount} ⚡",
        "gift_already_had": "🎁 This gift has already been claimed: one per person. /balance",
        "gift_not_open": "🎁 No gift can be claimed right now.",
        "download_failed": "Couldn't download that file: {error}\n\nThat's usually a hiccup on the way — please send the file again.",
        "unsupported_format": "\".{ext}\" isn't a supported format — /formats lists the supported ones.",
        "not_for_this_file": "That one isn't available for this file (an album, or a PDF with no scanned page).",
        "file_too_large_convert": "That file is {size} MB, over the {max_mb} MB limit — can't convert it.",
        "no_target_formats": "No different target format is available for that file.",
        "category_image": "image",
        "category_video": "video",
        "category_audio": "audio",
        "convert_options_prompt": "Got it — {size} {category} file. Convert to:\n\n{price_line}",
        "price_after_format": "Pick a format to see the price — nothing is charged before that.",
        "quote_line_sizes": "{in_size} in · about {out_size} out",
        "quote_free": "Free — the whole job stays under {mb} MB.",
        "quote_cost": "Cost: {price} ⚡",
        "quote_fixed": "This price is fixed — a bigger result doesn't cost more.",
        "quote_balance": "Balance: {balance} ⚡.",
        "btn_quote_go": "✅ Convert · {price} ⚡",
        "btn_quote_free": "✅ Convert",
        "btn_quote_back": "↩️ Another format",
        "converted_file_caption": "Here's the converted file!",
        "converted_file_caption_free": "Here's the converted file! (free)",
        "conversion_expired": "This conversion session expired — send the file again.",
        "convert_invoice_title": "Convert {src} to {target}",
        "convert_invoice_description": "One-time conversion of a {size_kb} KB file.",
        "convert_invoice_label": "{src}→{target} conversion",
        "topup_needed": "This costs {price} ⚡ and the balance is {balance} ⚡.\n\nInvoice sent: {stars} ⭐ adds {credited} ⚡; what's left stays on the balance. /cancel to back out.",
        "credit_policy_note": "⚠️ ⚡ is taken when the conversion STARTS. It comes back if the bot fails; NOT if the conversion is cancelled. Stars are not refunded.",
        "send_limit_note": "📤 The result can be up to {mb} MB. If it's bigger, it isn't sent and the ⚡ comes back.",
        "too_many_megapixels": "That picture is {mp} megapixels — over the {max} MP that can be converted safely. Nothing was charged.",
        "too_big_to_send_note": "📐 {formats} aren't offered: at {mp} MP they would come out over the {limit} MB a bot can send. JPG, WEBP or AVIF keep it sendable.",
        "raw_too_big": "That raw photo is {mp} MP — up to {max} can be converted. Nothing was charged.",
        "raw_half_note": "⚠️ This raw photo is {mp} MP, so it's converted at half size ({out} MP).",
        "video_fit_hdr_note": "⚠️ This video is {w}×{h} HDR, so it's converted at {fw}×{fh}. The colours are kept.",
        "video_fit_big_note": "⚠️ NOTE: this video is {w}×{h}. WEBM is made at {fw}×{fh} here; MP4, MKV and MOV keep the full size.",
        "video_fit_huge_note": "⚠️ This video is {w}×{h}, so it's converted at {fw}×{fh}.",
        "nothing_sendable": "Every format on offer would come out over the {limit} MB a bot can send for a picture this size. Nothing was charged.",
        "too_big_to_send_alert": 'That format would come out over the {limit} MB a bot can send for this picture.',
        "keep_toggle_off": '📌 Keep file for more formats: off',
        "keep_toggle_on": '📌 Keep file for more formats: on',
        "ocr_lang_toggle": "🔤 Text language: {name} (tap to change)",
        "ocr_lang_set": "Text language is now {name}.",
        "ocr_lang_eng": "English",
        "ocr_lang_rus": "Russian",
        "ocr_lang_uzb": "Uzbek (Latin and Cyrillic)",
        "ocr_too_many_pages_note": "⚠️ Text is read on at most {max} scanned pages, and this PDF has more. TXT gives only the text already in it, and Searchable PDF isn't offered.",
        "target_ocrpdf": "Searchable PDF",
        "keep_explained_on": "The file is kept for {minutes} minutes after each conversion, so it can be converted to other formats too. /cancel deletes it sooner.",
        "keep_explained_off": "The file will be deleted as soon as it has been converted.",
        "storage_full_user": "{used} MB of files are already waiting here (limit {limit} MB). Wait for a conversion to finish or /cancel one, then send again.",
        "storage_full_global": "Temporary space is short right now — send that again in a few minutes.",
        "cancel_item_job_running": "the {target} conversion of the {size} MB {src} — running",
        "cancel_item_job_queued": "the {target} conversion of the {size} MB {src} — queued, nothing charged yet",
        "cancel_button_job": '⏹ {target} conversion',
        "queue_full": "{count} conversions are already queued or running. Send more when some of them finish.",
        "job_queued": '⏳ {src} → {target} is queued, {ahead} ahead of it. Nothing is taken until it starts.',
        "job_starting": '⏳ {src} → {target}: starting…',
        "job_not_running": 'That conversion has already finished.',
        "payment_kept_as_credit": "Payment received — +{credited} ⚡, the balance is {balance} ⚡. The file had already expired, so nothing was converted; send it again and it will be paid from the balance.",
        "job_progress": "⏳ Still converting — {elapsed} min so far. Next update in {next} min; the result within {last} min.",
        "job_progress_last": "⏳ Still converting — {elapsed} min so far. Within {last} min it's done, or stopped with the ⚡ returned.",
        "job_stop_button": '⏹ Stop',
        "job_stop_button_queued": '✖ Remove from queue',
        "job_done": '✅ {src} → {target} done.',
        "balance_left_line": "{balance} ⚡ left on the balance.",
        "job_user_stopped": '⏹ Stopped — the {price} ⚡ it started with stays spent.',
        "job_user_stopped_free": '⏹ Stopped.',
        "job_removed_from_queue": '✖ Removed from the queue — nothing was charged.',
        "job_no_credit": "That conversion couldn't start: it costs {price} ⚡ and the balance is {balance} ⚡. Nothing was charged — /recharge tops it up.",
        "job_refunded_line": "The {price} ⚡ went back to the balance — now {balance} ⚡.",
        "job_reason_refused": "That file couldn't be converted: {detail}",
        "job_reason_timeout": "That conversion ran past its {minutes}-minute limit, so it was stopped.",
        "job_reason_too_slow": "This would take about {minutes} minutes, over the {limit} limit, so it was stopped. A shorter clip or lower resolution will fit.",
        "job_reason_crash": "The conversion failed on the bot's side. Try again — send the file once more.",
        "job_reason_no_memory": "This needs more memory than the server has (common with 4K and HDR video). A 1080p or lower version will convert.",
        "job_reason_too_large": "The {target} came out at {mb} MB, over the {limit} MB a bot can send. JPG, WEBP or AVIF are much smaller.",
        "job_reason_send_failed": "The file was converted, but sending it failed. Try again — send the file once more.",
        "job_reason_interrupted": "The bot was restarted in the middle of that conversion. Send it again in a minute.",
        "unknown_order": "Unknown order.",
        "unrecognized_message": (
            "That can't be converted — send a file, or see /formats. Name a format (\"heic\") to see what it becomes."
        ),
        "unknown_command": "That command isn't recognized. Send /start to see what this bot does.",
        # ---- /formats, and the two-level format menu ----
        "category_document": "document",
        "category_presentation": "presentation",
        "category_data": "data",
        "category_subtitle": "subtitle",
        "category_archive": "archive",
        "formats_title": "📁 Supported formats",
        "formats_intro": (
            "{sources} formats in, {targets} out. Send a file to see what it can become, or tap a category below."
        ),
        "formats_highlights": (
            "Some of the less obvious ones:\n• iPhone photo (HEIC) → JPG or PNG\n• Any picture — or a whole album at once — into one PDF\n• PDF or EPUB → PNG, JPG or plain text\n• PowerPoint: PPT ↔ PPTX ↔ PDF, a PDF as editable slides, or the slides as pictures\n• Word: DOC ↔ DOCX ↔ ODT ↔ PDF, or HTML and Markdown\n• Excel: XLS ↔ XLSX ↔ ODS, or CSV, JSON and PDF\n• A PDF's tables → an Excel sheet (XLSX or XLS)\n• CSV, JSON or XML → an XLSX spreadsheet\n• Camera raw (CR3, NEF, ARW, DNG…) → JPG, PNG or a 16-bit TIFF\n• A RAR or 7z a phone cannot open → ZIP\n• Subtitles: SRT, VTT and ASS between each other, or just the transcript"
        ),
        "formats_reads": "Reads",
        "formats_writes": "Writes",
        "formats_category_title": "📁 {category} files",
        "formats_lookup": ".{ext} is in the {category} category. It converts to: {targets}",
        "formats_lookup_none": (
            ".{ext} can be read, but there is nothing this host can turn it into."
        ),
        "formats_lookup_unknown": (
            "\".{ext}\" is not a known format — /formats lists every known one."
        ),
        "btn_more_formats": "⋯ More formats",
        "btn_fewer_formats": "‹ Fewer",
        "btn_what_formats": "📁 Which formats?",
        "btn_formats_back": "‹ All categories",
        "convert_options_prompt_batch": (
            "Got it — {count} files, {size} in all. Convert to:\n\n{price_line}"
        ),
        "converted_file_caption_zip": "Done — {items} files, in a zip.",
        "converted_file_caption_pdf": "Done — {items} pictures, one per page.",
        "converted_file_caption_pages": "Done — {items} pages, in a zip.",
        "converted_docx_note": (
            "Editable text with headings, bold and pictures. The page layout (columns, tables) isn't kept."
        ),
        "converted_layout_note": (
            "Headings, emphasis, lists and tables are kept; the layout is re-flowed."
        ),
        "batch_mixed_formats": (
            "These files are different formats — send them one at a time. Several pictures can become one PDF."
        ),
        # ---- convert_utils.py pricing-table strings ----
        "price_free": "Free",
        "price_not_supported": "not supported",
        "price_cloud_api_note": "(cloud Bot API's 20 MB download ceiling)",
        "price_from": "from {price} ⚡: most pictures, songs and documents",
        "price_example": "a {mb} MB video to MP4: {price} ⚡",
        "price_at_most": "the biggest file there is, {mb} MB: at most {price} ⚡",
        "price_quoted_first": "The exact price is shown before anything is charged, and that is the price charged.",
    },
    "uz": {
        "animation_too_long_note": "🎞 {formats} taklif qilinmaydi: video {seconds} soniyadan uzun. Uni qisqartiring yoki video formatni tanlang.",
        "animation_too_long_alert": "Bu video {seconds} soniyadan uzun — animatsiya uchun juda uzun. Hech narsa yechilmadi.",
        "animation_no_picture_note": "🎞 {formats} taklif qilinmaydi: faylda faqat ovoz bor, tasvir yo'q.",
        "animation_no_picture_alert": "Bu faylda faqat ovoz bor, tasvir yo'q — undan animatsiya chiqmaydi. Hech narsa yechilmadi.",
        "animation_length_unknown_note": "🎞 Bu videoning uzunligini aniqlab bo'lmadi, shuning uchun {formats} uning ko'pi bilan birinchi {seconds} soniyasini oladi.",
        "animation_too_many_frames": "Bu animatsiyada {frames} ta kadr bor; ko'pi bilan {max} tasini o'girish mumkin. Hech narsa yechilmadi. Qisqarog'ini yuboring.",
        "transfer_waiting": "⏳ Boshqa katta fayl ko'chirilmoqda. Bunisi undan keyin boshlanadi.",
        "flood_wait": "Juda tez — taxminan {seconds} soniya kutib, davom eting.",
        "sibling_blurb": 'Oilamizdagi boshqa botlar pastda 👇',
        "donation_nudge": "⚡ Katta fayllar tez-tez o'giriladimi? /recharge orqali MumuCredits'ni oldindan to'ldirib qo'yish mumkin, istalgan miqdor esa {download} da yuqoriroq sifatni butunlay ochadi.",
        "donate_unknown_currency": '"{currency}" degan valyuta yo\'q — xtr yoki usd deb yozing.',
        "donate_currency_not_configured": "Bu botda hozircha {currency} bilan to'lab bo'lmaydi — Stars'dan foydalaning.",
        "donate_invalid_amount": "Miqdor noto'g'ri — masalan, /recharge 500 deb yozing.",
        "donate_prompt": "MumuCredits'ni to'ldirish: miqdorni tanlang yoki boshqa miqdor uchun «Boshqa»ni bosing.\n\nIstalgan xayriya {download} da yuqoriroq sifat va katta fayllarni butunlay ochadi*.\n\n{credit}\n\n*Katta fayllar va yuqoriroq sifat ochiq bo'ladi, lekin ular uchun baribir MumuCredits so'ralishi mumkin",
        "donate_prompt_premium": "MumuCredits'ni to'ldirish: miqdorni tanlang yoki boshqa miqdor uchun «Boshqa»ni bosing.\n\nBu akkaunt allaqachon premium: {download} da yuqoriroq sifat va katta fayllar butunlay ochiq*.\n\n{credit}\n\n*Katta fayllar va yuqoriroq sifat ochiq bo'ladi, lekin ular uchun baribir MumuCredits so'ralishi mumkin",
        "donate_custom_button": "✏️ Boshqa {symbol}",
        "donate_too_many_stars": "Bu juda ko'p! Bir martalik to'ldirish {max} ⭐ dan oshmasin.",
        "donate_out_of_range": "{currency} bilan xayriya {lo} dan {hi} {symbol} gacha bo'lishi kerak.",
        "donate_invoice_title": "⚡MumuCredits'ni to'ldirish",
        "donate_invoice_description": "Balansga {credited} ⚡MumuCredits qo'shadi.",
        "donate_invoice_label": '⚡MumuCredits',
        "donate_invoice_description_fiat": 'Server xarajatlari uchun bir martalik ixtiyoriy xayriya. Rahmat!',
        "donate_prompt_credit": "Xayriya qilingan har bir yulduz MumuCredits'ga aylanadi. Keyingi {left} ta yulduz odatdagidan {mult} baravar ko'p beradi: bonus sifatida har biriga {each} MumuCredits.",
        "donate_prompt_credit_first": "Xayriya qilingan har bir yulduz MumuCredits'ga aylanadi. Dastlabki {left} ta yulduz odatdagidan {mult} baravar ko'p beradi: bonus sifatida har biriga {each} MumuCredits.",
        "donate_prompt_credit_base": "Xayriya qilingan har bir yulduz {rate} MumuCredits'ga aylanadi.",
        "donate_invoice_error": "⚠️ Telegram to'lov hisobini yaratmadi: {error}",
        "stars_unit": "Stars (yulduzcha)",
        "donate_custom_ask": "Balans qancha {unit} ga to'ldirilsin? Faqat sonni yozib yuboring.",
        "donate_invalid_amount_retry": "Miqdor noto'g'ri — qaytadan urinish uchun /recharge yuboring.",
        "donate_thanks": '🙏 {amount} ⭐ uchun katta rahmat!',
        "topup_thanks": "⚡ Balans to'ldirildi — {stars} ⭐ qabul qilindi. Rahmat!\n\nBalansga qo'shildi: +{total} ⚡\nHozirgi balans: {balance} ⚡",
        "topup_thanks_bonus": "Shundan {bonus} ⚡ — dastlabki yulduzlar uchun bonus.",
        "credit_cannot_be_withdrawn": "⚡MumuCredits bilan ConvertBot'dagi konvertatsiyalar va DownloaderBot'dagi katta yuklamalar to'lanadi. Sotib olinganlari hech qachon tugamaydi; ularni yechib olib yoki Stars'ga aylantirib BO'LMAYDI. To'lov bilan muammo? /paysupport",
        "topup_refunded": "⚠️ {stars} ⭐ to'lov o'tdi, lekin MumuCredits balansga tushmadi, shuning uchun {stars} ⭐ qaytarildi. Bir necha daqiqadan keyin qayta urinib ko'ring.",
        "topup_failed": "⚠️ {stars} ⭐ to'lov o'tdi, lekin MumuCredits balansga tushmadi. Hech narsa yo'qolmaydi — u qo'lda qo'shib qo'yiladi. Kuzatish: /paysupport",
        "paysupport_text": "💳 To'lov bo'yicha yordam\n\nTo'lovlar QAYTARILMAYDI: Stars qaytarilMAYDI, MumuCredits'ni yechib olib yoki Stars'ga aylantirib BO'LMAYDI. Faqat MumuCredits'ga aylanmagan to'lov avtomatik ravishda to'liq qaytariladi.\n\nPul yechildi-yu MumuCredits kelmadimi yoki ikki marta yechildimi? {contact} ga sana, miqdor va Telegram ID raqamini ({user_id}) yozing. MumuCredits bilan to'g'rilab beriladi.\n\n/balance to'lovlarni ko'rsatadi.",
        "report_button": "🐞 Qo'shimcha ma'lumot yuborish",
        "problem_logged_note": "Anonim texnik hisobot saqlandi.",
        "problem_logged_note_optin": "Anonim texnik hisobot saqlandi. Ixtiyoriy ravishda qo'shimcha ma'lumot yuborish mumkin.",
        "report_disclaimer": "📨 {incident} hodisasiga qo'shimcha ma'lumot yuborilsinmi?\n\nAllaqachon saqlangan, shaxsiy ma'lumotlarsiz: bot, {code} kodi, vaqt, versiya.\n\n«Yuborish» qo'shadi:\n• Telegram ID raqami\n• bo'lsa, @username\n• til\n• shaxsiy suhbatmi yoki guruh\n\nXabarlar va fayllar hech qachon kirmaydi. 30 kundan keyin o'chiriladi, /deletemydata bilan esa darhol.",
        "report_send": "📨 Yuborish",
        "report_cancel": '✖️ Bekor qilish',
        "report_sent": "✅ Rahmat — {incident} hodisasiga qo'shildi.",
        "report_already": "Ma'lumotlar {incident} hodisasida allaqachon bor.",
        "report_cancelled": "Bekor qilindi — hech narsa yuborilmadi.",
        "report_failed": "⚠️ Hozir xabarni yuborib bo'lmadi. Keyinroq qayta urinib ko'ring.",
        "report_invalid": 'Bu tugma endi ishlamaydi.',
        "crash_notice": "⚠️ Bot tomonida xatolik yuz berdi, shuning uchun bajarilmadi. Qaytadan urinib ko'ring.",
        "file_too_big_notice": "⚠️ Bajarilmadi: fayl 20 MB dan katta, Telegram esa botlarga bundan kattasini qabul qilishga ruxsat bermaydi. Kichikroq fayl yuborish mumkin.",
        "sandbox_notice": '🧪 Test rejimi — haqiqiy Stars yechilmadi.',
        "balance_header": "⚡ Balans: {balance}",
        "balance_totals": "Jami {paid} ⭐ to'landi · {credited} ⚡ qo'shildi · {spent} ⚡ sarflandi",
        "balance_rate": 'Keyingi {left} ⭐ ning har biri {each} ⚡ beradi ({mult}×).',
        "balance_rate_base": '1 ⭐ = {rate} ⚡.',
        "balance_bonus_line": "Shundan {bonus} ⚡ — sovg'a, uning {soon} ⚡ qismi sarflanmasa, {date} kuni tugaydi.",
        "premium_line": "👑 Premium foydalanuvchi, butunlay: {download} da yuqoriroq sifat, uzunroq videolar va kattaroq limitlar.",
        "balance_recent": 'Oxirgi amallar:',
        "balance_empty_hint": "/recharge orqali balansni istalgan paytda to'ldirish mumkin.",
        "bot_short_description": (
            "Rasm, kamera raw, video, audio, hujjat, taqdimot, jadval, subtitr va arxivlarni 100 ga yaqin format orasida o'giradi."
        ),
        "bot_description": "Fayl yuboring va qaysi formatga o'girishni tanlang. Rasm, kamera raw, video, audio, hujjat, taqdimot, jadval, subtitr, arxiv — 100 ga yaqin formatdan 60 ga yaqin formatga.\n\niPhone'dagi HEIC rasm — JPG ga. Bir nechta rasm — bitta PDF ga. PDF — rasm yoki matnga. Hammasi: /formats\n\n3 MB gacha bepul. Kattaroq fayl hajmiga qarab Stars bilan sotib olinadigan ⚡MumuCredits'da to'lanadi, narx oldindan ko'rsatiladi. Bot xato qilsa, ⚡ balansga qaytadi.\n\nIngliz, o'zbek va rus tillarida. Nima saqlanishi: /privacy",
        # ---- shared policy keys (/privacy, /terms, /deletemydata) ----
        "privacy_heading": "🔒 Maxfiylik",
        "privacy_kept_heading": "Bu bot nimalarni saqlaydi:",
        "privacy_stored": "• Telegram ID raqami va til\n• yuborilgan fayl: o'girilgach o'chiriladi, «faylni saqlash» yoqilgan bo'lsa, har bir konvertatsiyadan keyin 15 daqiqagacha saqlanadi; nosozlikdan qolgan fayllar avtomatik tozalanadi\n• MumuCredits balansi va har bir to'ldirish, yechish va qaytarish: miqdor, nima uchunligi va to'langanlar uchun Telegram to'lov ID si\n• botdan har safar foydalanilgan vaqt — foydalanuvchilarni sanash uchun\n• butun bot bo'yicha kunlik tugma bosishlar soni, odamlar bo'yicha emas\n• butun bot bo'yicha kunlik konvertatsiyalar soni, format bo'yicha, bitta akkaunt eng ko'pi bilan qancha qilgani ham; kimniki ekani aytilmaydi\n• bot chatda hozir bajarayotgan ish, u tugaguncha",
        "privacy_problems_heading": "Nimadir noto'g'ri ketganda:",
        "privacy_problems": "Har bir xato hech kimning ma'lumotisiz yoziladi: kodi, hodisa raqami, vaqti va bot versiyasi.\n\nIshdan chiqish, bajarilmagan /deletemydata yoki /feedback, yoki bitta chatda takror-takror yuz berayotgan xato ostidagi «Qo'shimcha ma'lumot yuborish» o'sha hodisaga Telegram ID, @username, til va chat turini (shaxsiy yoki guruh) qo'shadi — faqat «Yuborish» bosilgandan keyin. Xabarlar va fayllar hech qachon qo'shilmaydi. Ular 30 kundan keyin yoki /deletemydata bilan darhol o'chiriladi. Xato yozuvlari 180 kundan keyin o'chiriladi.",
        "privacy_seen_by_heading": "Yana kim ko'ra oladi:",
        "privacy_seen_by": "• Telegram — barcha xabarlarni u yetkazadi\n• hosting provayderi va bot ishlatadigan ma'lumotlar bazasi",
        "privacy_others": "• boshqa hech kim — fayllar botning o'z serverida o'giriladi va tashqi xizmatlarga berilmaydi",
        "privacy_kept_for_heading": "Qancha vaqt saqlanadi:",
        "privacy_kept_for": "Sozlamalar o'chirilguncha yoki botdan foydalanish to'xtaguncha saqlanadi. Foydalanish vaqtlari taxminan uch oydan keyin, qilingan ishlarning kunlik hisobi esa (unda kimligi yo'q) 400 kundan keyin o'chiriladi. To'lov yozuvlari va MumuCredits balansi to'lov nizolari uchun uzoqroq saqlanadi. Ma'lumotlar bazasining zaxira nusxalari faqat favqulodda holatlar uchun saqlanadi va 30 kundan eskisi hech qachon ishlatilmaydi. /deletemydata dan keyin ID raqamining qaydi 30 kun saqlanadi, shunda nusxa tiklansa ham ma'lumotlar yana o'chiriladi.\n\nHech narsa sotilmaydi, reklamaga ishlatilmaydi va yuqorida aytilmaganlarga berilmaydi.",
        "privacy_your_choices": "Imkoniyatlar:\n/deletemydata — bot ushbu hisob haqida saqlagan hamma narsani o'chirish\n/terms — qoidalar\n\nBotni bloklash hech narsani o'chirmaydi, shuning uchun avval /deletemydata yuboring.",
        "terms_heading": "📜 Shartlar",
        "terms_use": "Botdan qonun va Telegram shartlari doirasida foydalaning. Kimnidir bezovta qilgan yoki bot chegaralarini buzgan akkaunt bloklanadi.",
        "terms_specific": "Fayllar: faqat yuboruvchining huquqi bor fayllarni o'giring. 3 MB gacha bepul; undan kattasining ⚡ dagi narxi format tanlashdan oldin ko'rsatiladi. ⚡ konvertatsiya BOSHLANGANDA yechiladi: bot xatosi bilan bajarilmasa qaytadi, bekor qilinsa QAYTMAYDI.",
        "terms_money": "Pul: /recharge ⚡MumuCredits sotib oladi: har ⭐ uchun 2 ⚡, dastlabki 50 Stars uchun 6. Sotib olinganlari tugamaydi, sovg'a qilinganlari tugaydi. Bir martalik istalgan to'lov butunlay premium foydalanuvchi ham qiladi: DownloaderBot'da yuqoriroq sifat, uzunroq videolar va kattaroq limitlar (Telegram Premium'ga aloqasi yo'q). To'lovlar QAYTARILMAYDI: Stars qaytarilMAYDI, MumuCredits'ni yechib olib BO'LMAYDI — MumuCredits'ga aylanmagan to'lov bundan mustasno, u avtomatik qaytariladi. To'lovlarni Telegram amalga oshiradi; bot karta raqamini ko'rmaydi. Muammo: /paysupport",
        "terms_no_warranty": "Kafolat yo'q: buni bir kishi bepul yuritadi, u sekin ishlashi, xato qilishi yoki ogohlantirishsiz to'xtashi mumkin. Muhim narsalarning nusxasini alohida saqlang.",
        "policy_full_text": "To'liq matn: {url}",
        "policy_contact": "Savol, shikoyat yoki ma'lumot so'rovi uchun: {contact}",
        "delete_data_confirm": "⚠️ Bot ushbu hisob haqida saqlagan barcha ma'lumotlar o'chiriladi. Buni ortga qaytarib bo'lmaydi.",
        "delete_data_consequences": "Til, to'ldirish eslatmasi va foydalanish yozuvlari o'chadi. Fayllar bunga aloqador emas: ular o'girilgach o'chirilgan.\n\nTo'lov yozuvlari to'lov nizolari uchun username'siz qoladi. MumuCredits balansi ham qoladi (/balance).",
        "delete_data_button_yes": "🗑 O'chirilsin",
        "delete_data_button_no": "↩️ Ma'lumotlar qolsin",
        "delete_data_kept": "Hech narsa o'chirilmadi.",
        "delete_data_done": "🗑 Tayyor — {rows} ta yozuv o'chirildi. Yangidan boshlash uchun istalgan vaqt /start yuboring.",
        "delete_data_failed": "O'chirib bo'lmadi — bot tomonida xatolik yuz berdi. Bir necha daqiqadan keyin qayta urinib ko'ring.",
        "language_set_confirmation": "✅ Til o'zbekchaga o'zgartirildi.",
        "cancel_header": "\u274c Bekor qilindi:",
        "cancel_nothing": "Bekor qilinadigan narsa yo'q.",
        "cancel_ask": "Qaysi biri bekor qilinsin? Hozir quyidagilar kutilmoqda:",
        "cancel_kept": "Yaxshi — hech narsa bekor qilinmadi.",
        "cancel_reply_box_freed": "Xabar yozish maydoni endi bo'sh.",
        "cancel_button_all": "❌ Hammasini",
        "cancel_button_none": "↩️ Hech biri, davom etilsin",
        "cancel_button_donation": "💸 To'ldirish miqdori",
        "cancel_item_donation": "kiritilishi kutilayotgan to'ldirish miqdori",
        "cancel_item_stale_prompt": "javobsiz qolgan eski savol",
        "feedback_ask": (
            "💬 Botlar operatoriga xabar: shu xabarga javob qilib yozing.\n\nXabar ismsiz yuboriladi, shuning uchun javob qaytmaydi. To'xtatish: /cancel"
        ),
        "feedback_placeholder": "Fikr-mulohaza",
        "feedback_text_only": "Shu xabarga javob qilib matn yuboring yoki /cancel.",
        "feedback_thanks": "✅ Rahmat — anonim yuborildi.",
        "feedback_limit": "Bugun {per_day} ta bo'ldi, bu kunlik chegara. Rahmat — ertaga yana yozing.",
        "feedback_failed": "Yuborilmadi — bot tomonida xatolik yuz berdi. Keyinroq qayta urinib ko'ring.",
        "cancel_button_feedback": "💬 Fikr-mulohaza",
        "cancel_item_feedback": "so'ralgan fikr-mulohaza",
        "help_brief": (
            "Bot qanday ishlaydi:\n\n• Fayl yuboring va u nimaga aylanishini tanlang. Barcha formatlar: /formats\n• 📝 Rasm yoki skanerlangan PDF dagi matn: faylni yuboring va TXT yoki Matnli PDF ni tanlang.\n• Narx ⚡MumuCredits'da hech narsa yechilishidan oldin ko'rsatiladi. /recharge to'ldiradi; /balance qancha qolganini ko'rsatadi.\n• Taklif yoki muammo: /feedback\n\nAsosiy buyruqlar: /convert · /formats · /balance · /recharge · /cancel\nBarcha buyruqlar va narxlar: to'liq qo'llanma, pastda yoki /fullhelp.\n\n"
        ),
        "help_full_button": "📖 To'liq qo'llanma",
        "help_brief_button": "↩️ Qisqa variant",
        "help_page_everything": "To'liq qo'llanma: /fullhelp",
        "help_page_gone": "Bu yordam sahifasi endi yo'q. /help yuboring.",
        "price_free_upto": "0–{mb} MB: ",
        "price_over": "{mb} MB dan ortiq: ",
        "helppage_convert": (
            "🔄 /convert — faylni boshqa formatga o'girish\n\n1. Faylni yuboring — yoki avval /convert, keyin faylni. {max_mb} MB gacha.\n2. Uni qaysi formatlarga o'girish mumkinligi ko'rsatiladi. Birini bosing; \"⋯ Yana formatlar\" qolganlarini ochadi.\n3. Bepul konvertatsiya darhol boshlanadi. Aks holda avval narxi ko'rsatiladi va uni faqat \"✅ O'girish\" tugmasi boshlaydi — undan oldin hech narsa yechilmaydi.\n\n⚡MumuCredits'dagi narx:\n{pricing}\n\n• Bepul: yuborilgan fayl va qaytadigan fayl birgalikda {free_mb} MB dan kichik bo'lsa.\n• ⚡ navbat kutayotganda emas, konvertatsiya boshlanganda yechiladi. Bot uni bajara olmasa (fayl rad etilsa, vaqt yetmasa yoki natijani yuborib bo'lmasa), ⚡ balansga qaytadi. Bekor qilingan konvertatsiyaning ⚡ i qaytmaydi.\n• Narx ekrani natija qanchalik katta bo'lishi mumkinligini aytadi. Undan katta chiqsa, yuborilmaydi va ⚡ qaytadi.\n• Rasmlar albomi uchun hammasiga bitta menyu chiqadi ({batch} tagacha fayl). PDF har bir rasmni alohida sahifaga qo'yadi; boshqa formatlar ZIP bo'lib keladi.\n• 📝 Rasm yoki skanerlangan PDF'dan matn: TXT (faqat matn) yoki Matnli PDF (o'sha sahifalar, matnini belgilash va qidirish mumkin) ni tanlang. Rasm uchun ikkalasi ham \"⋯ Yana formatlar\" ichida. Matnli PDF {ocr_pages} tagacha skanerlangan sahifadan yasaladi. \"🔤 Matn tili\" inglizcha, ruscha va o'zbekcha orasida almashtiradi. {ocr_free_pages} sahifagacha va fayllar {free_mb} MB dan kichik bo'lsa, matnni o'qish bepul.\n• \"📌 Faylni boshqa formatlar uchun saqlash\" faylni har bir konvertatsiyadan keyin {minutes} daqiqa saqlaydi — qayta yubormasdan yana o'girish mumkin. Dastlab o'chiq: fayl darhol o'chiriladi.\n• Format menyusi tanlovni {minutes} daqiqa kutadi.\n\nMisol: hisobot.docx ni yuboring va PDF ni bosing. Kichik hujjat darhol va bepul o'giriladi. Kattarog'i avval narxini ko'rsatadi — {least} ⚡ yoki ko'proq — va uni \"✅ O'girish\" boshlaydi."
        ),
        "helppage_recharge": (
            "⭐ /recharge — ⚡MumuCredits'ni to'ldirish\n\nKonvertatsiyalar ⚡MumuCredits bilan to'lanadi, ⚡ esa Telegram Stars (⭐) bilan sotib olinadi.\n1. /recharge yuboring va miqdorni bosing ({options} ⭐) yoki boshqa miqdor uchun \"✏️ Boshqa ⭐\". Yoki to'g'ridan-to'g'ri: /recharge 200.\n2. Telegram to'lovni so'raydi. To'lov kelishi bilan ⚡ balansda bo'ladi.\n\nBitta ⭐ qancha ⚡ berishi shu paytgacha istalgan Mumu botida jami qancha Stars to'langaniga bog'liq:\n{ladder}\n{bonus_rule}\n• Avval sovg'a qilingan MumuCredits sarflanadi, muddati eng tez tugaydigani birinchi. Ular qancha va qachon tugashini /balance ko'rsatadi.\n• To'lovlar qaytarilmaydi: Stars qaytarilmaydi, MumuCredits'ni yechib olib yoki Stars'ga aylantirib bo'lmaydi.\n• /donate — xuddi shu buyruq.\n\n{example}"
        ),
        "helppage_recharge_step_first": "  • dastlabki {stars} ⭐: har biri {each} ⚡{split}",
        "helppage_recharge_step_next": "  • keyingi {stars} ⭐: har biri {each} ⚡{split}",
        "helppage_recharge_step_after": "  • undan keyin: har biri {rate} ⚡",
        "helppage_recharge_flat": "  • har bir ⭐ uchun {rate} ⚡",
        "helppage_recharge_bonus_part": " ({rate} + {bonus} bonus)",
        "helppage_recharge_bonus_rule": "Sotib olingan MumuCredits, bonusi bilan birga, hech qachon tugamaydi. Faqat sovg'a qilinganlari tugaydi.",
        "helppage_recharge_example": "Misol: birinchi {stars} ⭐ to'lov {total} ⚡ beradi: {base} ⚡ va bonus sifatida {bonus} ⚡.",
        "helppage_recharge_example_flat": "Misol: {stars} ⭐ — {total} ⚡.",
        "helppage_balance": (
            "⚡ /balance — MumuCredits va ular qayerga ketgani\n\n/balance quyidagilarni ko'rsatadi:\n• balans va jami: to'langan Stars, ular bergan ⚡, sarflangan ⚡;\n• balansning qanchasi sovg'a, uning qanchasi birinchi bo'lib va qaysi kuni tugashi;\n• keyingi Stars qancha ⚡ berishi;\n• oxirgi {rows} ta amal, har biri sanasi va bitta so'z bilan:\n  topup — to'langan Stars uchun ⚡\n  bonus — to'ldirish bergan qo'shimcha ⚡; tugamaydi\n  grant — berilgan ⚡: sovg'a (ko'rsatilgan kun oxirida tugaydi) yoki botlar operatori qo'shgan MumuCredits (ular tugamaydi)\n  spend — konvertatsiya\n  returned — bot bajara olmagan konvertatsiyaning qaytgan ⚡ i\n  adjustment — botlar operatorining tuzatishi\n  expired — ishlatilmay tugagan sovg'a\n• Sovg'a qolganidan oldin sarflanadi, muddati eng tez tugaydigani birinchi.\n• Hamyon bitta: barcha Mumu botlarida balans bir xil.\n\n{example}"
        ),
        "helppage_balance_example": "Misol: birinchi {stars} ⭐ to'lov \"+{base} ⚡ topup\" va \"+{bonus} ⚡ bonus\" bo'lib ko'rinadi.",
        "helppage_balance_example_one": "Misol: birinchi {stars} ⭐ to'lov \"+{total} ⚡ topup\" bo'lib ko'rinadi.",
        "privacy_feedback_heading": "/feedback yuborilganda:",
        "privacy_feedback": (
            "U operatorga bot nomi va tanlangan til bilan yetib boradi — ism, username yoki ID raqamisiz. Javob yozib bo'lmaydi. Nusxasi 30 kun saqlanadi."
        ),
        "cancel_item_conversion": "o'girilishi kutilayotgan .{ext} fayli",
        "cancel_button_conversion": "🔄 Konvertatsiyani kutayotgan fayl",
        "start_greeting": "Salom! Fayl yuboring — u boshqa formatga o'girib beriladi.\n\n",
        "help_text": "Fayl yuboring — u boshqa formatga o'girib beriladi.\n\nBuyruqlar:\n/convert - konvertatsiyani boshlash (yoki shunchaki fayl yuboring)\n/formats - barcha formatlar\n/balance (yoki /mystars) - ⚡MumuCredits va u nimaga sarflangani\n/recharge (yoki /donate) - ⚡MumuCredits'ni to'ldirish\n/cancel - joriy amalni to'xtatish\n/feedback - botlar operatoriga yozish (anonim)\n/paysupport - to'lov bilan muammo\n/en, /uz, /rus - tilni almashtirish (yoki /language)\n/privacy - nimalar saqlanadi\n/terms - botdan nima uchun foydalanish mumkin\n/deletemydata - saqlangan barcha ma'lumotlarni o'chirish\n/start - boshidan boshlash\n/fullhelp - shu qo'llanma (/help - qisqasi)\n\nNarxlar ⚡MumuCredits'da:\n{pricing}\n\n⚠️ To'lovlar qaytarilmaydi — Stars qaytarilMAYDI, ⚡MumuCredits'ni yechib olib BO'LMAYDI. ⚡ konvertatsiya BOSHLANGANDA yechiladi va faqat bot xatosi bilan bajarilmasa qaytadi.\n\n",
        "convert_start_prompt": "O'girish uchun {max_mb} MB gacha fayl yuboring. Bir nechta rasmni bitta PDF qilish mumkin. Barcha formatlar: /formats\n\nNarxlar ⚡MumuCredits'da:\n{pricing}\n\nTo'xtatish: /cancel",
        "cancelled": "Bekor qilindi.",
        "btn_cancel_conversion": "✖️ Bekor qilish",
        "unknown_extension": "Bu fayl formatini aniqlab bo'lmadi — uni kengaytmasi bilan hujjat sifatida yuboring (masalan, photo.png).",
        "file_too_large_download": 'Afsuski, fayl {max_mb} MB dan katta — Telegram botlarga bundan katta fayllarni yuklab olishga ruxsat bermaydi.',
        "file_too_large_in_group": "{limit} MB dan katta fayllar faqat bot bilan shaxsiy chatda qabul qilinadi. Bu faylni o'sha yerga yuboring — u yerda {max_mb} MB gacha bo'lishi mumkin.",
        "big_download_unavailable": "Yuklanmadi: {limit} MB dan katta fayllarni hozir qabul qilib bo'lmayapti. Bir necha daqiqadan keyin urinib ko'ring yoki {limit} MB dan kichik fayl yuboring.",
        "card_downloading": "📥 Fayl yuklab olinmoqda…",
        "card_download_sizes": "{done} / {total}",
        "card_converting": "O'girilmoqda…",
        "card_sending": "Natija yuborilmoqda…",
        "card_elapsed": "{elapsed} o'tdi",
        "card_left": "taxminan {left} qoldi",
        "card_paid": "{price} ⚡ yechildi, balansda {balance} ⚡ qoldi.",
        "card_free": "Bepul konvertatsiya.",
        "download_too_slow": "{minutes} daqiqadan keyin ham to'liq yetib kelmadi",
        "download_stalled": "u kelishdan to'xtab qoldi: {seconds} soniya davomida hech narsa kelmadi",
        "restarting_send_again": "🔄 Bot yangilanmoqda — bir necha soniyadan keyin qayta yuboring.",
        "gift_granted": "🎁 Mumu botlari 100 foydalanuvchidan oshdi — rahmat! {amount} ta bepul ⚡MumuCredits qo'shildi, {date} gacha amal qiladi: {convert} da taxminan {conversions} ta pullik konvertatsiya yoki {download} da katta fayllar. /balance",
        "credit_updated": "🎁 Balans {before} ⚡ dan {after} ⚡ ga yangilandi!",
        "gift_claimed": "🎁 Sovg'a: {amount} ta bepul ⚡MumuCredits — Mumu botlari {users} foydalanuvchidan oshdi, rahmat!\n{date} (UTC) gacha amal qiladi: {convert} da taxminan {conversions} ta pullik konvertatsiya yoki {download} da katta fayllar.\n/balance",
        "gift_offer": "🎁 Mumu botlari {users} foydalanuvchidan oshdi: hammaga bir martalik {amount} ta bepul ⚡MumuCredits.\nUni {claim_by} gacha (UTC) quyidagi tugma yoki /gift orqali oling. Uni {spend_by} gacha ishlatish mumkin.",
        "gift_claim_button": "🎁 {amount} ⚡ ni olish",
        "gift_already_had": "🎁 Bu sovg'a allaqachon olingan: har bir kishiga bittadan. /balance",
        "gift_not_open": "🎁 Hozir olinadigan sovg'a yo'q.",
        "download_failed": "Faylni yuklab bo'lmadi: {error}\n\nBu odatda yo'ldagi vaqtinchalik uzilish — faylni qaytadan yuboring.",
        "unsupported_format": "\".{ext}\" formatini o'girib bo'lmaydi. Qo'llab-quvvatlanadigan formatlar: /formats",
        "not_for_this_file": "Bu variant bu fayl uchun mavjud emas (albom yoki skanerlangan sahifasi yo'q PDF).",
        "file_too_large_convert": "Fayl hajmi {size} MB — bu {max_mb} MB chegarasidan katta, shuning uchun uni o'girib bo'lmaydi.",
        "no_target_formats": "Bu faylni o'girish mumkin bo'lgan boshqa format yo'q.",
        "category_image": "rasm",
        "category_video": "video",
        "category_audio": "audio",
        "convert_options_prompt": "Qabul qilindi — {size} hajmli {category} fayli. Qaysi formatga o'giray?\n\n{price_line}",
        "price_after_format": "Narxni ko'rish uchun formatni tanlang — undan oldin hech narsa yechilmaydi.",
        "quote_line_sizes": "kirish {in_size} · chiqish taxminan {out_size}",
        "quote_free": "Bepul — butun ish {mb} MB dan oshmaydi.",
        "quote_cost": "Narxi: {price} ⚡",
        "quote_fixed": "Bu narx o'zgarmaydi — natija kattaroq chiqsa ham qimmatlashmaydi.",
        "quote_balance": "Balans: {balance} ⚡.",
        "btn_quote_go": "✅ O'girish · {price} ⚡",
        "btn_quote_free": "✅ O'girish",
        "btn_quote_back": "↩️ Boshqa format",
        "converted_file_caption": "Mana, fayl tayyor!",
        "converted_file_caption_free": "Mana, fayl tayyor! (bepul)",
        "conversion_expired": "Bu konvertatsiyaning vaqti o'tib ketdi — faylni qaytadan yuboring.",
        "convert_invoice_title": '{src} → {target} konvertatsiya',
        "convert_invoice_description": "{size_kb} KB hajmli faylni bir marta o'girish.",
        "convert_invoice_label": "{src}→{target} konvertatsiya",
        "topup_needed": "Bu {price} ⚡ turadi, balansda {balance} ⚡ bor.\n\nHisob yuborildi: {stars} ⭐ {credited} ⚡ qo'shadi; ortgani balansda qoladi. Voz kechish: /cancel",
        "credit_policy_note": "⚠️ ⚡ konvertatsiya BOSHLANGANDA yechiladi. Bot xatosi bo'lsa, qaytadi; konvertatsiya bekor qilinsa, QAYTMAYDI. Stars qaytarilmaydi.",
        "send_limit_note": "📤 Natija {mb} MB gacha bo'lishi mumkin. Kattaroq chiqsa, yuborilmaydi va ⚡ qaytadi.",
        "too_many_megapixels": "Bu rasm {mp} megapiksel — xavfsiz o'girish chegarasi {max} MP. Balansdan hech narsa yechilmadi.",
        "too_big_to_send_note": "📐 {formats} formatlari ko'rsatilmadi: {mp} MP rasmda ular bot yubora oladigan {limit} MB dan katta chiqadi. JPG, WEBP yoki AVIF esa yuborsa bo'ladigan hajmda bo'ladi.",
        "raw_too_big": "Bu raw rasm {mp} MP — {max} gacha o'girish mumkin. Hech narsa yechilmadi.",
        "raw_half_note": "⚠️ Bu raw rasm {mp} MP, shuning uchun yarim o'lchamda ({out} MP) o'giriladi.",
        "video_fit_hdr_note": "⚠️ Bu video {w}×{h} HDR, shuning uchun {fw}×{fh} da o'giriladi. Ranglar saqlanadi.",
        "video_fit_big_note": "⚠️ ESLATMA: bu video {w}×{h}. WEBM bu yerda {fw}×{fh} o'lchamda tayyorlanadi; MP4, MKV va MOV to'liq o'lchamda qoladi.",
        "video_fit_huge_note": "⚠️ Bu video {w}×{h}, shuning uchun {fw}×{fh} da o'giriladi.",
        "nothing_sendable": "Bu o'lchamdagi rasm istalgan formatda bot yubora oladigan {limit} MB dan katta chiqadi. Balansdan hech narsa yechilmadi.",
        "too_big_to_send_alert": 'Bu rasm shu formatda bot yubora oladigan {limit} MB dan katta chiqadi.',
        "keep_toggle_off": "📌 Faylni boshqa formatlar uchun saqlash: o'chirilgan",
        "keep_toggle_on": '📌 Faylni boshqa formatlar uchun saqlash: yoqilgan',
        "ocr_lang_toggle": "🔤 Matn tili: {name} (o'zgartirish uchun bosing)",
        "ocr_lang_set": "Endi matn tili: {name}.",
        "ocr_lang_eng": "inglizcha",
        "ocr_lang_rus": "ruscha",
        "ocr_lang_uzb": "o'zbekcha (lotin va kirill)",
        "ocr_too_many_pages_note": "⚠️ Ko'pi bilan {max} ta skanerlangan sahifadagi matn o'qiladi, bu PDF da esa ko'proq. TXT faqat undagi tayyor matnni beradi, Matnli PDF taklif qilinmaydi.",
        "target_ocrpdf": "Matnli PDF",
        "keep_explained_on": "Har bir konvertatsiyadan keyin fayl {minutes} daqiqa saqlanadi — uni boshqa formatlarga ham o'girish mumkin. Ertaroq o'chirish uchun: /cancel",
        "keep_explained_off": "Fayl o'girilishi bilanoq o'chiriladi.",
        "storage_full_user": "Bu yerda allaqachon {used} MB fayl kutmoqda (chegara {limit} MB). Konvertatsiya tugashini kuting yoki birini /cancel qiling, keyin qayta yuboring.",
        "storage_full_global": 'Hozir vaqtinchalik joy yetishmayapti — bir necha daqiqadan keyin qaytadan yuboring.',
        "cancel_item_job_running": "{size} MB li {src} faylini {target} ga o'girish — bajarilmoqda",
        "cancel_item_job_queued": "{size} MB li {src} faylini {target} ga o'girish — navbatda, hali hech narsa yechilmagan",
        "cancel_button_job": "⏹ {target} ga o'girish",
        "queue_full": "{count} ta konvertatsiya allaqachon navbatda yoki bajarilmoqda. Ulardan biri tugagach, yana yuboring.",
        "job_queued": '⏳ {src} → {target} navbatda, oldinda {ahead} ta. Boshlanmaguncha hech narsa yechilmaydi.',
        "job_starting": '⏳ {src} → {target}: boshlanmoqda…',
        "job_not_running": 'Bu konvertatsiya allaqachon tugagan.',
        "payment_kept_as_credit": "To'lov qabul qilindi — +{credited} ⚡, balans {balance} ⚡. Lekin faylning saqlanish muddati o'tib ketgani uchun u o'girilmadi: faylni qaytadan yuboring — narxi balansdan yechiladi.",
        "job_progress": "⏳ Konvertatsiya davom etmoqda — {elapsed} daqiqa o'tdi. Keyingi xabar {next} daqiqadan keyin; natija {last} daqiqa ichida.",
        "job_progress_last": "⏳ Konvertatsiya davom etmoqda — {elapsed} daqiqa o'tdi. {last} daqiqa ichida tugaydi yoki to'xtatilib, ⚡ qaytariladi.",
        "job_stop_button": "⏹ To'xtatish",
        "job_stop_button_queued": '✖ Navbatdan olib tashlash',
        "job_done": '✅ {src} → {target} tayyor.',
        "balance_left_line": "Balansda {balance} ⚡ qoldi.",
        "job_user_stopped": "⏹ To'xtatildi — boshlanishida yechilgan {price} ⚡ qaytarilmaydi.",
        "job_user_stopped_free": "⏹ To'xtatildi.",
        "job_removed_from_queue": '✖ Navbatdan olib tashlandi — hech narsa yechilmadi.',
        "job_no_credit": "Konvertatsiya boshlanmadi: narxi {price} ⚡, balansda esa {balance} ⚡. Hech narsa yechilmadi — balansni /recharge orqali to'ldiring.",
        "job_refunded_line": "{price} ⚡ balansga qaytib tushdi — hozir {balance} ⚡.",
        "job_reason_refused": "Faylni o'girib bo'lmadi: {detail}",
        "job_reason_timeout": "Konvertatsiya {minutes} daqiqalik vaqt chegarasidan oshib ketgani uchun to'xtatildi.",
        "job_reason_too_slow": "Bu taxminan {minutes} daqiqa olardi, {limit} chegarasidan ko'p, shuning uchun to'xtatildi. Qisqaroq klip yoki pastroq sifat sig'adi.",
        "job_reason_crash": "Konvertatsiya bot tomonidagi xatolik tufayli bajarilmadi. Qayta urinib ko'ring — faylni yana bir bor yuboring.",
        "job_reason_no_memory": "Buning uchun serverda yetarli xotira yo'q (4K va HDR videolarda bo'ladi). 1080p yoki pastroq versiyasi o'giriladi.",
        "job_reason_too_large": "{target} {mb} MB chiqdi, bot yubora oladigan {limit} MB dan ko'p. JPG, WEBP yoki AVIF ancha kichik bo'ladi.",
        "job_reason_send_failed": "Fayl o'girildi, lekin uni yuborib bo'lmadi. Qayta urinib ko'ring — faylni yana bir bor yuboring.",
        "job_reason_interrupted": 'Konvertatsiya vaqtida bot qayta ishga tushdi. Bir daqiqadan keyin faylni qaytadan yuboring.',
        "unknown_order": "Noma'lum buyurtma.",
        "unrecognized_message": "Buni o'girib bo'lmaydi — fayl yuboring yoki /formats ni ko'ring. Format nomini yozing (\"heic\") — u nimaga aylanishi aytiladi.",
        "unknown_command": "Bunday buyruq yo'q. Bot nimalar qila olishini bilish uchun /start yuboring.",
        # ---- /formats ----
        "category_document": "hujjat",
        "category_presentation": "taqdimot",
        "category_data": "ma'lumot",
        "category_subtitle": "subtitr",
        "category_archive": "arxiv",
        "formats_title": "📁 O'giriladigan formatlar",
        "formats_intro": "{sources} ta formatdan {targets} ta formatga. Fayl nimaga aylanishini ko'rish uchun uni yuboring yoki quyidan turkumni tanlang.",
        "formats_highlights": "Ko'pchilik bilmaydigan imkoniyatlar:\n• iPhone rasmi (HEIC) → JPG yoki PNG\n• Istalgan rasm — yoki butun albom — bitta PDF\n• PDF yoki EPUB → PNG, JPG yoki oddiy matn\n• PowerPoint: PPT ↔ PPTX ↔ PDF, PDF'ni tahrirlanadigan slaydlarga yoki slaydlarni rasmlarga\n• Word: DOC ↔ DOCX ↔ ODT ↔ PDF, yoki HTML va Markdown\n• Excel: XLS ↔ XLSX ↔ ODS, yoki CSV, JSON va PDF\n• PDF'dagi jadvallar → Excel varag'i (XLSX yoki XLS)\n• CSV, JSON yoki XML → XLSX jadval\n• Kamera raw (CR3, NEF, ARW, DNG…) → JPG, PNG yoki 16 bitli TIFF\n• Telefon ocha olmaydigan RAR yoki 7z → ZIP\n• Subtitrlar: SRT, VTT va ASS bir-biriga, yoki faqat matn",
        "formats_reads": "O'qiydi",
        "formats_writes": "Yozadi",
        "formats_category_title": "📁 {category} fayllari",
        "formats_lookup": ".{ext} — {category} fayli. Uni quyidagi formatlarga o'girish mumkin: {targets}",
        "formats_lookup_none": ".{ext} faylini o'qish mumkin, lekin bu serverda uni boshqa formatga o'girib bo'lmaydi.",
        "formats_lookup_unknown": '".{ext}" formati notanish — barcha formatlar: /formats',
        "btn_more_formats": "⋯ Yana formatlar",
        "btn_fewer_formats": "‹ Kamroq",
        "btn_what_formats": '📁 Qaysi formatlar bor?',
        "btn_formats_back": "‹ Barcha turkumlar",
        "convert_options_prompt_batch": "Qabul qilindi — {count} ta fayl, jami {size}. Qaysi formatga o'giray?\n\n{price_line}",
        "converted_file_caption_zip": "Mana — {items} ta fayl, zip ichida.",
        "converted_file_caption_pdf": "Mana — {items} ta rasm, har biri alohida sahifada.",
        "converted_file_caption_pages": "Mana — {items} ta sahifa, zip ichida.",
        "converted_docx_note": "Sarlavhalar, qalin matn va rasmlar bilan tahrirlanadigan matn. Sahifa ko'rinishi (ustunlar, jadvallar) saqlanmaydi.",
        "converted_layout_note": "Sarlavhalar, ajratishlar, ro'yxatlar va jadvallar saqlangan; sahifa ko'rinishi qayta joylangan.",
        "batch_mixed_formats": "Bu fayllar har xil formatda — ularni birma-bir yuboring. Bir nechta rasmni bitta PDF qilish mumkin.",
        "price_free": "Bepul",
        "price_not_supported": "qo'llab-quvvatlanmaydi",
        "price_cloud_api_note": '(Telegram botlar uchun 20 MB yuklab olish chegarasi)',
        "price_from": "{price} ⚡ dan: ko'pchilik rasm, qo'shiq va hujjatlar",
        "price_example": "{mb} MB video → MP4: {price} ⚡",
        "price_at_most": "eng katta fayl, {mb} MB: ko'pi bilan {price} ⚡",
        "price_quoted_first": "Aniq narx pul yechilishidan oldin ko'rsatiladi — aynan shu narx yechiladi.",
    },
    "ru": {
        "animation_too_long_note": "🎞 {formats} не предлагаются: видео длиннее {seconds} секунд. Обрежьте его или выберите видеоформат.",
        "animation_too_long_alert": "Это видео длиннее {seconds} секунд — слишком длинное для анимации. Ничего не списано.",
        "animation_no_picture_note": "🎞 {formats} не предлагаются: в файле только звук, изображения нет.",
        "animation_no_picture_alert": "В этом файле только звук, изображения нет — анимация из него не получится. Ничего не списано.",
        "animation_length_unknown_note": "🎞 Длину этого видео определить не удалось, поэтому {formats} охватят не больше первых {seconds} секунд.",
        "animation_too_many_frames": "В этой анимации {frames} кадров, а преобразовать можно не больше {max}. Ничего не списано. Попробуйте покороче.",
        "transfer_waiting": "⏳ Сейчас переносится другой большой файл. Этот начнётся сразу после.",
        "flood_wait": "Слишком быстро — подождите около {seconds} с и продолжайте.",
        "sibling_blurb": "Тоже часть этой семьи ботов, смотрите ниже \U0001f447",
        "donation_nudge": "⚡ Часто конвертируете большие файлы? /recharge пополнит MumuCredits заранее, а любая сумма навсегда открывает более высокое качество в {download}.",
        "donate_unknown_currency": 'Неизвестная валюта "{currency}" — попробуйте xtr или usd.',
        "donate_currency_not_configured": 'Оплата в {currency} на этом боте пока не настроена — используйте Stars.',
        "donate_invalid_amount": 'Это некорректная сумма — попробуйте, например, /recharge 500.',
        "donate_prompt": "Пополнение MumuCredits: выберите сумму или «Другое», чтобы ввести свою.\n\nЛюбое пожертвование навсегда открывает* более высокое качество и большие файлы в {download}.\n\n{credit}\n\n*Большие файлы и более высокое качество станут доступны, но за них всё равно могут попросить MumuCredits",
        "donate_prompt_premium": "Пополнение MumuCredits: выберите сумму или «Другое», чтобы ввести свою.\n\nУ этого аккаунта уже премиум: более высокое качество и большие файлы в {download} открыты* навсегда.\n\n{credit}\n\n*Большие файлы и более высокое качество станут доступны, но за них всё равно могут попросить MumuCredits",
        "donate_custom_button": "✏️ Другое {symbol}",
        "donate_too_many_stars": 'Это очень много звёзд! Пусть будет меньше {max} ⭐ за одно пополнение.',
        "donate_out_of_range": "Пожертвования в {currency} должны быть в диапазоне от {lo} до {hi} {symbol}.",
        "donate_invoice_title": 'Пополнение ⚡MumuCredits',
        "donate_invoice_description": "Добавляет {credited} ⚡MumuCredits на баланс.",
        "donate_invoice_label": 'Пополнение ⚡MumuCredits',
        "donate_invoice_description_fiat": 'Разовое добровольное пожертвование на хостинг. Спасибо!',
        "donate_prompt_credit": "Каждая пожертвованная звезда превращается в MumuCredits. Следующие {left} звёзд дают в {mult} раза больше обычного: по {each} MumuCredits за звезду, как бонус.",
        "donate_prompt_credit_first": "Каждая пожертвованная звезда превращается в MumuCredits. Первые {left} звёзд дают в {mult} раза больше обычного: по {each} MumuCredits за звезду, как бонус.",
        "donate_prompt_credit_base": "Каждая пожертвованная звезда превращается в {rate} MumuCredits.",
        "donate_invoice_error": "⚠️ Telegram не смог создать этот счёт: {error}",
        "stars_unit": "Stars (звёзды)",
        "donate_custom_ask": "На сколько {unit} пополнить? Ответьте числом.",
        "donate_invalid_amount_retry": 'Это некорректная сумма — отправьте /recharge, чтобы попробовать снова.',
        "donate_thanks": "🙏 Спасибо за {amount} ⭐ — это по-настоящему ценно!",
        "topup_thanks": "⚡ Баланс пополнен — {stars} ⭐ получено. Спасибо!\n\nНачислено на баланс: +{total} ⚡\nБаланс теперь: {balance} ⚡",
        "topup_thanks_bonus": "Из них {bonus} ⚡ — бонус за первые звёзды.",
        "credit_cannot_be_withdrawn": "⚡MumuCredits оплачивают конвертации в ConvertBot и большие загрузки в DownloaderBot. Купленные не сгорают никогда; их НЕЛЬЗЯ вывести или обменять обратно на Stars. Проблема с оплатой? /paysupport",
        "topup_refunded": "⚠️ Платёж на {stars} ⭐ прошёл, но MumuCredits не дошли до баланса, поэтому {stars} ⭐ вернули. Попробуйте снова через несколько минут.",
        "topup_failed": "⚠️ Платёж на {stars} ⭐ прошёл, но MumuCredits не дошли до баланса. Ничего не потеряно — он будет добавлен вручную. Уточнить: /paysupport",
        "paysupport_text": "💳 Помощь с оплатой\n\nПлатежи окончательны: Stars НЕ возвращаются, MumuCredits НЕЛЬЗЯ вывести или обменять обратно на Stars. Возвращается только платёж, который не удалось превратить в MumuCredits, — автоматически и полностью.\n\nДеньги списаны, а MumuCredits нет, или списали дважды? Напишите на {contact}: дата, сумма и Telegram ID, {user_id}. Всё будет исправлено в MumuCredits.\n\n/balance показывает платежи.",
        "report_button": "🐞 Отправить подробности",
        "problem_logged_note": "Анонимный технический отчёт сохранён.",
        "problem_logged_note_optin": "Анонимный технический отчёт сохранён. По желанию можно отправить подробности.",
        "report_disclaimer": "📨 Отправить подробности к инциденту {incident}?\n\nУже сохранено, без личных данных: бот, код {code}, время, версия.\n\n«Отправить» добавит:\n• Telegram ID\n• @username, если есть\n• язык\n• личный чат или группа\n\nСообщения и файлы — никогда. Стирается через 30 дней или сразу через /deletemydata.",
        "report_send": "📨 Отправить",
        "report_cancel": '✖️ Отмена',
        "report_sent": "✅ Спасибо — добавлено к инциденту {incident}.",
        "report_already": "Данные уже есть в инциденте {incident}.",
        "report_cancelled": "Отменено — ничего не отправлено.",
        "report_failed": '⚠️ Сейчас не удалось отправить сообщение. Попробуйте позже.',
        "report_invalid": 'Эта кнопка больше не работает.',
        "crash_notice": "⚠️ Что-то пошло не так на стороне бота, поэтому это не сделано. Попробуйте ещё раз.",
        "file_too_big_notice": "⚠️ Не сделано: файл больше 20 МБ, а Telegram не даёт ботам получать файлы крупнее. Можно прислать файл поменьше.",
        "sandbox_notice": "🧪 Тестовый режим — настоящие Stars не списывались.",
        "balance_header": "⚡ Баланс: {balance}",
        "balance_totals": "Всего оплачено {paid} ⭐ · начислено {credited} ⚡ · потрачено {spent} ⚡",
        "balance_rate": 'Следующие {left} ⭐ дают по {each} ⚡ ({mult}×).',
        "balance_rate_base": '1 ⭐ даёт {rate} ⚡.',
        "balance_bonus_line": "Из них {bonus} ⚡ — подарок, и {soon} ⚡ из него сгорят {date}, если их не потратить.",
        "premium_line": "👑 Премиум-пользователь, навсегда: более высокое качество, более длинные видео и большие лимиты в {download}.",
        "balance_recent": "Последние операции:",
        "balance_empty_hint": '/recharge пополнит MumuCredits в любой момент.',
        "bot_short_description": (
            "Конвертирует картинки, raw-фото, видео, аудио, документы, презентации, таблицы, субтитры и архивы — около 100 форматов."
        ),
        "bot_description": "Пришлите файл и выберите, во что его превратить. Картинки, raw-фото, видео, аудио, документы, презентации, таблицы, субтитры и архивы — около 100 форматов на вход, 60 на выход.\n\nHEIC с iPhone становится JPG. Набор картинок — одним PDF. PDF — картинками или текстом. Весь список — /formats\n\nВсё меньше 3 МБ — бесплатно. Дороже — цена по размеру файла в ⚡MumuCredits, купленном за Stars, и видна до выбора. Сбой по вине бота — MumuCredits вернутся.\n\nАнглийский, узбекский и русский. /privacy — что хранится.",
        # ---- shared policy keys (/privacy, /terms, /deletemydata) ----
        "privacy_heading": "🔒 Конфиденциальность",
        "privacy_kept_heading": "Что бот хранит:",
        "privacy_stored": "• Telegram ID и язык\n• присланный файл: удаляется после конвертации или хранится до 15 минут после каждой, если включено «сохранить файл»; остатки после сбоев убираются автоматически\n• баланс MumuCredits и каждое пополнение, списание и возврат: сумма, за что и ID платежа в Telegram для оплаченного\n• время каждого использования бота — чтобы считать пользователей\n• дневное число нажатий кнопок по всему боту, не по людям\n• дневное число конвертаций по форматам и наибольшее у одного аккаунта, по всему боту, без указания чей\n• то, что бот сейчас делает в чате, пока это не закончится",
        "privacy_problems_heading": "Когда что-то ломается:",
        "privacy_problems": "Каждая ошибка записывается без чьих-либо данных: код, номер инцидента, время и версия бота.\n\nПод сбоем, неудавшимся /deletemydata или /feedback, или ошибкой, которая повторяется в одном чате снова и снова, «Отправить подробности» прикрепляет к этому инциденту Telegram ID, @username, язык и тип чата (личный или группа) — только после нажатия «Отправить». Сообщения и файлы — никогда. Это стирается через 30 дней или сразу через /deletemydata. Записи об ошибках удаляются через 180 дней.",
        "privacy_seen_by_heading": "Кто ещё это видит:",
        "privacy_seen_by": (
            "• Telegram, через который идут все сообщения\n• хостинг-провайдер и база данных бота"
        ),
        "privacy_others": (
            "• больше никто — файлы конвертируются на сервере бота и не передаются внешним сервисам"
        ),
        "privacy_kept_for_heading": "Сколько это хранится:",
        "privacy_kept_for": "Настройки хранятся до удаления или до прекращения пользования ботом. Время использования удаляется примерно через три месяца, дневные счётчики сделанного (в них нет ничего о том, кто) — через 400 дней. Платёжные записи и баланс MumuCredits хранятся дольше — на случай споров об оплате. Резервные копии базы хранятся только на случай аварии, и копия старше 30 дней никогда не используется. После /deletemydata отметка с ID хранится 30 дней, чтобы при восстановлении из копии данные снова были удалены.\n\nНичего не продаётся, не используется для рекламы и не передаётся никому, кроме названных выше.",
        "privacy_your_choices": (
            "Возможности:\n/deletemydata — удалить всё, что бот хранит об этом аккаунте\n/terms — правила\n\nБлокировка бота ничего не удаляет, поэтому сначала отправьте /deletemydata."
        ),
        "terms_heading": "📜 Условия",
        "terms_use": (
            "Пользуйтесь ботом в рамках закона и правил Telegram. За травлю или обход ограничений бота аккаунт блокируется."
        ),
        "terms_specific": "Файлы: конвертируйте только то, на что у отправителя есть права. До 3 МБ бесплатно; дороже — цена в ⚡ видна до выбора формата. ⚡ списывается при СТАРТЕ конвертации: возвращается, если сбой у бота, и НЕ возвращается при отмене.",
        "terms_money": "Деньги: /recharge покупает ⚡MumuCredits: 2 ⚡ за ⭐, или 6 за первые 50 Stars. Купленные не сгорают, подаренные — сгорают. Любая оплата, один раз, также навсегда делает премиум-пользователем: более высокое качество, более длинные видео и большие лимиты в DownloaderBot (к Telegram Premium это не относится). Платежи окончательны: Stars НЕ возвращаются, MumuCredits НЕЛЬЗЯ вывести — кроме платежа, который не удалось превратить в MumuCredits, он возвращается автоматически. Платежи проводит Telegram; бот не видит номер карты. Проблемы: /paysupport",
        "terms_no_warranty": (
            "Без гарантий: бота бесплатно ведёт один человек, он может тормозить, ошибаться или отключиться без предупреждения. Храните копии важного у себя."
        ),
        "policy_full_text": "Полный текст: {url}",
        "policy_contact": "Вопросы, жалобы или запрос по данным: {contact}",
        "delete_data_confirm": "⚠️ Будет стёрто всё, что бот хранит об этом аккаунте. Отменить будет нельзя.",
        "delete_data_consequences": "Удалятся язык, напоминание о пополнении и записи об использовании. Файлов это не касается: они удалены после конвертации.\n\nПлатёжные записи останутся без username — на случай споров об оплате. баланс MumuCredits тоже останется (/balance).",
        "delete_data_button_yes": "🗑 Стереть",
        "delete_data_button_no": "↩️ Оставить данные",
        "delete_data_kept": "Ничего не стёрто.",
        "delete_data_done": (
            "🗑 Готово — удалено записей: {rows}. Отправьте /start, когда захотите начать заново."
        ),
        "delete_data_failed": (
            "Не удалось удалить — что-то пошло не так на стороне бота. Попробуйте через несколько минут."
        ),
        "language_set_confirmation": "✅ Язык изменён на русский.",
        "cancel_header": "\u274c \u041e\u0442\u043c\u0435\u043d\u0435\u043d\u043e:",
        "cancel_nothing": "Отменять нечего.",
        "cancel_ask": "Что остановить? Сейчас ожидается:",
        "cancel_kept": "Хорошо — ничего не отменено.",
        "cancel_reply_box_freed": "Поле ответа снова свободно.",
        "cancel_button_all": "❌ Всё",
        "cancel_button_none": "↩️ Ничего, продолжить",
        "cancel_button_donation": '💸 Сумма пополнения',
        "cancel_item_donation": "запрошенная сумма пополнения",
        "cancel_item_stale_prompt": "старый вопрос без ответа",
        "feedback_ask": (
            "💬 Сообщение для оператора этих ботов: ответьте на это сообщение.\n\nОно уходит без имени, поэтому ответа не будет. Остановить: /cancel"
        ),
        "feedback_placeholder": "Отзыв",
        "feedback_text_only": "Отправьте текст в ответ на это сообщение или /cancel.",
        "feedback_thanks": "✅ Спасибо — отправлено анонимно.",
        "feedback_limit": "Сегодня уже {per_day} — это дневной предел. Спасибо — напишите завтра.",
        "feedback_failed": "Не отправлено — что-то пошло не так на стороне бота. Попробуйте позже.",
        "cancel_button_feedback": "💬 Отзыв",
        "cancel_item_feedback": "запрошенный отзыв",
        "help_brief": (
            "Как это устроено:\n\n• Пришлите файл и выберите, во что его превратить. Все форматы: /formats\n• 📝 Текст с фото или скана PDF: отправьте файл и выберите TXT или PDF с текстом.\n• Цена в ⚡MumuCredits видна до списания. /recharge — пополнить; /balance — сколько осталось.\n• Идеи или проблемы: /feedback\n\nОсновные команды: /convert · /formats · /balance · /recharge · /cancel\nВсе команды и цены: полное руководство, ниже или /fullhelp.\n\n"
        ),
        "help_full_button": "📖 Полное руководство",
        "help_brief_button": "↩️ Кратко",
        "help_page_everything": "Полное руководство: /fullhelp",
        "help_page_gone": "Этой страницы справки больше нет. Отправьте /help.",
        "price_free_upto": "0–{mb} МБ: ",
        "price_over": "больше {mb} МБ: ",
        "helppage_convert": (
            "🔄 /convert — перевести файл в другой формат\n\n1. Пришлите файл — или сначала /convert, потом файл. До {max_mb} МБ.\n2. Появится список форматов, в которые его можно перевести. Нажмите нужный; «⋯ Ещё форматы» покажет остальные.\n3. Бесплатная конвертация начинается сразу. Иначе сначала показывается цена, и запустит конвертацию только «✅ Конвертировать» — до этого ничего не списывается.\n\nЦена в ⚡MumuCredits:\n{pricing}\n\n• Бесплатно: присланный файл и готовый вместе меньше {free_mb} МБ.\n• ⚡ списывается, когда конвертация начинается, а не пока она ждёт очереди. Если бот её не выполнит (файл отклонён, не хватило времени или результат не удалось отправить), ⚡ вернётся на баланс. При отмене конвертации — не вернётся.\n• На экране с ценой сказано, каким большим может быть результат. Если он получится больше, его не отправят, а ⚡ вернётся.\n• На альбом картинок — одно меню на все (до {batch} файлов). PDF кладёт по картинке на страницу; остальные форматы приходят ZIP-архивом.\n• 📝 Текст с фото или скана PDF: выберите TXT (только текст) или «PDF с текстом» (те же страницы, текст можно выделять и искать). Для картинки оба варианта — в «⋯ Ещё форматы». PDF с текстом делается максимум из {ocr_pages} отсканированных страниц. «🔤 Язык текста» переключает английский, русский и узбекский. Распознавание бесплатно, если страниц не больше {ocr_free_pages} и файлы меньше {free_mb} МБ.\n• «📌 Хранить файл для других форматов» хранит файл {minutes} мин после каждой конвертации — его можно перевести ещё раз, не присылая заново. Сначала выключено: файл удаляется сразу.\n• Меню форматов ждёт выбора {minutes} мин.\n\nПример: пришлите otchet.docx и нажмите PDF. Небольшой документ переведётся сразу и бесплатно. Для большего сначала будет цена — от {least} ⚡ — и запустит его «✅ Конвертировать»."
        ),
        "helppage_recharge": (
            "⭐ /recharge — пополнить ⚡MumuCredits\n\nКонвертации оплачиваются ⚡MumuCredits, а ⚡ покупается за Telegram Stars (⭐).\n1. Отправьте /recharge и нажмите сумму ({options} ⭐) или «✏️ Другое ⭐». Или сразу: /recharge 200.\n2. Telegram попросит оплатить. ⚡ появится на балансе, как только придёт оплата.\n\nСколько ⚡ даёт одна ⭐, зависит от того, сколько Stars заплачено всего, за всё время, в любом из ботов Mumu:\n{ladder}\n{bonus_rule}\n• Сначала тратятся подаренные MumuCredits, начиная с тех, что сгорают раньше. /balance покажет, сколько их и когда они сгорают.\n• Платежи окончательны: Stars не возвращаются, а MumuCredits нельзя вывести или обратно превратить в Stars.\n• /donate — та же команда.\n\n{example}"
        ),
        "helppage_recharge_step_first": "  • первые {stars} ⭐: по {each} ⚡{split}",
        "helppage_recharge_step_next": "  • следующие {stars} ⭐: по {each} ⚡{split}",
        "helppage_recharge_step_after": "  • дальше: по {rate} ⚡",
        "helppage_recharge_flat": "  • {rate} ⚡ за каждую ⭐",
        "helppage_recharge_bonus_part": " ({rate} + {bonus} бонус)",
        "helppage_recharge_bonus_rule": "Купленные MumuCredits не сгорают никогда, вместе с бонусом. Сгорают только подаренные.",
        "helppage_recharge_example": "Пример: первая оплата {stars} ⭐ даёт {total} ⚡: {base} ⚡ и ещё {bonus} ⚡ бонусом.",
        "helppage_recharge_example_flat": "Пример: {stars} ⭐ дают {total} ⚡.",
        "helppage_balance": (
            "⚡ /balance — MumuCredits и куда они ушли\n\n/balance показывает:\n• баланс и итоги: сколько Stars заплачено, сколько ⚡ они дали, сколько ⚡ потрачено;\n• сколько из баланса — подарок, сколько из него сгорает первым и в какой день;\n• сколько ⚡ дадут следующие Stars;\n• последние {rows} операций, у каждой дата и одно слово:\n  topup — ⚡ за оплаченные Stars\n  bonus — дополнительные ⚡ от пополнения; не сгорают\n  grant — выданные ⚡: подарок (сгорает в конце указанного в нём дня) или MumuCredits от оператора ботов (не сгорают)\n  spend — конвертация\n  returned — ⚡ конвертации вернулись, потому что бот её не выполнил\n  adjustment — исправление от оператора ботов\n  expired — подарок, сгоревший неиспользованным\n• Подарок тратится раньше остального, начиная с того, что сгорает раньше.\n• Кошелёк один: баланс одинаковый во всех ботах Mumu.\n\n{example}"
        ),
        "helppage_balance_example": "Пример: первая оплата {stars} ⭐ видна как «+{base} ⚡ topup» и «+{bonus} ⚡ bonus».",
        "helppage_balance_example_one": "Пример: первая оплата {stars} ⭐ видна как «+{total} ⚡ topup».",
        "privacy_feedback_heading": "После /feedback:",
        "privacy_feedback": (
            "Оно приходит оператору с названием бота и выбранным языком — без имени, username и ID. Ответить на него нельзя. Копия хранится 30 дней."
        ),
        "cancel_item_conversion": "файл .{ext}, ожидающий конвертации",
        "cancel_button_conversion": "🔄 Файл, ждущий конвертации",
        "start_greeting": "Здравствуйте! Пришлите файл — он будет преобразован в другой формат.\n\n",
        "help_text": "Пришлите файл — он будет преобразован в другой формат.\n\nКоманды:\n/convert - начать конвертацию (или просто отправьте файл)\n/formats - все форматы для чтения и записи\n/balance (или /mystars) - ⚡MumuCredits и на что он потрачен\n/recharge (или /donate) - пополнить ⚡MumuCredits\n/cancel - остановить текущее действие\n/feedback - написать оператору ботов (анонимно)\n/paysupport - проблема с оплатой\n/en, /uz, /rus - сменить язык (или /language)\n/privacy - что хранится\n/terms - для чего можно использовать бота\n/deletemydata - удалить все сохранённые данные\n/start - начать сначала\n/fullhelp - это руководство (/help - краткое)\n\nЦена в ⚡MumuCredits:\n{pricing}\n\n⚠️ Платежи окончательны — Stars НЕ возвращаются, ⚡MumuCredits НЕЛЬЗЯ вывести. ⚡ списывается при СТАРТЕ конвертации и возвращается, только если сбой по вине бота.\n\n",
        "convert_start_prompt": (
            "Пришлите файл до {max_mb} МБ. Несколько картинок можно собрать в один PDF. Все форматы: /formats\n\nЦена в ⚡MumuCredits:\n{pricing}\n\nОстановить: /cancel"
        ),
        "cancelled": "Отменено.",
        "btn_cancel_conversion": "✖️ Отмена",
        "unknown_extension": (
            "Не понял формат файла — отправьте его документом с расширением (например, photo.png)."
        ),
        "file_too_large_download": "Этот файл больше {max_mb} МБ — боты Telegram не могут скачать ничего крупнее, увы.",
        "file_too_large_in_group": "Файлы больше {limit} МБ принимаются только в личном чате с ботом. Пришлите этот файл туда — там можно до {max_mb} МБ.",
        "big_download_unavailable": "Не скачано: файлы больше {limit} МБ сейчас не принимаются. Попробуйте через несколько минут или пришлите файл меньше {limit} МБ.",
        "card_downloading": "📥 Файл скачивается…",
        "card_download_sizes": "{done} из {total}",
        "card_converting": "Конвертирую…",
        "card_sending": "Отправляю результат…",
        "card_elapsed": "прошло {elapsed}",
        "card_left": "осталось около {left}",
        "card_paid": "Списано {price} ⚡, на балансе {balance} ⚡.",
        "card_free": "Бесплатная конвертация.",
        "download_too_slow": "он всё ещё не пришёл целиком через {minutes} мин.",
        "download_stalled": "он перестал приходить: {seconds} сек. не пришло ни байта",
        "restarting_send_again": "🔄 Бот обновляется — отправьте это снова через несколько секунд.",
        "gift_granted": "🎁 У Mumu-ботов уже больше 100 пользователей — спасибо! Начислено {amount} бесплатных ⚡MumuCredits до {date}: это около {conversions} платных конвертаций в {convert} или больших загрузок в {download}. /balance",
        "credit_updated": "🎁 Баланс обновлён: было {before} ⚡, стало {after} ⚡!",
        "gift_claimed": "🎁 Подарок: {amount} бесплатных ⚡MumuCredits — у Mumu-ботов больше {users} пользователей, спасибо!\nДействует до {date} (UTC): около {conversions} платных конвертаций в {convert} или больших загрузок в {download}.\n/balance",
        "gift_offer": "🎁 У Mumu-ботов больше {users} пользователей: всем по {amount} бесплатных ⚡MumuCredits, один раз.\nПолучите его до {claim_by} (UTC) кнопкой ниже или командой /gift. Потратить его можно до {spend_by}.",
        "gift_claim_button": "🎁 Получить {amount} ⚡",
        "gift_already_had": "🎁 Этот подарок уже получен: один на человека. /balance",
        "gift_not_open": "🎁 Сейчас подарка нет.",
        "download_failed": "Не удалось скачать этот файл: {error}\n\nОбычно это случайный сбой по дороге — пришлите файл ещё раз.",
        "unsupported_format": "«.{ext}» — неподдерживаемый формат. Поддерживаемые: /formats",
        "not_for_this_file": "Для этого файла такой вариант недоступен (альбом или PDF без отсканированных страниц).",
        "file_too_large_convert": 'Этот файл весит {size} МБ, что больше лимита в {max_mb} МБ — конвертировать его нельзя.',
        "no_target_formats": "Для этого файла нет доступного другого формата.",
        "category_image": "изображение",
        "category_video": "видео",
        "category_audio": "аудио",
        "convert_options_prompt": "Принято — файл {category} на {size}. Во что конвертировать:\n\n{price_line}",
        "price_after_format": "Выберите формат, чтобы увидеть цену — до этого ничего не списывается.",
        "quote_line_sizes": "на входе {in_size} · на выходе примерно {out_size}",
        "quote_free": "Бесплатно — вся работа укладывается в {mb} МБ.",
        "quote_cost": "Стоимость: {price} ⚡",
        "quote_fixed": "Цена зафиксирована — больший результат не стоит дороже.",
        "quote_balance": "Баланс: {balance} ⚡.",
        "btn_quote_go": "✅ Конвертировать · {price} ⚡",
        "btn_quote_free": "✅ Конвертировать",
        "btn_quote_back": "↩️ Другой формат",
        "converted_file_caption": "Готово — файл сконвертирован!",
        "converted_file_caption_free": "Готово — файл сконвертирован! (бесплатно)",
        "conversion_expired": "Срок этой сессии конвертации истёк — отправьте файл заново.",
        "convert_invoice_title": "Конвертировать {src} в {target}",
        "convert_invoice_description": "Разовая конвертация файла на {size_kb} КБ.",
        "convert_invoice_label": "{src}→{target} конвертация",
        "topup_needed": "Это стоит {price} ⚡, а на балансе {balance} ⚡.\n\nСчёт отправлен: {stars} ⭐ добавят {credited} ⚡; остаток останется на балансе. Отказаться: /cancel",
        "credit_policy_note": "⚠️ ⚡ списывается, когда конвертация НАЧИНАЕТСЯ. При сбое бота он вернётся; при отмене конвертации — НЕ вернётся. Stars не возвращаются.",
        "send_limit_note": "📤 Результат может быть до {mb} МБ. Если больше — он не отправляется, и ⚡ возвращается.",
        "too_many_megapixels": "В этой картинке {mp} мегапикселей — больше {max} МП, которые можно безопасно конвертировать. Ничего не списано.",
        "too_big_to_send_note": '📐 {formats} не предлагаются: при {mp} МП они выйдут больше {limit} МБ, которые бот может отправить. JPG, WEBP или AVIF поместятся.',
        "raw_too_big": "Это raw-фото на {mp} МП — конвертировать можно до {max}. Ничего не списано.",
        "raw_half_note": "⚠️ Это raw-фото на {mp} МП, поэтому оно конвертируется в половинном размере ({out} МП).",
        "video_fit_hdr_note": "⚠️ Это видео {w}×{h} HDR, поэтому оно конвертируется в {fw}×{fh}. Цвета сохраняются.",
        "video_fit_big_note": "⚠️ ВАЖНО: это видео {w}×{h}. WEBM здесь делается в {fw}×{fh}; MP4, MKV и MOV остаются в полном размере.",
        "video_fit_huge_note": "⚠️ Это видео {w}×{h}, поэтому оно конвертируется в {fw}×{fh}.",
        "nothing_sendable": "Любой из доступных форматов для картинки такого размера выйдет больше {limit} МБ, которые бот может отправить. Ничего не списано.",
        "too_big_to_send_alert": 'Этот формат для такой картинки выйдет больше {limit} МБ, которые бот может отправить.',
        "keep_toggle_off": '📌 Хранить файл для других форматов: выкл',
        "keep_toggle_on": '📌 Хранить файл для других форматов: вкл',
        "ocr_lang_toggle": "🔤 Язык текста: {name} (нажмите, чтобы сменить)",
        "ocr_lang_set": "Теперь язык текста: {name}.",
        "ocr_lang_eng": "английский",
        "ocr_lang_rus": "русский",
        "ocr_lang_uzb": "узбекский (латиница и кириллица)",
        "ocr_too_many_pages_note": "⚠️ Текст распознаётся максимум на {max} сканированных страницах, а в этом PDF их больше. TXT даст только уже имеющийся в нём текст, а PDF с текстом не предлагается.",
        "target_ocrpdf": "PDF с текстом",
        "keep_explained_on": "После каждой конвертации файл хранится {minutes} минут, чтобы его можно было конвертировать и в другие форматы. /cancel удалит его раньше.",
        "keep_explained_off": 'Файл удалится сразу после конвертации.',
        "storage_full_user": "Здесь уже {used} МБ файлов (лимит {limit} МБ). Дождитесь окончания конвертации или отмените одну через /cancel, потом отправьте снова.",
        "storage_full_global": 'Сейчас не хватает временного места — пришлите это снова через пару минут.',
        "cancel_item_job_running": 'конвертацию {size} МБ {src} в {target} — идёт',
        "cancel_item_job_queued": 'конвертацию {size} МБ {src} в {target} — в очереди, пока ничего не списано',
        "cancel_button_job": '⏹ Конвертация в {target}',
        "queue_full": "Уже {count} конвертаций в очереди или в работе. Пришлите ещё, когда какие-то закончатся.",
        "job_queued": '⏳ {src} → {target} в очереди, перед ней {ahead}. Ничего не списывается, пока она не начнётся.',
        "job_starting": '⏳ {src} → {target}: начинаю…',
        "job_not_running": 'Эта конвертация уже закончилась.',
        "payment_kept_as_credit": 'Оплата получена — +{credited} ⚡, на балансе {balance} ⚡. Файл уже устарел, поэтому ничего не конвертировано; пришлите его снова — оплата пойдёт с баланса.',
        "job_progress": "⏳ Конвертация ещё идёт — прошло {elapsed} мин. Следующее сообщение через {next} мин.; результат — в пределах {last} мин.",
        "job_progress_last": "⏳ Конвертация ещё идёт — прошло {elapsed} мин. В пределах {last} мин. она завершится или будет остановлена с возвратом ⚡.",
        "job_stop_button": '⏹ Остановить',
        "job_stop_button_queued": '✖ Убрать из очереди',
        "job_done": '✅ {src} → {target} готово.',
        "balance_left_line": 'На балансе осталось {balance} ⚡.',
        "job_user_stopped": '⏹ Остановлено — списанные при старте {price} ⚡ остаются потраченными.',
        "job_user_stopped_free": '⏹ Остановлено.',
        "job_removed_from_queue": '✖ Убрано из очереди — ничего не списано.',
        "job_no_credit": 'Конвертация не началась: она стоит {price} ⚡, а на балансе {balance} ⚡. Ничего не списано — /recharge пополнит баланс.',
        "job_refunded_line": '{price} ⚡ вернулись на баланс — теперь {balance} ⚡.',
        "job_reason_refused": 'Не получилось конвертировать этот файл: {detail}',
        "job_reason_timeout": "Конвертация не уложилась в {minutes} мин. и была остановлена.",
        "job_reason_too_slow": "Это заняло бы около {minutes} минут, больше лимита {limit}, поэтому конвертация остановлена. Клип покороче или пониже разрешением подойдёт.",
        "job_reason_crash": "Конвертация сломалась на стороне бота. Можно попробовать ещё раз — пришлите файл снова.",
        "job_reason_no_memory": "Для этого не хватает памяти сервера (бывает с 4K и HDR-видео). Версия в 1080p или ниже сконвертируется.",
        "job_reason_too_large": "{target} получился на {mb} МБ — больше {limit} МБ, которые бот может отправить. JPG, WEBP или AVIF гораздо меньше.",
        "job_reason_send_failed": "Файл сконвертирован, но отправить его не вышло. Можно попробовать ещё раз — пришлите файл снова.",
        "job_reason_interrupted": "Бот перезапустился посреди конвертации. Пришлите файл снова через минуту.",
        "unknown_order": "Неизвестный заказ.",
        "unrecognized_message": (
            "Это не конвертируется — пришлите файл или загляните в /formats. Назовите формат («heic»), чтобы узнать, во что он превращается."
        ),
        "unknown_command": "Такой команды нет. Отправьте /start, чтобы увидеть, что умеет бот.",
        # ---- /formats ----
        "category_document": "документ",
        "category_presentation": "презентация",
        "category_data": "данные",
        "category_subtitle": "субтитры",
        "category_archive": "архив",
        "formats_title": "📁 Поддерживаемые форматы",
        "formats_intro": (
            "{sources} форматов на вход, {targets} на выход. Пришлите файл, чтобы увидеть, во что его можно превратить, или выберите категорию ниже."
        ),
        "formats_highlights": (
            "Из менее очевидного:\n• Фото с iPhone (HEIC) → JPG или PNG\n• Любая картинка — или целый альбом сразу — в один PDF\n• PDF или EPUB → PNG, JPG или обычный текст\n• PowerPoint: PPT ↔ PPTX ↔ PDF, PDF — в редактируемые слайды, слайды — в картинки\n• Word: DOC ↔ DOCX ↔ ODT ↔ PDF, или HTML и Markdown\n• Excel: XLS ↔ XLSX ↔ ODS, или CSV, JSON и PDF\n• Таблицы из PDF → лист Excel (XLSX или XLS)\n• CSV, JSON или XML → таблица XLSX\n• Субтитры: SRT, VTT и ASS между собой или просто их текст"
        ),
        "formats_reads": "Читает",
        "formats_writes": "Пишет",
        "formats_category_title": "📁 Файлы: {category}",
        "formats_lookup": ".{ext} — это файл категории «{category}». Его можно преобразовать в: {targets}",
        "formats_lookup_none": (
            ".{ext} читается, но на этом сервере его не во что превратить."
        ),
        "formats_lookup_unknown": (
            "Формат «.{ext}» неизвестен — /formats покажет все известные."
        ),
        "btn_more_formats": "⋯ Ещё форматы",
        "btn_fewer_formats": "‹ Меньше",
        "btn_what_formats": "📁 Какие форматы?",
        "btn_formats_back": "‹ Все категории",
        "convert_options_prompt_batch": (
            "Принято — {count} файлов, всего {size}. Во что конвертировать:"
            "\n\n{price_line}"
        ),
        "converted_file_caption_zip": "Готово — {items} файлов, в zip-архиве.",
        "converted_file_caption_pdf": "Готово — {items} картинок, по одной на страницу.",
        "converted_file_caption_pages": "Готово — {items} страниц, в zip-архиве.",
        "converted_docx_note": (
            "Редактируемый текст с заголовками, жирным шрифтом и картинками. Вёрстка страниц (колонки, таблицы) не сохраняется."
        ),
        "converted_layout_note": (
            "Заголовки, выделения, списки и таблицы сохранены; вёрстка перестроена."
        ),
        "batch_mixed_formats": (
            "Эти файлы в разных форматах — отправляйте их по одному. Несколько картинок можно собрать в один PDF."
        ),
        "price_free": "Бесплатно",
        "price_not_supported": "не поддерживается",
        "price_cloud_api_note": "(ограничение облачного Bot API в 20 МБ на скачивание)",
        "price_from": "от {price} ⚡: большинство картинок, песен и документов",
        "price_example": "видео {mb} МБ в MP4: {price} ⚡",
        "price_at_most": "самый большой файл, {mb} МБ: не больше {price} ⚡",
        "price_quoted_first": "Точная цена видна до того, как что-то спишется, — и списывается именно она.",
    },
}


# Every problem a person can run into ends with its code, and the code is what
# puts a "Report the issue" button under it -- see problems.py. Imported here,
# below the tables, because it is pure data and nothing above needs it.
import problems  # noqa: E402

_BOT = "convert_bot"


def t(lang: str | None, key: str, **kwargs) -> str:
    table = STRINGS.get(lang) or STRINGS["en"]
    template = table.get(key) or STRINGS["en"].get(key, key)
    text = template.format(**kwargs) if kwargs else template
    return text + problems.code_line(problems.code_for(_BOT, key))


# Targets that are not a file extension: `ocrpdf` is a searchable PDF, whose file
# is `<name>.pdf`. Their name is a string of its own, never the pseudo-extension.
_TARGET_NAMES = {"ocrpdf": "target_ocrpdf"}


# What a target format is called on a button or in a sentence: its
# extension in capitals (PNG), or for a pseudo-target its name.
def target_label(lang: str | None, ext: str | None) -> str:
    key = _TARGET_NAMES.get(ext or "")
    return t(lang, key) if key else (ext or "?").upper()


# Cached in context.user_data to avoid a DB round-trip on every handler
# call. Falls back to "en" for a user who hasn't chosen a language yet
# (only reachable outside /start's first-run gate, e.g. someone who sends
# a file before ever running /start).
async def get_lang(user_id: int, context) -> str:
    cached = context.user_data.get("lang")
    if cached:
        return cached
    lang = await asyncio.to_thread(db.get_user_language, user_id) or "en"
    context.user_data["lang"] = lang
    return lang


COMMAND_MENU = {
    "uz": {
        "start": "Bu bot nima qiladi va qanday boshlash kerak",
        "convert": "Faylni o'girish — yoki shunchaki faylni yuboring",
        "formats": "O'qiladigan va yoziladigan barcha formatlar",
        "cancel": "Joriy amalni to'xtatish",
        "help": "Bot nimalar qila oladi",
        "feedback": "Taklif yoki muammo haqida yozish",
        "balance": "⚡MumuCredits va u qayerga sarflangani",
        "recharge": "⚡MumuCredits to'ldirish",
        "paysupport": "To'lov bilan muammo",
        "privacy": "Nimalar saqlanadi",
        "terms": "Botdan foydalanish shartlari",
        "deletemydata": "Saqlangan barcha ma'lumotlarni o'chirish",
    },
    "ru": {
        "start": "Что этот бот делает и с чего начать",
        "convert": "Конвертировать файл — или просто пришлите его",
        "formats": "Все форматы для чтения и записи",
        "cancel": "Остановить текущее действие",
        "help": "Что умеет бот",
        "feedback": "Предложить идею или сообщить о проблеме",
        "balance": "⚡MumuCredits и куда он ушёл",
        "recharge": "Пополнить ⚡MumuCredits",
        "paysupport": "Проблема с оплатой",
        "privacy": "Что хранится",
        "terms": "Для чего можно пользоваться ботом",
        "deletemydata": "Удалить все сохранённые данные",
    },
}
