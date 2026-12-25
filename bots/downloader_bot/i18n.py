# Translation strings for DownloaderBot's end-user-facing text (English,
# Uzbek, Russian). Deliberately duplicated per bot -- same "no shared files
# between bots" independence as shared_features.py -- but the STRINGS content
# here is specific to this bot's own commands and flows.
#
# Admin-only output (/dbdump, /status) is intentionally NOT translated -- see
# build_status_text/error_summary/detect_host_environment in
# shared_features.py, left as plain English since only the operator reads them. Text baked into rendered card images (cards.py) is also left in
# English -- Pillow's built-in bitmap font (ImageFont.load_default) has no
# Cyrillic glyphs, so translating it there would just draw tofu boxes.
#
# The keys below split into two groups:
#   - "Shared" keys (donate flow, sibling-bot blurb) exist under the exact
#     same names in every bot's i18n.py, since shared_features.py is
#     duplicated byte-identical across the family and calls t() with these
#     names regardless of which bot it's running in.
#   - Bot-specific keys, everything below the shared block, for this bot's
#     own bot.py strings only.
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
        "transfer_waiting": "⏳ Another big file is being moved. This one starts right after.",
        "quota_hour": (
            "The limit of {limit} downloads an hour is reached ({used} used). The next one frees up in about {minutes} min."
        ),
        "quota_day": (
            "Today's limit of {limit} downloads is reached ({used} used). It frees up in about {minutes} min."
        ),
        "quota_donor_hint": (
            "Need more? Premium users get a much higher limit, permanently. Any donation makes a premium user: /donate"
        ),
        "flood_wait": "Too fast — wait about {seconds} s and carry on.",
        # ---- shared keys (same name in every bot's i18n.py) ----
        "sibling_blurb": "Also part of this bot family, see below \U0001f447",
        "donation_nudge": (
            "💙 Find this bot useful? /donate helps with hosting costs, and any donation unlocks higher resolutions permanently. Totally optional."
        ),
        "donate_unknown_currency": 'Unknown currency "{currency}" — try xtr or usd.',
        "donate_currency_not_configured": "{currency} donations aren't set up on this bot yet — try Stars instead.",
        "donate_invalid_amount": "That's not a valid amount — try e.g. /donate 500 or /donate 5 usd.",
        "donate_prompt": (
            "Thanks for considering to help with hosting costs.\n\nAny donation unlocks* higher resolutions and heavy files permanently.\n\n{credit}\n\n*Heavy files and better resolutions will be available but you might still be prompted to pay with MumuCredits"
        ),
        "donate_prompt_premium": "Thanks for considering to help with hosting costs.\n\nThis account is already premium: higher resolutions and heavy files in {download} are unlocked* permanently.\n\n{credit}\n\n*Heavy files and better resolutions will be available but you might still be prompted to pay with MumuCredits",
        "donate_custom_button": "✏️ Custom {symbol}",
        "donate_too_many_stars": "That's a lot of stars! Keep it under {max} ⭐ per donation.",
        "donate_out_of_range": "{currency} donations need to be between {lo} and {hi} {symbol}.",
        "donate_invoice_title": "Contribute to hosting",
        "donate_invoice_description": "Helps pay for hosting, and adds {credited} ⚡MumuCredits.",
        "donate_invoice_label": "Hosting contribution",
        "donate_invoice_description_fiat": "A one-time voluntary donation towards hosting costs. Thanks!",
        "donate_prompt_credit": "Each donated star gets converted to MumuCredits. The next {left} stars get {mult} times the usual value - {each} MumuCredits per star, as a bonus.",
        "donate_prompt_credit_first": "Each donated star gets converted to MumuCredits. First {left} stars get {mult} times the usual value - {each} MumuCredits per star, as a bonus.",
        "donate_prompt_credit_base": "Each donated star gets converted to {rate} MumuCredits.",
        "donate_invoice_error": "⚠️ Telegram wouldn't create that invoice: {error}",
        "stars_unit": "Stars",
        "donate_custom_ask": "How many {unit} to donate? Reply with a number.",
        "donate_invalid_amount_retry": "That's not a valid amount — send /donate to try again.",
        "donate_thanks": "🙏 Thanks for the {amount} ⭐ — genuinely appreciated!",
        "topup_thanks": "🙏 Thanks for {stars} ⭐!\n\n{total} ⚡MumuCredits have been added. The balance is {balance} ⚡.",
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
        "balance_empty_hint": "/donate adds MumuCredits at any time.",
        "bot_short_description": (
            "Paste a public Instagram, TikTok, Pinterest, Reddit or X link."
        ),
        "bot_description": (
            "Paste a link to a public post and the media comes back. No command needed.\n"
            "\n"
            "Instagram, TikTok, Pinterest, Reddit and X. Carousels arrive whole, and a text post "
            "comes back as a rendered card.\n"
            "\n"
            "It fetches what is already public — it is not a way around a private account. "
            "English, Uzbek and Russian. /privacy says what it keeps."
        ),
        # ---- shared policy keys (/privacy, /terms, /deletemydata) ----
        "privacy_heading": "🔒 Privacy",
        "privacy_kept_heading": "What this bot keeps:",
        "privacy_stored": (
            "• the Telegram ID, language, and caption and quality settings, and how many free large downloads are left\n• where the copyright note was turned off with /disclaimer: the chat, who confirmed it, and when\n• links: each while it's fetched, then the last five (with the sent file's resolution, codecs and size, for its ℹ️ Details button), and the last five a quality was asked for (with the video's title), for their buttons; dropped after 12 hours without using the bot\n• the last download, for 10 minutes, for its buttons and the same link sent again; the next link, /deletemydata or a restart deletes it sooner, and it never stays past 12 hours\n• Telegram's file IDs of posts already sent, filed under a scrambled post name, not under who asked, so a post can be resent without downloading it again; checked at least every 12 hours that the post is still public, deleted after 90 days unused; when /refresh last fetched a post again, under the same kind of name, for 2 days\n• which large files were already received, under the same kind of name, so the same link sent again takes nothing; 90 days\n• one row per download, with only the time, for the daily limit; deleted after 2 days\n• a timestamp each time the bot is used, to count users\n• daily button-tap counts for the whole bot, not per person\n• daily totals for the whole bot, not per person: links by site and kind of media, sizes, times, and the most any one account used, without saying whose\n• donations: the amount and Telegram's payment ID\n• whatever the bot is in the middle of doing in the chat, until it's done\n• in a group: its ID, /settings and the ID of whoever added the bot, until the bot leaves. It checks every message for a link and keeps nothing from the rest; a downloaded link counts as the poster's (the limit row, and the last download for 10 minutes)\n• in a channel it's an admin of: its ID, settings, the credit line's language and the ID of whoever added the bot, until the bot leaves. It reads new posts for a link and keeps nothing from them; the media goes into the post, and nobody's limit is used\n\nOtherwise the media isn't kept: it's fetched, sent and deleted."
        ),
        "privacy_problems_heading": "When something goes wrong:",
        "privacy_problems": (
            "Every error is logged without anyone's details: its code, an incident number, the time and the bot's version.\n\nUnder a crash, a failed /deletemydata or /feedback, or an error that keeps happening in one chat, \"Send more details\" attaches the Telegram ID, @username, language and chat type (private or group) to that one incident — only after a tap on Send. Never messages or files. They are cleared after 30 days, or at once with /deletemydata. Error records are deleted after 180 days."
        ),
        "privacy_seen_by_heading": "Who else sees it:",
        "privacy_seen_by": (
            "• Telegram, which carries every message\n• the hosting provider and the database the bot uses"
        ),
        "privacy_others": (
            "• the linked site, and the download services the bot falls back on. They get the link and see the bot's server, not the person who sent it; what they log is up to their own policies"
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
        "terms_specific": (
            "Downloads: only what's already public — it's not a way into private accounts. Downloading doesn't transfer any rights; what is done with a download is a matter between the downloader, the rights holder and the law. There's a daily limit per person, so the bot stays usable for everyone."
        ),
        "terms_money": "Money: /donate is voluntary and helps pay for hosting. Any amount, once, makes a premium user for good: higher resolutions, longer videos and larger limits in DownloaderBot (this has nothing to do with Telegram Premium). Stars also become ⚡MumuCredits: 2 ⚡ per ⭐, or 6 for the first 50 Stars. Bought ones never expire; ones given as a gift do. Payments are FINAL: Stars are NOT refunded and MumuCredits can NOT be withdrawn — except a payment that couldn't become MumuCredits, which is refunded automatically. Telegram handles payments; the bot never sees a card. Problems: /paysupport",
        "terms_no_warranty": (
            "No promises: one person runs this for free, and it can be slow, wrong or down without warning. Keep copies of anything that matters."
        ),
        "policy_full_text": "Full text: {url}",
        "policy_contact": "Questions, complaints or a data request: {contact}",
        "delete_data_confirm": "⚠️ Everything this bot holds about this account will be erased. There is no undo.",
        "delete_data_consequences": "The language, settings, download records and the held last download go; the daily limit resets. Nothing older was ever kept.\n\nPayment records stay, without the username, for payment disputes. The MumuCredits balance stays too.",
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
        "cancel_button_donation": "💸 Donation amount",
        "cancel_item_donation": "the donation amount asked for",
        "cancel_item_large": "the large download",
        "cancel_item_download": "the download",
        "cancel_button_large": "📦 Large download",
        "large_files_cancelled": "❌ The large download has been cancelled. Nothing was charged.",
        "large_files_sent_again": "📦 {mb} MB, sent again. Nothing has been consumed.",
        "again_kept": "Nothing has been consumed.",
        "again_no": "✖️ Cancel",
        "again_go": "✅ Continue",
        "again_paid": "⚠️ This action will consume MumuCredits: at least ⚡{per}.",
        "again_free": "⚠️ This action will consume a free download (left: {left}).",
        "progress_downloading": "📥 Downloading…",
        "progress_sending": "📤 Sending…",
        "progress_sizes": "{done} MB of {total} MB",
        "progress_so_far": "{done} MB so far",
        "progress_left": "about {left} left",
        "free_limits_over": "📦 This video is over what is free: up to {height}p and {minutes} minutes. Premium users get higher resolutions and longer videos, permanently. Any donation makes a premium user: /donate",
        "free_limits_or_credit": "It can also be had for ⚡MumuCredits, from ⚡{per}: turn on large files below (or in /settings), then send the link again.",
        "free_limits_no_credit": "It can also be had for ⚡MumuCredits, from ⚡{per}, but the balance is ⚡{balance}.",
        "free_limits_fetching": "📦 Over {height}p or {minutes} minutes — getting it as a large download.",
        "large_files_this_one_free": "This one is free; free large downloads left after it: {left}.",
        "large_files_this_one_paid": "⚡{per} up to 100 MB, charged once it arrives.",
        "large_files_cancel_note_free": "⚠️ /cancel stops it, but the free download is then used up.",
        "large_files_cancel_note": "⚠️ /cancel stops it, but the ⚡MumuCredits are not given back (at least ⚡{per}).",
        "large_files_cancelled_free": "❌ The large download has been cancelled. The free one is used up; left: {left}.",
        "large_files_cancelled_charged": "❌ The large download has been cancelled. ⚡{price} is not given back — the balance is ⚡{balance}.",
        "quality_limited_note": "⚡ — over {free} MB, {height}p or {minutes} minutes: a large download, for ⚡MumuCredits (/settings, large files). Premium users get higher resolutions and longer videos, permanently; any donation makes a premium user: /donate.",
        "helppage_download_limits": "Premium users: everybody who has donated any amount through /donate, once (it has nothing to do with Telegram Premium). They get up to 1080p and longer videos from any site, permanently. For everybody else a video over {height}p or {minutes} minutes counts as a large download. Where a site offers one quality only, it comes as it is.",
        "refresh_how": "↩️ /refresh works as a reply to the message with the link: the post is then fetched again instead of being sent from the stored copy. Once a day per post.",
        "refresh_too_soon": "🔄 This post was already fetched again less than a day ago, so the copy sent now is that latest one. Another refresh is possible in about {hours} h.",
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
            "How it works:\n\n• Paste a link and what's behind it comes back — no command needed. Instagram, TikTok, X, Pinterest and Reddit.\n• In any other chat, or under a channel's post: type @{username}, a space and the link.\n• /settings: the caption, the file quality, and large files (over 48 MB, for ⚡MumuCredits).\n• Ideas or problems: /feedback\n\nMain commands: /settings · /balance · /cancel\nEvery command: the full guide, below or /fullhelp.\n\n"
        ),
        "help_full_button": "📖 Full guide",
        "help_brief_button": "↩️ Short version",
        "help_page_everything": "The full guide: /fullhelp",
        "help_page_gone": "That help page is gone. Send /help.",
        "help_btn_download": "🔗 Sending a link",
        "helppage_download": (
            "🔗 Sending a link — how downloading works\n\nPaste a link to a post — no command needed — and what's in it comes back:\n  - Instagram: reels, photos, whole carousels\n  - TikTok: videos without the watermark, photo slideshows\n  - Twitter/X: video and photos, or a clean picture of a text post\n  - Pinterest: the pin, at full size\n  - Reddit: the media of a media post, or a picture of a text post\n\n{quota}\n• A download counts when it starts, even if it then fails. The 📄/🖼 button and the 📄 PDF / 🗜 ZIP buttons under a delivery count as one download each. The same link sent again while it is still being fetched gets a 👌 and doesn't count; sent again later, it doesn't count either as long as the bot still has the file. /cancel stops everything on the way.\n• Up to {waiting} links per person can be on the way at once; {at_once} are fetched at a time, and the rest wait their turn.\n\n{limits}\n\nSize: free up to {free_mb} MB. {large}\n\nUnder a delivery:\n• \"📄 Get it as an uncompressed file\" (or \"🖼 Get it compressed instead\") sends the same post again in the other quality; each button works once.\n• Under an album: 📄 PDF puts its photos in one PDF, 🗜 ZIP puts everything in one archive. Up to {merge_items} files and {merge_mb} MB.\n• /refresh, sent as a reply to the link: the post is fetched again instead of being sent from the stored copy — for a post that changed since. Once a day per post.\n• /settings: the caption, the quality, and large files.\n\nExample: paste a TikTok link like https://www.tiktok.com/@name/video/123 — the video comes back without the watermark."
        ),
        "helppage_download_quota": "It's free, up to {per_day} downloads in any 24 hours and {per_hour} in any hour. The count looks back from now; it doesn't reset at midnight. At the limit, the bot says when the next one frees up. Premium users get {donor_day} a day and {donor_hour} an hour, permanently.",
        "helppage_download_quota_off": "It's free.",
        "helppage_download_large": "Bigger, up to {max} MB, only with large files turned on in /settings, in a private chat: ⚡{first} up to 100 MB, and each 100 MB after that adds less (⚡{top} for {max} MB). The ⚡ is taken only once the file has arrived, never if it fails. /cancel stops a large download, but the ⚡ or the free one it used is not given back; when it fails on the bot's side, everything is. The same link sent again by the same person takes nothing while the bot still has the file; for anybody else it costs the same. If it has to be downloaded again (/refresh does that), the bot asks before taking anything.",
        "helppage_download_large_off": "Anything bigger is refused.",
        "helppage_settings": (
            "⚙️ /settings — how downloads arrive\n\n/settings shows the switches and how each is set. Tap one to change it; it stays that way for every later download.\n• Caption (on at first): a \"via @{username}\" line under each download. Also /caption on or /caption off.\n• Lossless (off at first). On: downloads come as files, exactly as the source had them, with no Telegram compression — but they don't play or show in the chat until opened. Off: they come as photos and videos that play in the chat, compressed by Telegram. Also /lossless on or /lossless off. For one download only, use the 📄/🖼 button under it instead.\n{large}\nExample: send /lossless on, then an Instagram link: the photos come as files, at full quality."
        ),
        "helppage_settings_large": "• Large files (off at first). On: a download over {free_mb} MB is still fetched, up to {max} MB, and sent as a file for ⚡MumuCredits — ⚡{first} up to 100 MB, ⚡{top} for {max} MB — taken only once it has arrived. Off: anything over {free_mb} MB is refused, and nothing is charged. In a private chat only.",
        "privacy_feedback_heading": "After /feedback:",
        "privacy_feedback": (
            "It reaches the operator with the bot's name and the chosen language — no name, username or ID. No reply is possible. A copy is kept for 30 days."
        ),
        # ---- downloader_bot-specific keys ----
        "start_greeting": (
            "Hey! Send a link (Instagram, TikTok, Pinterest, Reddit, or Twitter/X) and it gets downloaded right here.\n\n"
        ),
        "help_text": "Paste a link any time — no command needed:\n  - Instagram: reels, photos, whole carousels\n  - TikTok: videos without the watermark, and photo slideshows\n  - Twitter/X: video and photos, or a picture of a text post\n  - Pinterest: the pin, at full size\n  - Reddit: the media, or a picture of a text post\n\nUnder an album: 📄 PDF puts its photos into one PDF, 🗜 ZIP puts everything into one archive.\n\nFor some videos, a choice of quality comes first, or just the sound.\n\nIn any other chat, or in the comments under a channel's post: type @{username}, a space and the link, then tap the result.\n\nCommands:\n/settings - caption, quality and large files (over 48 MB, for ⚡)\n/disclaimer - the copyright note under files: see it, or turn it off\n/channels - channels: the video goes into each post with a link\n/caption on|off - the \"via @{username}\" caption\n/lossless on|off - downloads as uncompressed files\n/cancel - stop a download, or the current step\n/feedback - write to the operator of these bots (anonymous)\n/donate - help pay for hosting (optional)\n/balance - ⚡MumuCredits\n/paysupport - trouble with a payment\n/en, /uz, /rus - switch language (or /language)\n/privacy - what is kept, and for how long\n/terms - what this bot may be used for\n/deletemydata - delete all stored data\n/start - start over\n/fullhelp - this guide (/help - the short one)\n\n⚠️ Payments are final — Stars are NOT refunded, and ⚡MumuCredits can NOT be withdrawn.\n\n",
        "caption_state_on": "ON",
        "caption_state_off": "OFF",
        "settings_heading": "⚙️ Settings. Tap any of them to change it.",
        "caption_status": "Caption is currently {state}.",
        "caption_turned": "Download caption turned {state}.",
        "caption_toggle_answer": "Caption turned {state}.",
        "lossless_state_on": "ON",
        "lossless_state_off": "OFF",
        "lossless_status": "Lossless is {state}.\n\nON: downloads come as original files — no compression, but no preview in the chat.\nOFF: photos and videos that play in the chat, compressed by Telegram.",
        "lossless_turned": "Lossless downloads turned {state}.",
        "lossless_toggle_answer": "Lossless turned {state}.",
        "large_state_on": "ON",
        "large_state_off": "OFF",
        "large_status": "📦 Large files are {state}.\n\nON: downloads over {free} MB, up to {max} MB, come as files — ⚡{per} up to 100 MB, ⚡{top} for {max} MB. Charged only once the file arrives.\nOFF: anything over {free} MB is refused; nothing is charged.",
        "large_toggle_answer": "Large files: {state}.",
        "large_files_turned_on": "📦 Large files are on. Send the link again — ⚡{per} up to 100 MB, charged once it arrives. /settings turns it off.",
        "large_files_turn_on_button": "📦 Turn on large files",
        "large_files_off": "📦 This one is over {free} MB. Switch on large files below (or in /settings), then send the link again — ⚡{per} up to 100 MB.",
        "large_files_private_only": "📦 This one is bigger than {free} MB. Files that big only come in a private chat with the bot — send the link there.",
        "large_files_no_credit": "📦 This one is bigger than {free} MB, which costs at least ⚡{per}, and the balance is ⚡{balance}. Top up with /donate, then send the link again.",
        "large_files_fetching": "📦 Over {free} MB — getting it as a large file.",
        "large_files_too_big": "📦 This one can't be sent: it is over {max} MB, the most Telegram allows, or longer than {minutes} minutes. A shorter clip may work.",
        "large_files_short": "📦 It's {mb} MB (⚡{price}) and the balance is ⚡{balance}, so nothing was charged. Top up with /donate and send the link again.",
        "large_files_sending": "📦 {mb} MB is here. Sending it...",
        "large_files_send_failed": "📦 The file was fetched but couldn't be sent. The ⚡{price} is back — the balance is ⚡{balance}.",
        "large_files_charged": "📦 {mb} MB, sent. ⚡{price} for it — the balance is now ⚡{balance}.",
        "large_free_line": "Free large downloads: {count} a week, any size up to {max} MB, with nothing to turn on. An unused one is kept, up to {keep} at a time; one over {big} MB takes two.",
        "large_status_free": "Free large downloads now: {left}. {count} more every Monday at 00:00 UTC, up to {keep} at a time.",
        "large_files_free_week": "📦 This week's free large downloads, for everybody together, are used up. They start again on Monday at 00:00 UTC, and the unused ones are kept.",
        "large_files_sent_free_big": "📦 {mb} MB, sent free. Over {big} MB takes two free downloads; left: {left}.",
        "large_files_sent_free": "📦 {mb} MB, sent free. Free large downloads left: {left}.",
        "large_files_send_failed_free": "📦 The file was fetched but couldn't be sent. Nothing was charged, and the free download is still there.",
        "download_credit_caption": "⬇️ via @{username}",
        "downloading": "Downloading...",
        "queued": "⏳ Busy with another download — this one starts in a moment.",
        "download_queue_full": "{count} links are already on the way. Send more when some of them arrive.",
        "download_short_on_space": "Temporary space is short right now — send that link again in a few minutes.",
        "restarting_send_again": "🔄 The bot is being updated — send that again in a few seconds.",
        "gift_granted": "🎁 Mumu bots passed 100 users — thanks! {amount} free ⚡MumuCredits have been added, good until {date}: about {conversions} paid conversions in {convert} or big downloads in {download}. /balance",
        "credit_updated": "🎁 The balance has been updated from {before} ⚡ to {after} ⚡!",
        "gift_claimed": "🎁 Gift: {amount} free ⚡MumuCredits — Mumu bots passed {users} users, thanks!\nGood until {date} (UTC): about {conversions} paid conversions in {convert} or big downloads in {download}.\n/balance",
        "gift_offer": "🎁 Mumu bots passed {users} users: {amount} free ⚡MumuCredits for everyone, once.\nClaim it by {claim_by} (UTC) with the button below or /gift. It can be spent until {spend_by}.",
        "gift_claim_button": "🎁 Claim {amount} ⚡",
        "gift_already_had": "🎁 This gift has already been claimed: one per person. /balance",
        "gift_not_open": "🎁 No gift can be claimed right now.",
        "download_failed": "Couldn't download that: {error}\n\nIt can be tried again — send the link once more in a minute.",
        "download_blocked": "🚫 The site turned the bot away — the link itself is fine. Try again in a bit.",
        "download_missing": "🔍 Couldn't find that post — it may be deleted or private.",
        "download_too_big": "📦 That one is bigger than Telegram lets a bot send. Try a shorter clip.",
        "download_all_routes_failed": "😕 That didn't work. Try again in a minute — if it keeps failing, it's the site, not the link.",
        "fetching": "Fetching...",
        "reddit_fetch_failed": "Couldn't fetch that Reddit post: {error}",
        "twitter_fetch_failed_link": "Couldn't fetch that post's content right now — here's the link: {url}",
        "unrecognized_message": (
            "That link isn't supported. Paste an Instagram, TikTok, Pinterest, Reddit or X link, or see /help."
        ),
        "redeliver_as_file": "📄 Get it as an uncompressed file",
        "redeliver_as_compressed": "🖼 Get it compressed instead",
        "redeliver_expired": (
            "This button has expired — send the link again."
        ),
        "album_delivered": "{count} files above.",
        "merge_too_big": "📦 Too much for one file (up to {items} files, {mb} MB). Everything is in the chat above.",
        "merge_picture_too_big": "📦 One picture is too big for a PDF (over {mp} MP). The pictures are in the chat above.",
        "merge_no_photos": "📄 A PDF needs at least two photos. The files are in the chat above.",
        "merge_failed": "😕 Couldn't pack them into one file. The files above are fine — send the link again to retry.",
        "unknown_command": "That command isn't recognized. Send /help to see what this bot can do.",
        # 2.2.0: the quality picker and group chats (bot.py).
        "quality_paid_note": '⚡ — over {free} MB: paid with ⚡MumuCredits (/settings, large files).',
        "copyright_note": "<i>This material may be protected by copyright. If it infringes someone's rights, report it: <a href=\"{url}\">details and contact</a>.</i>",
        "copyright_note_plain": "<i>This material may be protected by copyright.</i>",
        "note_on": "📄 This note goes under every file sent in this chat:\n\n{note}\n\nEach file is downloaded at the request of whoever sent its link, and that person is responsible for how it is used and shared — with the note or without it.\n\nTurn the note off for this chat?",
        "note_on_group": "📄 This note goes under every file sent in this group:\n\n{note}\n\nEach file is downloaded at the request of whoever sent its link, and that person is responsible for how it is used and shared — with the note or without it.\n\nTurn the note off for this group?",
        "note_off": "📄 The copyright note is off in this chat (since {since}).\n\nEach file is still downloaded at the request of whoever sent its link, and that person stays responsible for how it is used and shared.",
        "note_off_group": "📄 The copyright note is off in this group (since {since}).\n\nEach file is still downloaded at the request of whoever sent its link, and that person stays responsible for how it is used and shared.",
        "note_button_off": "Yes, turn it off",
        "note_button_keep": "No, keep it",
        "note_button_on": "Turn the note back on",
        "note_turned_off": "The note is off.",
        "note_turned_on": "The note is back on.",
        "note_kept": "The note stays.",
        "note_admins_only": "Only the group's admins can change this.",
        "note_settings_line": "📄 The copyright note under files is {state}.",
        "note_settings_button": "📄 Copyright note",
        "group_cmd_disclaimer": "The copyright note under files (admins)",
        "inline_hint": "Add a link to a post",
        "inline_not_here": "Not available in inline mode",
        "inline_limit": "The limit is reached for now — more in the bot",
        "inline_send_title": "⬇️ Send this post here",
        "inline_send_about": "The link turns into the video or photo in a moment",
        "inline_kept_about": "Ready: it is sent at once",
        "inline_fetching": "⏳ Downloading…",
        "inline_album": "1 of {count}. The whole album: @{username}",
        "quality_choose": "Pick a quality:",
        "quality_choose_or_sound": "Pick a quality, or just the sound:",
        "quality_audio": "🎵 Sound only",
        "quality_size": "{mb} MB",
        "quality_more_button": '🎵 MP3 · ✂️ Trim · more ↗️',
        "quality_expired": "These buttons are too old now — send the link again.",
        "group_hello": "👋 Hi! Post an Instagram, TikTok, Pinterest, Reddit or X link here and the video arrives right here.\n\n/settings — what is downloaded here, and how.",
        "group_cant_see": "⚠️ Right now the bot only sees messages addressed to it. To see the links people post, make the bot an admin of this group.",
        "group_settings_text": "⚙️ What the bot does in this group — tap to change.\n\nQuality applies where the site offers a choice; other links come as the site sends them. Files over {free} MB are not sent in groups. Unless whoever posts the link has donated, videos come in up to {height}p and up to {minutes} minutes.",
        "group_on": '✅ Downloading links',
        "group_paused": '⏸ Paused — tap to resume',
        "group_other_videos": '🎬 Other video sites',
        "group_quality_best": 'Auto',
        "group_quality_best_available": '🏆 Best available (as a file)',
        "quality_best_button": '🏆 Best available · {quality} · {size}',
        "quality_best_note": "🏆 Best available: the highest resolution, frame rate and sound quality available, with the least compression possible. Can only be sent as a file.",
        "details_button": 'ℹ️ Details',
        "details_mbps": "{rate} Mbps",
        "details_kbps": "{rate} kbps",
        "details_no_sound": "🔇 No sound",
        "group_as_video": '📹 Sent as videos',
        "group_as_file": '📄 Sent as files',
        "group_credit_on": '🏷 Credit line: on',
        "group_credit_off": '🏷 Credit line: off',
        "group_anyone": '🔓 Anyone can change these',
        "group_admins_only": '🔒 Only admins can change these',
        "group_who_adder": '🔑 Admins and whoever added the bot can change these',
        "group_admins_alert": "Only this group's admins can change that.",
        "group_adder_alert": "Only this group's admins and whoever added the bot can change that.",
        "group_locked_alert": "An admin of this group has set that, so only an admin can change it.",
        "group_saved": 'Saved ✅',
        "channel_hello": "✅ The bot is in “{title}” now. When a post there is text with a link, its video or photos go into that post, and the text becomes the caption. The details are below; /channels brings this back.",
        "channel_settings_text": "⚙️ What the bot does in “{title}” — tap to change.\n\nA post holds one photo or video and a caption of up to 1024 characters. When a link gives several files, they can be posted anew under the post's text and the link post deleted. A post with a longer text stays as it is. Quality applies where the site offers a choice. Files over {free} MB are not sent in channels. Unless whoever added the bot has donated, videos come in up to {height}p and up to {minutes} minutes.",
        "channel_needs_rights": "⚠️ For that the bot needs these admin rights there: {rights}.",
        "channel_right_edit": "Edit messages of others",
        "channel_right_post": "Post messages",
        "channel_right_delete": "Delete messages of others",
        "channel_repost_on": "🔁 Several files: new post, link post deleted",
        "channel_repost_off": "🔁 Several files: post left as it is",
        "channels_none": "The bot isn't in any channel run from this account. Add it to a channel as an admin, with “Edit messages of others”, and the video goes into each post with a link.",
        "channels_pick": "Which channel?",
        "channel_admins_alert": "Only that channel's admins can change this.",
        "channel_gone": "The bot is no longer in that channel.",
    },
    "uz": {
        "transfer_waiting": "⏳ Boshqa katta fayl ko'chirilmoqda. Bunisi undan keyin boshlanadi.",
        "quota_hour": "Soatlik limitga yetildi: {limit} ta ({used} ta ishlatildi). Keyingisi taxminan {minutes} daqiqadan keyin.",
        "quota_day": "Bugungi limitga yetildi: {limit} ta ({used} ta ishlatildi). Taxminan {minutes} daqiqadan keyin yana mumkin.",
        "quota_donor_hint": "Ko'proq kerakmi? Premium foydalanuvchilarda limit butunlay ancha katta. Istalgan xayriya premium foydalanuvchi qiladi: /donate",
        "flood_wait": "Juda tez — taxminan {seconds} soniya kutib, davom eting.",
        "sibling_blurb": 'Oilamizdagi boshqa botlar pastda 👇',
        "donation_nudge": "💙 Bot foydali bo'ldimi? /donate server xarajatlariga yordam beradi, istalgan xayriya esa yuqoriroq sifatni butunlay ochadi. Mutlaqo ixtiyoriy.",
        "donate_unknown_currency": '"{currency}" degan valyuta yo\'q — xtr yoki usd deb yozing.',
        "donate_currency_not_configured": "Bu botda hozircha {currency} bilan xayriya qilib bo'lmaydi — Stars'dan foydalaning.",
        "donate_invalid_amount": "Miqdor noto'g'ri — masalan, /donate 500 yoki /donate 5 usd deb yozing.",
        "donate_prompt": "Server xarajatlariga yordam berish istagi uchun rahmat.\n\nIstalgan xayriya yuqoriroq sifat va katta fayllarni butunlay ochadi*.\n\n{credit}\n\n*Katta fayllar va yuqoriroq sifat ochiq bo'ladi, lekin ular uchun baribir MumuCredits so'ralishi mumkin",
        "donate_prompt_premium": "Server xarajatlariga yordam berish istagi uchun rahmat.\n\nBu akkaunt allaqachon premium: {download} da yuqoriroq sifat va katta fayllar butunlay ochiq*.\n\n{credit}\n\n*Katta fayllar va yuqoriroq sifat ochiq bo'ladi, lekin ular uchun baribir MumuCredits so'ralishi mumkin",
        "donate_custom_button": "✏️ Boshqa {symbol}",
        "donate_too_many_stars": "Bu juda ko'p! Bir martalik xayriya {max} ⭐ dan oshmasin.",
        "donate_out_of_range": "{currency} bilan xayriya {lo} dan {hi} {symbol} gacha bo'lishi kerak.",
        "donate_invoice_title": 'Server xarajatlariga hissa',
        "donate_invoice_description": "Server xarajatlariga yordam beradi va {credited} ⚡MumuCredits qo'shadi.",
        "donate_invoice_label": 'Xayriya',
        "donate_invoice_description_fiat": 'Server xarajatlari uchun bir martalik ixtiyoriy xayriya. Rahmat!',
        "donate_prompt_credit": "Xayriya qilingan har bir yulduz MumuCredits'ga aylanadi. Keyingi {left} ta yulduz odatdagidan {mult} baravar ko'p beradi: bonus sifatida har biriga {each} MumuCredits.",
        "donate_prompt_credit_first": "Xayriya qilingan har bir yulduz MumuCredits'ga aylanadi. Dastlabki {left} ta yulduz odatdagidan {mult} baravar ko'p beradi: bonus sifatida har biriga {each} MumuCredits.",
        "donate_prompt_credit_base": "Xayriya qilingan har bir yulduz {rate} MumuCredits'ga aylanadi.",
        "donate_invoice_error": "⚠️ Telegram to'lov hisobini yaratmadi: {error}",
        "stars_unit": "Stars (yulduzcha)",
        "donate_custom_ask": "Qancha {unit} xayriya qilinadi? Faqat sonni yozib yuboring.",
        "donate_invalid_amount_retry": "Miqdor noto'g'ri — qaytadan urinish uchun /donate yuboring.",
        "donate_thanks": '🙏 {amount} ⭐ uchun katta rahmat!',
        "topup_thanks": "🙏 {stars} ⭐ uchun rahmat!\n\n{total} ⚡MumuCredits qo'shildi. Balans: {balance} ⚡.",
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
        "balance_empty_hint": "/donate orqali istalgan paytda MumuCredits qo'shiladi.",
        "bot_short_description": (
            "Instagram, TikTok, Pinterest, Reddit yoki X havolasini tashlang."
        ),
        "bot_description": "Ochiq postning havolasini yuboring — fayl qaytib keladi. Buyruq shart emas.\n\nInstagram, TikTok, Pinterest, Reddit va X. Karusel to'liq keladi, matnli post esa chiroyli kartochka bo'lib qaytadi.\n\nBot faqat ochiq bo'lgan narsani oladi — yopiq akkauntlarni chetlab o'tmaydi. Ingliz, o'zbek va rus tillarida. Nima saqlanishi: /privacy",
        # ---- shared policy keys (/privacy, /terms, /deletemydata) ----
        "privacy_heading": "🔒 Maxfiylik",
        "privacy_kept_heading": "Bu bot nimalarni saqlaydi:",
        "privacy_stored": "• Telegram ID raqami, til, izoh va sifat sozlamalari, nechta bepul katta yuklama qolgani\n• mualliflik huquqi izohi /disclaimer bilan o'chirilgan chat: kim tasdiqlagani va qachon\n• havolalar: har biri yuklanayotganda, keyin tugmalari ishlashi uchun oxirgi beshtasi (ℹ️ Ma'lumot tugmasi uchun yuborilgan faylning o'lchami, kodeklari va hajmi bilan) va sifati so'ralgan oxirgi beshtasi (video nomi bilan); botdan 12 soat foydalanilmasa o'chiriladi\n• oxirgi yuklama — 10 daqiqa, tugmalari va xuddi shu havola qayta yuborilganda ishlashi uchun; keyingi havola, /deletemydata yoki qayta ishga tushish uni ertaroq o'chiradi, 12 soatdan ortiq hech qachon qolmaydi\n• yuborilgan postlarning Telegram fayl ID lari — kim so'raganiga emas, postning shifrlangan nomiga bog'langan, postni qayta yuklamay yuborish uchun; post hali ochiqligi kamida 12 soatda bir tekshiriladi, 90 kun ishlatilmasa o'chiriladi; /refresh postni oxirgi marta qachon qayta yuklagani ham xuddi shunday nom ostida, 2 kun\n• qaysi katta fayllar allaqachon olingani, xuddi shunday nom ostida — o'sha havola qayta yuborilganda hech narsa sarflanmasligi uchun; 90 kun\n• har bir yuklama uchun bitta yozuv, faqat vaqti bilan — kunlik limit uchun; 2 kundan keyin o'chiriladi\n• botdan har safar foydalanilgan vaqt — foydalanuvchilarni sanash uchun\n• butun bot bo'yicha kunlik tugma bosishlar soni, odamlar bo'yicha emas\n• butun bot bo'yicha kunlik jami sonlar, odamlar bo'yicha emas: sayt va media turi bo'yicha havolalar, hajm, vaqt va bitta akkaunt eng ko'pi bilan qancha ishlatgani, kimniki ekani aytilmaydi\n• xayriyalar: miqdor va Telegram to'lov ID si\n• bot chatda hozir bajarayotgan ish, u tugaguncha\n• guruhda: uning ID si, /settings va botni qo'shgan kishining ID si, bot guruhdan chiqquncha. U har bir xabarda havola qidiradi, qolganidan hech narsa saqlamaydi; yuklangan havola uni yuborgan odamniki hisoblanadi (limit yozuvi va 10 daqiqalik oxirgi yuklama)\n• admin bo'lgan kanalda: uning ID si, sozlamalari, bot nomi yozuvining tili va botni qo'shgan kishining ID si, bot kanaldan chiqquncha. U yangi postlarda havola qidiradi va ulardan hech narsa saqlamaydi; media postning o'ziga qo'yiladi, hech kimning limiti ishlatilmaydi\n\nBoshqa hollarda media saqlanmaydi: yuklanadi, yuboriladi va o'chiriladi.",
        "privacy_problems_heading": "Nimadir noto'g'ri ketganda:",
        "privacy_problems": "Har bir xato hech kimning ma'lumotisiz yoziladi: kodi, hodisa raqami, vaqti va bot versiyasi.\n\nIshdan chiqish, bajarilmagan /deletemydata yoki /feedback, yoki bitta chatda takror-takror yuz berayotgan xato ostidagi «Qo'shimcha ma'lumot yuborish» o'sha hodisaga Telegram ID, @username, til va chat turini (shaxsiy yoki guruh) qo'shadi — faqat «Yuborish» bosilgandan keyin. Xabarlar va fayllar hech qachon qo'shilmaydi. Ular 30 kundan keyin yoki /deletemydata bilan darhol o'chiriladi. Xato yozuvlari 180 kundan keyin o'chiriladi.",
        "privacy_seen_by_heading": "Yana kim ko'ra oladi:",
        "privacy_seen_by": "• Telegram — barcha xabarlarni u yetkazadi\n• hosting provayderi va bot ishlatadigan ma'lumotlar bazasi",
        "privacy_others": "• havoladagi sayt va bot zaxira sifatida foydalanadigan yuklash xizmatlari. Ular havolani oladi va uni yuborgan odamni emas, bot serverini ko'radi; nimani yozib qolishlari o'z siyosatlariga bog'liq",
        "privacy_kept_for_heading": "Qancha vaqt saqlanadi:",
        "privacy_kept_for": "Sozlamalar o'chirilguncha yoki botdan foydalanish to'xtaguncha saqlanadi. Foydalanish vaqtlari taxminan uch oydan keyin, qilingan ishlarning kunlik hisobi esa (unda kimligi yo'q) 400 kundan keyin o'chiriladi. To'lov yozuvlari va MumuCredits balansi to'lov nizolari uchun uzoqroq saqlanadi. Ma'lumotlar bazasining zaxira nusxalari faqat favqulodda holatlar uchun saqlanadi va 30 kundan eskisi hech qachon ishlatilmaydi. /deletemydata dan keyin ID raqamining qaydi 30 kun saqlanadi, shunda nusxa tiklansa ham ma'lumotlar yana o'chiriladi.\n\nHech narsa sotilmaydi, reklamaga ishlatilmaydi va yuqorida aytilmaganlarga berilmaydi.",
        "privacy_your_choices": "Imkoniyatlar:\n/deletemydata — bot ushbu hisob haqida saqlagan hamma narsani o'chirish\n/terms — qoidalar\n\nBotni bloklash hech narsani o'chirmaydi, shuning uchun avval /deletemydata yuboring.",
        "terms_heading": "📜 Shartlar",
        "terms_use": "Botdan qonun va Telegram shartlari doirasida foydalaning. Kimnidir bezovta qilgan yoki bot chegaralarini buzgan akkaunt bloklanadi.",
        "terms_specific": "Yuklamalar: faqat allaqachon ochiq narsalar — bu yopiq akkauntlarga kirish yo'li emas. Yuklab olish hech qanday huquq bermaydi; yuklangan narsa bilan nima qilinishi yuklab olgan kishi, mualliflik huquqi sohibi va qonun o'rtasidagi masala. Bot hammaga yetishi uchun har bir odamga kunlik limit bor.",
        "terms_money": "Pul: /donate ixtiyoriy va server xarajatlariga yordam beradi. Bir martalik istalgan miqdor butunlay premium foydalanuvchi qiladi: DownloaderBot'da yuqoriroq sifat, uzunroq videolar va kattaroq limitlar (Telegram Premium'ga aloqasi yo'q). Stars ⚡MumuCredits'ga ham aylanadi: har ⭐ uchun 2 ⚡, dastlabki 50 Stars uchun 6. Sotib olinganlari tugamaydi, sovg'a qilinganlari tugaydi. To'lovlar QAYTARILMAYDI: Stars qaytarilMAYDI, MumuCredits'ni yechib olib BO'LMAYDI — MumuCredits'ga aylanmagan to'lov bundan mustasno, u avtomatik qaytariladi. To'lovlarni Telegram amalga oshiradi; bot karta raqamini ko'rmaydi. Muammo: /paysupport",
        "terms_no_warranty": "Kafolat yo'q: buni bir kishi bepul yuritadi, u sekin ishlashi, xato qilishi yoki ogohlantirishsiz to'xtashi mumkin. Muhim narsalarning nusxasini alohida saqlang.",
        "policy_full_text": "To'liq matn: {url}",
        "policy_contact": "Savol, shikoyat yoki ma'lumot so'rovi uchun: {contact}",
        "delete_data_confirm": "⚠️ Bot ushbu hisob haqida saqlagan barcha ma'lumotlar o'chiriladi. Buni ortga qaytarib bo'lmaydi.",
        "delete_data_consequences": "Til, sozlamalar, yuklama yozuvlari va saqlanayotgan oxirgi yuklama o'chadi; kunlik limit yangilanadi. Undan eskisi hech qachon saqlanmagan.\n\nTo'lov yozuvlari to'lov nizolari uchun username'siz qoladi. MumuCredits balansi ham qoladi.",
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
        "cancel_button_donation": "💸 Xayriya miqdori",
        "cancel_item_donation": 'kiritilishi kutilayotgan xayriya miqdori',
        "cancel_item_large": "katta fayl yuklab olinishi",
        "cancel_item_download": "yuklab olish",
        "cancel_button_large": "📦 Katta fayl",
        "large_files_cancelled": "❌ Katta fayl yuklab olinishi bekor qilindi. Hech narsa yechilmadi.",
        "large_files_sent_again": "📦 {mb} MB qayta yuborildi. Hech narsa sarflanmadi.",
        "again_kept": "Hech narsa sarflanmadi.",
        "again_no": "✖️ Bekor qilish",
        "again_go": "✅ Davom etish",
        "again_paid": "⚠️ Bu amal MumuCredits sarflaydi: kamida ⚡{per}.",
        "again_free": "⚠️ Bu amal bitta bepul yuklamani sarflaydi (qoldi: {left}).",
        "progress_downloading": "📥 Yuklab olinmoqda…",
        "progress_sending": "📤 Yuborilmoqda…",
        "progress_sizes": "{done} MB / {total} MB",
        "progress_so_far": "hozircha {done} MB",
        "progress_left": "taxminan {left} qoldi",
        "free_limits_over": "📦 Bu video bepul chegaradan katta: {height}p va {minutes} daqiqagacha. Premium foydalanuvchilar uchun yuqoriroq sifat va uzunroq videolar butunlay ochiq. Istalgan xayriya premium foydalanuvchi qiladi: /donate",
        "free_limits_or_credit": "Uni ⚡MumuCredits evaziga ham olish mumkin, ⚡{per} dan: pastda (yoki /settings da) katta fayllarni yoqing, keyin havolani qayta yuboring.",
        "free_limits_no_credit": "Uni ⚡MumuCredits evaziga ham olish mumkin, ⚡{per} dan, lekin balansda ⚡{balance} bor.",
        "free_limits_fetching": "📦 {height}p yoki {minutes} daqiqadan katta — katta yuklama sifatida olinmoqda.",
        "large_files_this_one_free": "Bunisi bepul; bundan keyin qoladigan bepul katta yuklamalar: {left}.",
        "large_files_this_one_paid": "100 MB gacha ⚡{per}, yetib kelgach yechiladi.",
        "large_files_cancel_note_free": "⚠️ /cancel uni to'xtatadi, lekin bepul yuklama ishlatilgan hisoblanadi.",
        "large_files_cancel_note": "⚠️ /cancel uni to'xtatadi, lekin ⚡MumuCredits qaytarilmaydi (kamida ⚡{per}).",
        "large_files_cancelled_free": "❌ Katta fayl yuklab olinishi bekor qilindi. Bepul yuklama ishlatildi; qoldi: {left}.",
        "large_files_cancelled_charged": "❌ Katta fayl yuklab olinishi bekor qilindi. ⚡{price} qaytarilmaydi — balans ⚡{balance}.",
        "quality_limited_note": "⚡ — {free} MB, {height}p yoki {minutes} daqiqadan katta: katta yuklama, ⚡MumuCredits evaziga (/settings, katta fayllar). Premium foydalanuvchilar uchun yuqoriroq sifat va uzunroq videolar butunlay ochiq; istalgan xayriya premium foydalanuvchi qiladi: /donate.",
        "helppage_download_limits": "Premium foydalanuvchilar — /donate orqali bir marta bo'lsa ham istalgan miqdorda xayriya qilgan har kim (Telegram Premium'ga aloqasi yo'q). Ular uchun istalgan saytdan 1080p gacha va uzunroq videolar butunlay ochiq. Qolganlar uchun {height}p yoki {minutes} daqiqadan katta video katta yuklama hisoblanadi. Sayt faqat bitta sifat bersa, video o'sha holicha keladi.",
        "refresh_how": "↩️ /refresh havola bor xabarga javob sifatida ishlaydi: shunda post saqlangan nusxadan yuborilmaydi, qaytadan yuklab olinadi. Har bir post uchun kuniga bir marta.",
        "refresh_too_soon": "🔄 Bu post bir kundan kamroq vaqt oldin qayta yuklab olingan, shuning uchun hozir o'sha eng so'nggi nusxa yuboriladi. Keyingi yangilash taxminan {hours} soatdan keyin mumkin.",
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
            "Bot qanday ishlaydi:\n\n• Havola yuboring — ichidagisi qaytib keladi, buyruq kerak emas. Instagram, TikTok, X, Pinterest va Reddit.\n• Boshqa istalgan chatda yoki kanal posti ostida: @{username}, bo'sh joy va havolani yozing.\n• /settings: izoh, fayl sifati va katta fayllar (48 MB dan katta, ⚡ evaziga).\n• Taklif yoki muammo: /feedback\n\nAsosiy buyruqlar: /settings · /balance · /cancel\nBarcha buyruqlar: to'liq qo'llanma, pastda yoki /fullhelp.\n\n"
        ),
        "help_full_button": "📖 To'liq qo'llanma",
        "help_brief_button": "↩️ Qisqa variant",
        "help_page_everything": "To'liq qo'llanma: /fullhelp",
        "help_page_gone": "Bu yordam sahifasi endi yo'q. /help yuboring.",
        "help_btn_download": "🔗 Havola yuborish",
        "helppage_download": (
            "🔗 Havola yuborish — yuklab olish qanday ishlaydi\n\nPostning havolasini yuboring — buyruq kerak emas — ichidagisi qaytib keladi:\n  - Instagram: reels, rasmlar, butun karusellar\n  - TikTok: suv belgisisiz videolar, rasmli slayd-shoular\n  - Twitter/X: video va rasmlar yoki matnli post uchun toza rasm-karta\n  - Pinterest: pin, to'liq o'lchamda\n  - Reddit: media post bo'lsa media, matnli bo'lsa rasm-karta\n\n{quota}\n• Yuklab olish boshlanganda hisoblanadi, keyin xato bo'lsa ham. Yetkazilgan fayl ostidagi 📄/🖼 tugmasi hamda 📄 PDF / 🗜 ZIP tugmalari har biri bitta yuklab olish hisoblanadi. Hali yuklanayotgan havola qayta yuborilsa, 👌 belgisi qo'yiladi va u hisoblanmaydi; keyinroq qayta yuborilsa ham, fayl botda saqlanib turganda hisoblanmaydi. /cancel yo'ldagi hamma yuklamalarni to'xtatadi.\n• Bir odamning {waiting} tagacha havolasi bir vaqtda yo'lda bo'lishi mumkin; bir paytda {at_once} tasi yuklanadi, qolganlari navbat kutadi.\n\n{limits}\n\nHajm: {free_mb} MB gacha bepul. {large}\n\nYetkazilgan fayl ostida:\n• \"📄 Siqilmagan fayl sifatida olish\" (yoki \"🖼 Siqilgan holda olish\") o'sha postni boshqa sifatda yana yuboradi; har bir tugma bir marta ishlaydi.\n• Albom ostida: 📄 PDF uning rasmlarini bitta PDF'ga, 🗜 ZIP hammasini bitta arxivga joylaydi. {merge_items} tagacha fayl va {merge_mb} MB gacha.\n• /refresh, havolaga javob sifatida: post saqlangan nusxadan emas, qaytadan yuklab olinadi — o'shandan beri o'zgargan post uchun. Har bir post uchun kuniga bir marta.\n• /settings: izoh, sifat va katta fayllar.\n\nMisol: https://www.tiktok.com/@name/video/123 kabi TikTok havolasini yuboring — video suv belgisisiz keladi."
        ),
        "helppage_download_quota": "Bepul: istalgan 24 soatda {per_day} ta va istalgan bir soatda {per_hour} ta yuklab olish. Hisob hozirdan orqaga qarab yuritiladi, yarim tunda nolga tushmaydi. Chegaraga yetilganda, keyingisi qachon bo'shashi aytiladi. Premium foydalanuvchilar uchun chegara butunlay kuniga {donor_day} ta va soatiga {donor_hour} ta.",
        "helppage_download_quota_off": "Bepul.",
        "helppage_download_large": "Kattarog'i, {max} MB gacha, faqat /settings da katta fayllar yoqilganda va shaxsiy chatda: 100 MB gacha ⚡{first}, keyingi har 100 MB arzonroq ({max} MB uchun ⚡{top}). ⚡ fayl yetib kelgandan keyingina yechiladi, xato bo'lsa umuman yechilmaydi. /cancel katta fayl yuklab olinishini to'xtatadi, lekin ⚡ yoki ishlatilgan bepul yuklama qaytarilmaydi; xato bot tomonida bo'lsa, hammasi qaytariladi. Fayl botda saqlanib turganda, o'sha havolani qayta yuborgan odamdan hech narsa olinmaydi; boshqalar uchun narxi o'sha. Fayl qaytadan yuklab olinishi kerak bo'lsa (/refresh shunday qiladi), bot biror narsa olishdan oldin so'raydi.",
        "helppage_download_large_off": "Undan kattasi rad etiladi.",
        "helppage_settings": (
            "⚙️ /settings — yuklamalar qanday kelishi\n\n/settings kalitlarni va ularning holatini ko'rsatadi. O'zgartirish uchun birini bosing; keyingi barcha yuklamalar uchun shunday qoladi.\n• Izoh (dastlab yoniq): har bir yuklama ostida \"@{username} orqali\" qatori. Yana: /caption on yoki /caption off.\n• Siqilmagan rejim (dastlab o'chiq). Yoniq: fayllar asl sifatida, hujjat ko'rinishida keladi, Telegram ularni siqmaydi — lekin ochilmaguncha chatda ko'rinmaydi va ijro etilmaydi. O'chiq: chatda ko'rinadigan rasm va video bo'lib keladi, Telegram ularni siqadi. Yana: /lossless on yoki /lossless off. Faqat bitta yuklama uchun uning ostidagi 📄/🖼 tugmasidan foydalaning.\n{large}\nMisol: /lossless on yuboring, keyin Instagram havolasini: rasmlar to'liq sifatda, fayl bo'lib keladi."
        ),
        "helppage_settings_large": "• Katta fayllar (dastlab o'chiq). Yoniq: {free_mb} MB dan katta yuklama ham {max} MB gacha olinadi va ⚡MumuCredits evaziga fayl sifatida yuboriladi — 100 MB gacha ⚡{first}, {max} MB uchun ⚡{top} — fayl yetib kelgandan keyingina yechiladi. O'chiq: {free_mb} MB dan kattasi rad etiladi va hech narsa yechilmaydi. Faqat shaxsiy chatda.",
        "privacy_feedback_heading": "/feedback yuborilganda:",
        "privacy_feedback": (
            "U operatorga bot nomi va tanlangan til bilan yetib boradi — ism, username yoki ID raqamisiz. Javob yozib bo'lmaydi. Nusxasi 30 kun saqlanadi."
        ),
        "start_greeting": (
            "Salom! Havola yuboring (Instagram, TikTok, Pinterest, Reddit yoki Twitter/X) — u shu yerning o'zida yuklab beriladi.\n\n"
        ),
        "help_text": "Istalgan vaqt havola yuboring — buyruq kerak emas:\n  - Instagram: reels, rasmlar, butun karusel\n  - TikTok: suv belgisiz video va rasm-slaydlar\n  - Twitter/X: video va rasmlar yoki matnli post rasmi\n  - Pinterest: pin, asl o'lchamda\n  - Reddit: media yoki matnli post rasmi\n\nAlbom ostida: 📄 PDF rasmlarni bitta PDF ga jamlaydi, 🗜 ZIP hammasini bitta arxivga soladi.\n\nBa'zi videolar uchun avval sifat tanlanadi yoki faqat ovozi olinadi.\n\nBoshqa istalgan chatda yoki kanal posti ostidagi izohlarda: @{username}, bo'sh joy va havolani yozing, keyin chiqqan natijani bosing.\n\nBuyruqlar:\n/settings - izoh, sifat va katta fayllar (48 MB dan katta, ⚡ evaziga)\n/disclaimer - fayllar ostidagi mualliflik huquqi izohi: ko'rish yoki o'chirish\n/channels - kanallar: havolali har bir postga video qo'yiladi\n/caption on|off - \"via @{username}\" yozuvi\n/lossless on|off - fayllarni siqilmagan holda olish\n/cancel - yuklab olishni yoki joriy amalni to'xtatish\n/feedback - botlar operatoriga yozish (anonim)\n/donate - server xarajatlariga yordam (ixtiyoriy)\n/balance - ⚡MumuCredits\n/paysupport - to'lov bilan muammo\n/en, /uz, /rus - tilni almashtirish (yoki /language)\n/privacy - nimalar saqlanadi\n/terms - botdan nima uchun foydalanish mumkin\n/deletemydata - saqlangan barcha ma'lumotlarni o'chirish\n/start - boshidan boshlash\n/fullhelp - shu qo'llanma (/help - qisqasi)\n\n⚠️ To'lovlar qaytarilmaydi — Stars qaytarilMAYDI, ⚡MumuCredits'ni yechib olib BO'LMAYDI.\n\n",
        "caption_state_on": "YONIQ",
        "caption_state_off": "O'CHIQ",
        "settings_heading": "⚙️ Sozlamalar. O'zgartirish uchun bosing.",
        "caption_status": "Izoh hozir {state}.",
        "caption_turned": 'Fayl izohi endi {state}.',
        "caption_toggle_answer": 'Izoh endi {state}.',
        "lossless_state_on": "YONIQ",
        "lossless_state_off": "O'CHIQ",
        "lossless_status": "Siqilmagan rejim {state}.\n\nYONIQ: fayllar asl holida keladi — siqilmaydi, lekin chatda ko'rinmaydi.\nO'CHIQ: chatda ko'rinadigan rasm va video, Telegram siqadi.",
        "lossless_turned": 'Siqilmagan holda yuklash endi {state}.',
        "lossless_toggle_answer": 'Siqilmagan rejim endi {state}.',
        "large_state_on": "YONIQ",
        "large_state_off": "O'CHIQ",
        "large_status": "📦 Katta fayllar {state}.\n\nYONIQ: {free} MB dan katta, {max} MB gacha yuklamalar fayl bo'lib keladi — 100 MB gacha ⚡{per}, {max} MB uchun ⚡{top}. MumuCredits fayl yetib kelgandan keyingina yechiladi.\nO'CHIQ: {free} MB dan kattasi rad etiladi; hech narsa yechilmaydi.",
        "large_toggle_answer": "Katta fayllar: {state}.",
        "large_files_turned_on": "📦 Katta fayllar yoqildi. Havolani qayta yuboring — 100 MB gacha ⚡{per}, fayl yetib kelgach yechiladi. O'chirish: /settings",
        "large_files_turn_on_button": "📦 Katta fayllarni yoqish",
        "large_files_off": "📦 Bu fayl {free} MB dan katta. Pastda (yoki /settings da) katta fayllarni yoqing, keyin havolani qayta yuboring — 100 MB gacha ⚡{per}.",
        "large_files_private_only": "📦 Bu fayl {free} MB dan katta. Bunday fayllar faqat bot bilan shaxsiy chatda yuboriladi — havolani o'sha yerga tashlang.",
        "large_files_no_credit": "📦 Bu fayl {free} MB dan katta, narxi kamida ⚡{per}, balansda esa ⚡{balance} bor. /donate orqali to'ldiring, keyin havolani yana yuboring.",
        "large_files_fetching": "📦 {free} MB dan katta — katta fayl sifatida olinmoqda.",
        "large_files_too_big": "📦 Bu faylni yuborib bo'lmaydi: u {max} MB dan katta (Telegram ruxsat beradigan eng ko'p hajm) yoki {minutes} daqiqadan uzun. Qisqaroq videoni sinab ko'ring.",
        "large_files_short": "📦 Fayl {mb} MB (⚡{price}), balansda esa ⚡{balance}, shuning uchun hech narsa yechilmadi. /donate bilan to'ldiring va havolani qayta yuboring.",
        "large_files_sending": "📦 {mb} MB tayyor. Yuboryapman...",
        "large_files_send_failed": "📦 Fayl olindi, lekin yuborib bo'lmadi. ⚡{price} qaytarildi — balans ⚡{balance}.",
        "large_files_charged": "📦 {mb} MB yuborildi. Buning uchun ⚡{price} yechildi — balans endi ⚡{balance}.",
        "large_free_line": "Bepul katta yuklamalar: haftasiga {count} ta, {max} MB gacha istalgan hajm, hech narsani yoqish shart emas. Ishlatilmagani saqlanadi, bir vaqtda {keep} tagacha; {big} MB dan kattasi ikkita hisoblanadi.",
        "large_status_free": "Hozirgi bepul katta yuklamalar: {left}. Har dushanba 00:00 UTC da yana {count} ta, bir vaqtda {keep} tagacha.",
        "large_files_free_week": "📦 Bu haftada hamma uchun umumiy bepul katta yuklamalar tugadi. Ular dushanba kuni 00:00 UTC da qaytadan boshlanadi, ishlatilmaganlari saqlanadi.",
        "large_files_sent_free_big": "📦 {mb} MB bepul yuborildi. {big} MB dan kattasi ikkita bepul yuklama hisoblanadi; qoldi: {left}.",
        "large_files_sent_free": "📦 {mb} MB bepul yuborildi. Qolgan bepul katta yuklamalar: {left}.",
        "large_files_send_failed_free": "📦 Fayl olindi, lekin yuborib bo'lmadi. Hech narsa yechilmadi, bepul yuklama ham saqlanib qoldi.",
        "download_credit_caption": "⬇️ @{username} orqali",
        "downloading": "Yuklanmoqda...",
        "queued": "⏳ Boshqa fayl yuklanmoqda — bunisi birozdan keyin boshlanadi.",
        "download_queue_full": "{count} ta havola allaqachon yuklanmoqda. Ulardan biri kelgach, yana yuboring.",
        "download_short_on_space": 'Hozir vaqtinchalik joy yetishmayapti — havolani bir necha daqiqadan keyin qayta yuboring.',
        "restarting_send_again": "🔄 Bot yangilanmoqda — bir necha soniyadan keyin qayta yuboring.",
        "gift_granted": "🎁 Mumu botlari 100 foydalanuvchidan oshdi — rahmat! {amount} ta bepul ⚡MumuCredits qo'shildi, {date} gacha amal qiladi: {convert} da taxminan {conversions} ta pullik konvertatsiya yoki {download} da katta fayllar. /balance",
        "credit_updated": "🎁 Balans {before} ⚡ dan {after} ⚡ ga yangilandi!",
        "gift_claimed": "🎁 Sovg'a: {amount} ta bepul ⚡MumuCredits — Mumu botlari {users} foydalanuvchidan oshdi, rahmat!\n{date} (UTC) gacha amal qiladi: {convert} da taxminan {conversions} ta pullik konvertatsiya yoki {download} da katta fayllar.\n/balance",
        "gift_offer": "🎁 Mumu botlari {users} foydalanuvchidan oshdi: hammaga bir martalik {amount} ta bepul ⚡MumuCredits.\nUni {claim_by} gacha (UTC) quyidagi tugma yoki /gift orqali oling. Uni {spend_by} gacha ishlatish mumkin.",
        "gift_claim_button": "🎁 {amount} ⚡ ni olish",
        "gift_already_had": "🎁 Bu sovg'a allaqachon olingan: har bir kishiga bittadan. /balance",
        "gift_not_open": "🎁 Hozir olinadigan sovg'a yo'q.",
        "download_failed": "Buni yuklab bo'lmadi: {error}\n\nQayta urinib ko'rish mumkin — bir daqiqadan keyin havolani yana yuboring.",
        "download_blocked": "🚫 Sayt botni qaytardi — havolada muammo yo'q. Birozdan keyin urinib ko'ring.",
        "download_missing": "🔍 Bu post topilmadi — o'chirilgan yoki yopiq bo'lishi mumkin.",
        "download_too_big": '📦 Bu fayl Telegram ruxsat beradigan hajmdan katta. Qisqaroq video sinab ko‘ring.',
        "download_all_routes_failed": "😕 Bo'lmadi. Bir daqiqadan keyin urinib ko'ring — takrorlanaversa, muammo saytda, havolada emas.",
        "fetching": "Olinmoqda...",
        "reddit_fetch_failed": "Bu Reddit postini olib bo'lmadi: {error}",
        "twitter_fetch_failed_link": "Hozircha bu post mazmunini olib bo'lmadi — mana havola: {url}",
        "unrecognized_message": "Bu havola qo'llab-quvvatlanmaydi. Instagram, TikTok, Pinterest, Reddit yoki X havolasini yuboring yoki /help ni ko'ring.",
        "redeliver_as_file": "📄 Siqilmagan fayl sifatida olish",
        "redeliver_as_compressed": "🖼 Siqilgan holda olish",
        "redeliver_expired": "Bu tugmaning muddati o'tgan — havolani qayta yuboring.",
        "album_delivered": "Yuqorida {count} ta fayl.",
        "merge_too_big": "📦 Bitta fayl uchun juda ko'p ({items} ta fayl, {mb} MB gacha). Hammasi yuqoridagi chatda.",
        "merge_picture_too_big": "📦 Rasmlardan biri PDF uchun juda katta ({mp} MP dan ortiq). Rasmlar yuqoridagi chatda.",
        "merge_no_photos": "📄 PDF uchun kamida ikkita rasm kerak. Fayllar yuqoridagi chatda.",
        "merge_failed": "😕 Ularni bitta faylga jamlab bo'lmadi. Yuqoridagi fayllar joyida — qayta urinish uchun havolani yana yuboring.",
        "unknown_command": "Bunday buyruq yo'q. Bot nimalar qila olishini bilish uchun /help yuboring.",
        # 2.2.0: the quality picker and group chats (bot.py).
        "quality_paid_note": '⚡ — {free} MB dan katta: ⚡MumuCredits bilan pullik (/settings, katta fayllar).',
        "copyright_note": "<i>Bu material mualliflik huquqi bilan himoyalangan bo'lishi mumkin. Agar u kimningdir huquqlarini buzsa, xabar bering: <a href=\"{url}\">batafsil va aloqa</a>.</i>",
        "copyright_note_plain": "<i>Bu material mualliflik huquqi bilan himoyalangan bo'lishi mumkin.</i>",
        "note_on": "📄 Bu chatga yuborilgan har bir fayl ostida shu izoh turadi:\n\n{note}\n\nHar bir fayl havolasini yuborgan odamning so'rovi bilan yuklab olinadi va undan qanday foydalanish hamda uni kimga ulashish uchun o'sha odam javobgar — izoh bo'lsa ham, bo'lmasa ham.\n\nBu chatda izoh o'chirilsinmi?",
        "note_on_group": "📄 Bu guruhga yuborilgan har bir fayl ostida shu izoh turadi:\n\n{note}\n\nHar bir fayl havolasini yuborgan odamning so'rovi bilan yuklab olinadi va undan qanday foydalanish hamda uni kimga ulashish uchun o'sha odam javobgar — izoh bo'lsa ham, bo'lmasa ham.\n\nBu guruhda izoh o'chirilsinmi?",
        "note_off": "📄 Bu chatda mualliflik huquqi haqidagi izoh o'chirilgan ({since} dan beri).\n\nHar bir fayl baribir havolasini yuborgan odamning so'rovi bilan yuklab olinadi va undan qanday foydalanish hamda uni kimga ulashish uchun o'sha odam javobgar.",
        "note_off_group": "📄 Bu guruhda mualliflik huquqi haqidagi izoh o'chirilgan ({since} dan beri).\n\nHar bir fayl baribir havolasini yuborgan odamning so'rovi bilan yuklab olinadi va undan qanday foydalanish hamda uni kimga ulashish uchun o'sha odam javobgar.",
        "note_button_off": "Ha, o'chirilsin",
        "note_button_keep": "Yo'q, qolsin",
        "note_button_on": "Izohni qayta yoqish",
        "note_turned_off": "Izoh o'chirildi.",
        "note_turned_on": "Izoh qayta yoqildi.",
        "note_kept": "Izoh qoldi.",
        "note_admins_only": "Buni faqat guruh adminlari o'zgartira oladi.",
        "note_settings_line": "📄 Fayllar ostidagi mualliflik huquqi izohi: {state}.",
        "note_settings_button": "📄 Mualliflik huquqi izohi",
        "group_cmd_disclaimer": "Fayllar ostidagi mualliflik huquqi izohi (adminlar)",
        "inline_hint": "Post havolasini qo'shing",
        "inline_not_here": "Inline rejimda mavjud emas",
        "inline_limit": "Hozircha chegaraga yetildi — batafsil botda",
        "inline_send_title": "⬇️ Shu postni bu yerga yuborish",
        "inline_send_about": "Havola birozdan keyin video yoki rasmga aylanadi",
        "inline_kept_about": "Tayyor: darhol yuboriladi",
        "inline_fetching": "⏳ Yuklanmoqda…",
        "inline_album": "{count} tadan 1-si. Butun albom: @{username}",
        "quality_choose": "Sifatni tanlang:",
        "quality_choose_or_sound": "Sifatni tanlang yoki faqat ovozini oling:",
        "quality_audio": "🎵 Faqat ovoz",
        "quality_size": "{mb} MB",
        "quality_more_button": '🎵 MP3 · ✂️ Kesish · boshqalar ↗️',
        "quality_expired": "Bu tugmalarning muddati o'tgan — havolani qaytadan yuboring.",
        "group_hello": "👋 Salom! Bu yerga Instagram, TikTok, Pinterest, Reddit yoki X havolasini yuboring — video shu yerga keladi.\n\n/settings — bu yerda nima va qanday yuklanadi.",
        "group_cant_see": "⚠️ Hozir bot faqat o'ziga yozilgan xabarlarni ko'radi. Odamlar yuborgan havolalarni ko'rishi uchun botni guruh admini qiling.",
        "group_settings_text": "⚙️ Bot bu guruhda nima qiladi — o'zgartirish uchun bosing.\n\nSifat sayt tanlov bergan joyda ishlaydi; boshqa havolalar sayt qanday bersa, shunday keladi. {free} MB dan katta fayllar guruhlarda yuborilmaydi. Havolani yuborgan kishi xayriya qilmagan bo'lsa, videolar {height}p va {minutes} daqiqagacha keladi.",
        "group_on": '✅ Havolalarni yuklayapman',
        "group_paused": "⏸ To'xtatilgan — davom ettirish uchun bosing",
        "group_other_videos": '🎬 Boshqa video saytlar',
        "group_quality_best": 'Avto',
        "group_quality_best_available": "🏆 Eng yuqori sifat (fayl sifatida)",
        "quality_best_button": '🏆 Eng yuqori sifat · {quality} · {size}',
        "quality_best_note": "🏆 Eng yuqori sifat: mavjud eng yuqori o'lcham, kadr tezligi va ovoz sifati, imkon qadar kam siqilgan holda. Faqat fayl sifatida yuboriladi.",
        "details_button": "ℹ️ Ma'lumot",
        "details_mbps": "{rate} Mbit/s",
        "details_kbps": "{rate} kbit/s",
        "details_no_sound": "🔇 Ovozsiz",
        "group_as_video": '📹 Video sifatida',
        "group_as_file": '📄 Fayl sifatida',
        "group_credit_on": '🏷 Bot nomi yozuvi: yoqilgan',
        "group_credit_off": "🏷 Bot nomi yozuvi: o'chirilgan",
        "group_anyone": "🔓 Har kim o'zgartira oladi",
        "group_admins_only": "🔒 Faqat adminlar o'zgartiradi",
        "group_who_adder": "🔑 Adminlar va botni qo'shgan kishi o'zgartiradi",
        "group_admins_alert": "Buni faqat guruh adminlari o'zgartira oladi.",
        "group_adder_alert": "Buni faqat guruh adminlari va botni qo'shgan kishi o'zgartira oladi.",
        "group_locked_alert": "Buni guruh admini belgilagan, shuning uchun faqat admin o'zgartira oladi.",
        "group_saved": 'Saqlandi ✅',
        "channel_hello": "✅ Bot endi “{title}” kanalida. U yerdagi post havolali matn bo'lsa, videosi yoki rasmlari o'sha postning o'ziga qo'yiladi, matn esa izoh bo'ladi. Tafsilotlar quyida; /channels buni qayta ochadi.",
        "channel_settings_text": "⚙️ Bot “{title}” kanalida nima qiladi — o'zgartirish uchun bosing.\n\nBitta postga bitta rasm yoki video va 1024 belgigacha izoh sig'adi. Havola bir nechta fayl bersa, ular post matni bilan yangi post qilib joylanishi, havolali post esa o'chirilishi mumkin. Matni uzunroq post o'zgarmaydi. Sifat sayt tanlov bergan joyda ishlaydi. {free} MB dan katta fayllar kanallarga yuborilmaydi. Botni qo'shgan kishi xayriya qilmagan bo'lsa, videolar {height}p va {minutes} daqiqagacha keladi.",
        "channel_needs_rights": "⚠️ Buning uchun u yerda botga quyidagi admin huquqlari kerak: {rights}.",
        "channel_right_edit": "Boshqalarning xabarlarini tahrirlash",
        "channel_right_post": "Xabar joylash",
        "channel_right_delete": "Boshqalarning xabarlarini o'chirish",
        "channel_repost_on": "🔁 Bir nechta fayl: yangi post, havolali post o'chiriladi",
        "channel_repost_off": "🔁 Bir nechta fayl: post o'zgarmaydi",
        "channels_none": "Bot shu hisob boshqaradigan birorta kanalda yo'q. Botni kanalga “Boshqalarning xabarlarini tahrirlash” huquqi bilan admin qilib qo'shing — havolali har bir postga video qo'yiladi.",
        "channels_pick": "Qaysi kanal?",
        "channel_admins_alert": "Buni faqat o'sha kanal adminlari o'zgartira oladi.",
        "channel_gone": "Bot endi o'sha kanalda emas.",
    },
    "ru": {
        "transfer_waiting": "⏳ Сейчас переносится другой большой файл. Этот начнётся сразу после.",
        "quota_hour": (
            "Достигнут предел: {limit} загрузок в час (использовано {used}). Следующая — примерно через {minutes} мин."
        ),
        "quota_day": (
            "Достигнут дневной предел: {limit} загрузок (использовано {used}). Снова можно примерно через {minutes} мин."
        ),
        "quota_donor_hint": (
            "Нужно больше? У премиум-пользователей лимит навсегда намного выше. Любое пожертвование делает премиум-пользователем: /donate"
        ),
        "flood_wait": "Слишком быстро — подождите около {seconds} с и продолжайте.",
        "sibling_blurb": "Тоже часть этой семьи ботов, смотрите ниже \U0001f447",
        "donation_nudge": (
            "💙 Бот пригодился? /donate помогает с расходами на хостинг, а любое пожертвование навсегда открывает более высокое качество. Совершенно необязательно."
        ),
        "donate_unknown_currency": 'Неизвестная валюта "{currency}" — попробуйте xtr или usd.',
        "donate_currency_not_configured": "Пожертвования в {currency} на этом боте пока не настроены — попробуйте Stars.",
        "donate_invalid_amount": "Это некорректная сумма — попробуйте, например, /donate 500 или /donate 5 usd.",
        "donate_prompt": (
            "Спасибо за желание помочь с расходами на хостинг.\n\nЛюбое пожертвование навсегда открывает* более высокое качество и большие файлы.\n\n{credit}\n\n*Большие файлы и более высокое качество станут доступны, но за них всё равно могут попросить MumuCredits"
        ),
        "donate_prompt_premium": "Спасибо за желание помочь с расходами на хостинг.\n\nУ этого аккаунта уже премиум: более высокое качество и большие файлы в {download} открыты* навсегда.\n\n{credit}\n\n*Большие файлы и более высокое качество станут доступны, но за них всё равно могут попросить MumuCredits",
        "donate_custom_button": "✏️ Другое {symbol}",
        "donate_too_many_stars": "Это очень много звёзд! Пусть будет меньше {max} ⭐ за одно пожертвование.",
        "donate_out_of_range": "Пожертвования в {currency} должны быть в диапазоне от {lo} до {hi} {symbol}.",
        "donate_invoice_title": "Поддержать хостинг",
        "donate_invoice_description": "Помогает оплачивать хостинг и добавляет {credited} ⚡MumuCredits.",
        "donate_invoice_label": "Вклад в хостинг",
        "donate_invoice_description_fiat": 'Разовое добровольное пожертвование на хостинг. Спасибо!',
        "donate_prompt_credit": "Каждая пожертвованная звезда превращается в MumuCredits. Следующие {left} звёзд дают в {mult} раза больше обычного: по {each} MumuCredits за звезду, как бонус.",
        "donate_prompt_credit_first": "Каждая пожертвованная звезда превращается в MumuCredits. Первые {left} звёзд дают в {mult} раза больше обычного: по {each} MumuCredits за звезду, как бонус.",
        "donate_prompt_credit_base": "Каждая пожертвованная звезда превращается в {rate} MumuCredits.",
        "donate_invoice_error": "⚠️ Telegram не смог создать этот счёт: {error}",
        "stars_unit": "Stars (звёзды)",
        "donate_custom_ask": "Сколько {unit} пожертвовать? Ответьте числом.",
        "donate_invalid_amount_retry": "Это некорректная сумма — отправьте /donate, чтобы попробовать снова.",
        "donate_thanks": "🙏 Спасибо за {amount} ⭐ — это по-настоящему ценно!",
        "topup_thanks": "🙏 Спасибо за {stars} ⭐!\n\nНачислено {total} ⚡MumuCredits. На балансе {balance} ⚡.",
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
        "balance_empty_hint": "/donate добавит MumuCredits в любой момент.",
        "bot_short_description": (
            "Пришлите ссылку на пост в Instagram, TikTok, Pinterest, Reddit или X."
        ),
        "bot_description": (
            "Пришлите ссылку на открытый пост — вернётся сам файл. Команда не нужна.\n"
            "\n"
            "Instagram, TikTok, Pinterest, Reddit и X. Карусель приходит целиком, а текстовый "
            "пост возвращается аккуратной карточкой.\n"
            "\n"
            "Бот достаёт то, что и так открыто, — это не обход закрытого аккаунта. Английский, "
            "узбекский и русский. /privacy — что бот хранит."
        ),
        # ---- shared policy keys (/privacy, /terms, /deletemydata) ----
        "privacy_heading": "🔒 Конфиденциальность",
        "privacy_kept_heading": "Что бот хранит:",
        "privacy_stored": (
            "• Telegram ID, язык, настройки подписи и качества, сколько осталось бесплатных больших загрузок\n• где пометка об авторском праве отключена через /disclaimer: чат, кто подтвердил и когда\n• ссылки: каждая — пока скачивается, затем последние пять (с разрешением, кодеками и размером отправленного файла — для кнопки ℹ️ Подробнее) и последние пять, для которых спрашивалось качество (с названием видео), — для их кнопок; удаляются через 12 часов без использования бота\n• последняя загрузка — 10 минут, для её кнопок и повторной отправки той же ссылки; следующая ссылка, /deletemydata или перезапуск удаляют её раньше, дольше 12 часов она не хранится\n• ID файлов Telegram уже отправленных постов — по зашифрованному имени поста, а не по тому, кто просил, чтобы отправить пост снова без скачивания; не реже раза в 12 часов проверяется, что пост ещё открыт, неиспользуемые удаляются через 90 дней; когда /refresh последний раз скачал пост заново — под таким же именем, 2 дня\n• какие большие файлы уже получены, под таким же именем, чтобы та же ссылка снова ничего не расходовала; 90 дней\n• одна запись на загрузку, только время — для дневного лимита; удаляется через 2 дня\n• время каждого использования бота — чтобы считать пользователей\n• дневное число нажатий кнопок по всему боту, не по людям\n• дневные итоги по всему боту, не по людям: ссылки по сайтам и видам медиа, размеры, время и сколько больше всего использовал один аккаунт, без указания чей\n• пожертвования: сумма и ID платежа в Telegram\n• то, что бот сейчас делает в чате, пока это не закончится\n• в группе: её ID, /settings и ID того, кто добавил бота, пока бот в ней. Он ищет ссылки в каждом сообщении и ничего не хранит из остальных; скачанная ссылка считается ссылкой отправителя (запись лимита и последняя загрузка на 10 минут)\n• в канале, где бот админ: его ID, настройки, язык подписи бота и ID того, кто добавил бота, пока бот в нём. Он ищет ссылки в новых постах и ничего из них не хранит; медиа вставляется в сам пост, ничей лимит не расходуется\n\nВ остальном медиа не хранятся: скачиваются, отправляются и удаляются."
        ),
        "privacy_problems_heading": "Когда что-то ломается:",
        "privacy_problems": "Каждая ошибка записывается без чьих-либо данных: код, номер инцидента, время и версия бота.\n\nПод сбоем, неудавшимся /deletemydata или /feedback, или ошибкой, которая повторяется в одном чате снова и снова, «Отправить подробности» прикрепляет к этому инциденту Telegram ID, @username, язык и тип чата (личный или группа) — только после нажатия «Отправить». Сообщения и файлы — никогда. Это стирается через 30 дней или сразу через /deletemydata. Записи об ошибках удаляются через 180 дней.",
        "privacy_seen_by_heading": "Кто ещё это видит:",
        "privacy_seen_by": (
            "• Telegram, через который идут все сообщения\n• хостинг-провайдер и база данных бота"
        ),
        "privacy_others": (
            "• сайт по ссылке и запасные сервисы загрузки, которыми пользуется бот. Они получают ссылку и видят сервер бота, а не отправителя; что они записывают — по их собственным правилам"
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
        "terms_specific": (
            "Загрузки: только то, что уже открыто, — это не способ попасть в закрытые аккаунты. Скачивание не передаёт никаких прав; что делать со скачанным — вопрос между скачавшим, правообладателем и законом. У каждого есть дневной лимит, чтобы бот оставался доступен всем."
        ),
        "terms_money": "Деньги: /donate добровольный и помогает оплачивать хостинг. Любая сумма, один раз, навсегда делает премиум-пользователем: более высокое качество, более длинные видео и большие лимиты в DownloaderBot (к Telegram Premium это не относится). Stars также превращаются в ⚡MumuCredits: 2 ⚡ за ⭐, или 6 за первые 50 Stars. Купленные не сгорают, подаренные — сгорают. Платежи окончательны: Stars НЕ возвращаются, MumuCredits НЕЛЬЗЯ вывести — кроме платежа, который не удалось превратить в MumuCredits, он возвращается автоматически. Платежи проводит Telegram; бот не видит номер карты. Проблемы: /paysupport",
        "terms_no_warranty": (
            "Без гарантий: бота бесплатно ведёт один человек, он может тормозить, ошибаться или отключиться без предупреждения. Храните копии важного у себя."
        ),
        "policy_full_text": "Полный текст: {url}",
        "policy_contact": "Вопросы, жалобы или запрос по данным: {contact}",
        "delete_data_confirm": "⚠️ Будет стёрто всё, что бот хранит об этом аккаунте. Отменить будет нельзя.",
        "delete_data_consequences": "Удалятся язык, настройки, записи о загрузках и сохранённая последняя загрузка; дневной лимит сбросится. Более старое никогда не хранилось.\n\nПлатёжные записи останутся без username — на случай споров об оплате. баланс MumuCredits тоже останется.",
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
        "cancel_button_donation": "💸 Сумма пожертвования",
        "cancel_item_donation": "запрошенная сумма пожертвования",
        "cancel_item_large": "скачивание большого файла",
        "cancel_item_download": "скачивание",
        "cancel_button_large": "📦 Большой файл",
        "large_files_cancelled": "❌ Скачивание большого файла отменено. Ничего не списано.",
        "large_files_sent_again": "📦 {mb} МБ, отправлено снова. Ничего не израсходовано.",
        "again_kept": "Ничего не израсходовано.",
        "again_no": "✖️ Отмена",
        "again_go": "✅ Продолжить",
        "again_paid": "⚠️ Это действие израсходует MumuCredits: минимум ⚡{per}.",
        "again_free": "⚠️ Это действие израсходует бесплатную загрузку (осталось: {left}).",
        "progress_downloading": "📥 Скачивается…",
        "progress_sending": "📤 Отправляется…",
        "progress_sizes": "{done} из {total} МБ",
        "progress_so_far": "пока {done} МБ",
        "progress_left": "осталось примерно {left}",
        "free_limits_over": "📦 Это видео больше того, что бесплатно: до {height}p и {minutes} минут. Премиум-пользователям более высокое качество и более длинные видео открыты навсегда. Любое пожертвование делает премиум-пользователем: /donate",
        "free_limits_or_credit": "Его можно получить и за ⚡MumuCredits, от ⚡{per}: включите большие файлы кнопкой ниже (или в /settings) и пришлите ссылку снова.",
        "free_limits_no_credit": "Его можно получить и за ⚡MumuCredits, от ⚡{per}, но на балансе ⚡{balance}.",
        "free_limits_fetching": "📦 Больше {height}p или {minutes} минут — скачивается как большая загрузка.",
        "large_files_this_one_free": "Эта загрузка бесплатна; после неё останется бесплатных больших загрузок: {left}.",
        "large_files_this_one_paid": "⚡{per} до 100 МБ, списывается, когда файл придёт.",
        "large_files_cancel_note_free": "⚠️ /cancel остановит её, но бесплатная загрузка будет использована.",
        "large_files_cancel_note": "⚠️ /cancel остановит её, но ⚡MumuCredits не вернутся (минимум ⚡{per}).",
        "large_files_cancelled_free": "❌ Скачивание большого файла отменено. Бесплатная загрузка использована; осталось: {left}.",
        "large_files_cancelled_charged": "❌ Скачивание большого файла отменено. ⚡{price} не возвращаются — на балансе ⚡{balance}.",
        "quality_limited_note": "⚡ — больше {free} МБ, {height}p или {minutes} минут: большая загрузка, за ⚡MumuCredits (/settings, большие файлы). Премиум-пользователям более высокое качество и более длинные видео открыты навсегда; любое пожертвование делает премиум-пользователем: /donate.",
        "helppage_download_limits": "Премиум-пользователи — все, кто хотя бы раз пожертвовал любую сумму через /donate (к Telegram Premium это не относится). Им навсегда открыты видео до 1080p и более длинные, с любого сайта. Для остальных видео больше {height}p или {minutes} минут считается большой загрузкой. Если сайт даёт только одно качество, видео приходит как есть.",
        "refresh_how": "↩️ /refresh работает ответом на сообщение со ссылкой: тогда пост скачивается заново, а не отправляется из сохранённой копии. Раз в сутки для каждого поста.",
        "refresh_too_soon": "🔄 Этот пост уже был скачан заново меньше суток назад, поэтому отправляется та, самая свежая копия. Следующее обновление возможно примерно через {hours} ч.",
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
            "Как это устроено:\n\n• Пришлите ссылку — придёт то, что по ней, команда не нужна. Instagram, TikTok, X, Pinterest и Reddit.\n• В любом другом чате или под постом канала: напишите @{username}, пробел и ссылку.\n• /settings: подпись, качество файлов и большие файлы (больше 48 МБ, за ⚡).\n• Идеи или проблемы: /feedback\n\nОсновные команды: /settings · /balance · /cancel\nВсе команды: полное руководство, ниже или /fullhelp.\n\n"
        ),
        "help_full_button": "📖 Полное руководство",
        "help_brief_button": "↩️ Кратко",
        "help_page_everything": "Полное руководство: /fullhelp",
        "help_page_gone": "Этой страницы справки больше нет. Отправьте /help.",
        "help_btn_download": "🔗 Отправка ссылки",
        "helppage_download": (
            "🔗 Отправка ссылки — как устроено скачивание\n\nПришлите ссылку на пост — команда не нужна, — и придёт то, что в нём:\n  - Instagram: рилсы, фото, карусели целиком\n  - TikTok: видео без водяного знака, фото-слайдшоу\n  - Twitter/X: видео и фото или аккуратная картинка текстового поста\n  - Pinterest: пин в полном размере\n  - Reddit: медиа из медиапоста или картинка текстового поста\n\n{quota}\n• Загрузка засчитывается, когда начинается, даже если потом не удалась. Кнопка 📄/🖼 и кнопки 📄 PDF / 🗜 ZIP под доставкой — тоже по одной загрузке. Та же ссылка, отправленная снова, пока она ещё скачивается, получает 👌 и не засчитывается; отправленная снова позже, она тоже не засчитывается, пока файл есть у бота. /cancel останавливает всё, что в пути.\n• У одного человека в пути одновременно может быть до {waiting} ссылок; скачивается по {at_once} за раз, остальные ждут очереди.\n\n{limits}\n\nРазмер: бесплатно до {free_mb} МБ. {large}\n\nПод доставкой:\n• «📄 Получить несжатым файлом» (или «🖼 Получить сжатым») присылает тот же пост ещё раз в другом качестве; каждая кнопка срабатывает один раз.\n• Под альбомом: 📄 PDF собирает его фото в один PDF, 🗜 ZIP — всё в один архив. До {merge_items} файлов и {merge_mb} МБ.\n• /refresh ответом на ссылку: пост скачивается заново, а не отправляется из сохранённой копии — для поста, который с тех пор изменился. Раз в сутки для каждого поста.\n• /settings: подпись, качество и большие файлы.\n\nПример: пришлите ссылку TikTok вроде https://www.tiktok.com/@name/video/123 — видео придёт без водяного знака."
        ),
        "helppage_download_quota": "Бесплатно — до {per_day} загрузок за любые 24 часа и до {per_hour} за любой час. Счёт идёт назад от текущего момента и не обнуляется в полночь. При достижении лимита бот сообщит, когда освободится следующая загрузка. У премиум-пользователей навсегда {donor_day} в день и {donor_hour} в час.",
        "helppage_download_quota_off": "Бесплатно.",
        "helppage_download_large": "Больше — до {max} МБ — только если включить большие файлы в /settings, в личном чате: ⚡{first} до 100 МБ, каждые следующие 100 МБ дешевле ({max} МБ — ⚡{top}). ⚡ списывается, только когда файл уже скачан, и никогда — если не вышло. /cancel останавливает скачивание большого файла, но ⚡ или использованная бесплатная загрузка не возвращаются; если сбой на стороне бота, возвращается всё. Та же ссылка, отправленная тем же человеком снова, ничего не расходует, пока файл есть у бота; для остальных цена та же. Если файл нужно скачать заново (так делает /refresh), бот спросит, прежде чем что-то списать.",
        "helppage_download_large_off": "Больше — не принимаю.",
        "helppage_settings": (
            "⚙️ /settings — в каком виде приходят загрузки\n\n/settings показывает переключатели и как они стоят. Нажмите любой, чтобы изменить; так и останется для всех следующих загрузок.\n• Подпись (сначала вкл): строка «через @{username}» под каждой загрузкой. Ещё: /caption on или /caption off.\n• Режим без потерь (сначала выкл). Вкл: загрузки приходят файлом, ровно такими, как в источнике, без сжатия Telegram, — но не проигрываются в чате, пока их не открыть. Выкл: приходят фото и видео, которые играют прямо в чате, сжатые Telegram. Ещё: /lossless on или /lossless off. Только для одной загрузки — кнопка 📄/🖼 под ней.\n{large}\nПример: отправьте /lossless on, потом ссылку на Instagram — фото придут файлами, в полном качестве."
        ),
        "helppage_settings_large": "• Большие файлы (сначала выкл). Вкл: загрузка больше {free_mb} МБ всё равно скачивается, до {max} МБ, и приходит файлом за ⚡MumuCredits — ⚡{first} до 100 МБ, ⚡{top} за {max} МБ, — списывается, только когда файл уже скачан. Выкл: всё больше {free_mb} МБ отклоняется, и ничего не списывается. Только в личном чате.",
        "privacy_feedback_heading": "После /feedback:",
        "privacy_feedback": (
            "Оно приходит оператору с названием бота и выбранным языком — без имени, username и ID. Ответить на него нельзя. Копия хранится 30 дней."
        ),
        "start_greeting": (
            "Здравствуйте! Пришлите ссылку (Instagram, TikTok, Pinterest, Reddit или Twitter/X) — и всё скачается прямо здесь.\n\n"
        ),
        "help_text": "Присылайте ссылку в любое время — команда не нужна:\n  - Instagram: reels, фото, карусели целиком\n  - TikTok: видео без водяного знака и фото-слайдшоу\n  - Twitter/X: видео и фото или картинка текстового поста\n  - Pinterest: пин в полном размере\n  - Reddit: медиа или картинка текстового поста\n\nПод альбомом: 📄 PDF собирает фото в один PDF, 🗜 ZIP — всё в один архив.\n\nДля некоторых видео сначала предлагается выбрать качество или взять только звук.\n\nВ любом другом чате или в комментариях под постом канала: напишите @{username}, пробел и ссылку, затем нажмите на результат.\n\nКоманды:\n/settings - подпись, качество и большие файлы (больше 48 МБ, за ⚡)\n/disclaimer - пометка об авторском праве под файлами: посмотреть или отключить\n/channels - каналы: видео вставляется в каждый пост со ссылкой\n/caption on|off - подпись \"via @{username}\"\n/lossless on|off - загрузки несжатыми файлами\n/cancel - остановить скачивание или текущее действие\n/feedback - написать оператору ботов (анонимно)\n/donate - помочь с хостингом (необязательно)\n/balance - ⚡MumuCredits\n/paysupport - проблема с оплатой\n/en, /uz, /rus - сменить язык (или /language)\n/privacy - что хранится\n/terms - для чего можно использовать бота\n/deletemydata - удалить все сохранённые данные\n/start - начать сначала\n/fullhelp - это руководство (/help - краткое)\n\n⚠️ Платежи окончательны — Stars НЕ возвращаются, ⚡MumuCredits НЕЛЬЗЯ вывести.\n\n",
        "caption_state_on": "ВКЛ",
        "caption_state_off": "ВЫКЛ",
        "settings_heading": "⚙️ Настройки. Нажмите, чтобы изменить.",
        "caption_status": "Подпись сейчас {state}.",
        "caption_turned": "Подпись к загрузкам теперь {state}.",
        "caption_toggle_answer": "Подпись теперь {state}.",
        "lossless_state_on": "ВКЛ",
        "lossless_state_off": "ВЫКЛ",
        "lossless_status": "Режим без потерь {state}.\n\nВКЛ: загрузки приходят исходными файлами — без сжатия, но без превью в чате.\nВЫКЛ: фото и видео, которые играют в чате, со сжатием Telegram.",
        "lossless_turned": "Загрузка без потерь теперь {state}.",
        "lossless_toggle_answer": "Режим без потерь теперь {state}.",
        "large_state_on": "ВКЛ",
        "large_state_off": "ВЫКЛ",
        "large_status": "📦 Большие файлы {state}.\n\nВКЛ: загрузки больше {free} МБ, до {max} МБ, приходят файлом — ⚡{per} до 100 МБ, ⚡{top} за {max} МБ. Списывается, только когда файл пришёл.\nВЫКЛ: всё больше {free} МБ отклоняется; ничего не списывается.",
        "large_toggle_answer": "Большие файлы: {state}.",
        "large_files_turned_on": "📦 Большие файлы включены. Пришлите ссылку снова — ⚡{per} до 100 МБ, списывается, когда файл придёт. Выключить: /settings",
        "large_files_turn_on_button": "📦 Включить большие файлы",
        "large_files_off": "📦 Этот файл больше {free} МБ. Включите большие файлы кнопкой ниже (или в /settings) и пришлите ссылку снова — ⚡{per} до 100 МБ.",
        "large_files_private_only": "📦 Этот файл больше {free} МБ. Такие файлы приходят только в личном чате с ботом — отправьте ссылку туда.",
        "large_files_no_credit": "📦 Этот файл больше {free} МБ, это стоит минимум ⚡{per}, а на балансе ⚡{balance}. Пополните через /donate и пришлите ссылку ещё раз.",
        "large_files_fetching": "📦 Больше {free} МБ — скачивается как большой файл.",
        "large_files_too_big": "📦 Этот файл отправить нельзя: он больше {max} МБ (предел Telegram) или длиннее {minutes} минут. Попробуйте ролик покороче.",
        "large_files_short": "📦 Файл на {mb} МБ (⚡{price}), а на балансе ⚡{balance}, поэтому ничего не списано. Пополните через /donate и пришлите ссылку снова.",
        "large_files_sending": "📦 {mb} МБ скачано. Отправляю...",
        "large_files_send_failed": "📦 Файл скачан, но отправить его не удалось. ⚡{price} вернулись — на балансе ⚡{balance}.",
        "large_files_charged": "📦 {mb} МБ, отправлено. За это ⚡{price} — на балансе теперь ⚡{balance}.",
        "large_free_line": "Бесплатные большие загрузки: {count} в неделю, любой размер до {max} МБ, включать ничего не нужно. Неиспользованная сохраняется, одновременно до {keep}; одна больше {big} МБ расходует две.",
        "large_status_free": "Бесплатных больших загрузок сейчас: {left}. Каждый понедельник в 00:00 UTC — ещё {count}, одновременно до {keep}.",
        "large_files_free_week": "📦 Общие на всех бесплатные большие загрузки на этой неделе закончились. Новые — с понедельника, 00:00 UTC; неиспользованные сохраняются.",
        "large_files_sent_free_big": "📦 {mb} МБ, отправлено бесплатно. Файл больше {big} МБ расходует две бесплатные загрузки; осталось: {left}.",
        "large_files_sent_free": "📦 {mb} МБ, отправлено бесплатно. Осталось бесплатных больших загрузок: {left}.",
        "large_files_send_failed_free": "📦 Файл скачан, но отправить его не удалось. Ничего не списано, бесплатная загрузка сохранилась.",
        "download_credit_caption": "⬇️ через @{username}",
        "downloading": "Скачивание...",
        "queued": "⏳ Идёт другая загрузка — эта начнётся через мгновение.",
        "download_queue_full": "Уже {count} ссылок в работе. Присылайте ещё, когда какие-то придут.",
        "download_short_on_space": 'Сейчас не хватает временного места — пришлите ссылку снова через пару минут.',
        "restarting_send_again": "🔄 Бот обновляется — отправьте это снова через несколько секунд.",
        "gift_granted": "🎁 У Mumu-ботов уже больше 100 пользователей — спасибо! Начислено {amount} бесплатных ⚡MumuCredits до {date}: это около {conversions} платных конвертаций в {convert} или больших загрузок в {download}. /balance",
        "credit_updated": "🎁 Баланс обновлён: было {before} ⚡, стало {after} ⚡!",
        "gift_claimed": "🎁 Подарок: {amount} бесплатных ⚡MumuCredits — у Mumu-ботов больше {users} пользователей, спасибо!\nДействует до {date} (UTC): около {conversions} платных конвертаций в {convert} или больших загрузок в {download}.\n/balance",
        "gift_offer": "🎁 У Mumu-ботов больше {users} пользователей: всем по {amount} бесплатных ⚡MumuCredits, один раз.\nПолучите его до {claim_by} (UTC) кнопкой ниже или командой /gift. Потратить его можно до {spend_by}.",
        "gift_claim_button": "🎁 Получить {amount} ⚡",
        "gift_already_had": "🎁 Этот подарок уже получен: один на человека. /balance",
        "gift_not_open": "🎁 Сейчас подарка нет.",
        "download_failed": "Не удалось это скачать: {error}\n\nМожно попробовать ещё раз — пришлите ссылку снова через минуту.",
        "download_blocked": "🚫 Сайт не пустил бота — дело не в ссылке. Попробуйте чуть позже.",
        "download_missing": "🔍 Не нашёл этот пост — возможно, он удалён или закрыт.",
        "download_too_big": "📦 Это больше, чем Telegram позволяет отправить боту. Попробуйте ролик покороче.",
        "download_all_routes_failed": "😕 Не получилось. Попробуйте через минуту — если не выходит снова, дело в сайте, а не в ссылке.",
        "fetching": "Загрузка...",
        "reddit_fetch_failed": "Не удалось получить этот пост Reddit: {error}",
        "twitter_fetch_failed_link": "Не удалось получить содержимое поста прямо сейчас — вот ссылка: {url}",
        "unrecognized_message": (
            "Такая ссылка не поддерживается. Пришлите ссылку из Instagram, TikTok, Pinterest, Reddit или X, или загляните в /help."
        ),
        "redeliver_as_file": "📄 Получить несжатым файлом",
        "redeliver_as_compressed": "🖼 Получить сжатым",
        "redeliver_expired": (
            "Срок этой кнопки истёк — пришлите ссылку снова."
        ),
        "album_delivered": "Выше {count} файл(ов).",
        "merge_too_big": "📦 Слишком много для одного файла (до {items} файлов, {mb} МБ). Всё есть в чате выше.",
        "merge_picture_too_big": "📦 Одна из картинок слишком большая для PDF (больше {mp} МП). Картинки — в чате выше.",
        "merge_no_photos": "📄 Для PDF нужно хотя бы два фото. Файлы — в чате выше.",
        "merge_failed": "😕 Не удалось собрать их в один файл. Файлы выше в порядке — пришлите ссылку снова, чтобы повторить.",
        "unknown_command": "Такой команды нет. Отправьте /help, чтобы увидеть, что умеет бот.",
        # 2.2.0: the quality picker and group chats (bot.py).
        "quality_paid_note": '⚡ — больше {free} МБ: платно, ⚡MumuCredits (/settings, большие файлы).',
        "copyright_note": "<i>Этот материал может быть защищён авторским правом. Если он нарушает чьи-то права, сообщите: <a href=\"{url}\">подробности и контакт</a>.</i>",
        "copyright_note_plain": "<i>Этот материал может быть защищён авторским правом.</i>",
        "note_on": "📄 Под каждым файлом в этом чате стоит такая пометка:\n\n{note}\n\nКаждый файл скачивается по просьбе того, кто прислал ссылку, и за то, как его используют и кому пересылают, отвечает этот человек — с пометкой или без неё.\n\nОтключить пометку в этом чате?",
        "note_on_group": "📄 Под каждым файлом в этой группе стоит такая пометка:\n\n{note}\n\nКаждый файл скачивается по просьбе того, кто прислал ссылку, и за то, как его используют и кому пересылают, отвечает этот человек — с пометкой или без неё.\n\nОтключить пометку в этой группе?",
        "note_off": "📄 Пометка об авторском праве в этом чате отключена (с {since}).\n\nКаждый файл по-прежнему скачивается по просьбе того, кто прислал ссылку, и за то, как его используют и кому пересылают, отвечает этот человек.",
        "note_off_group": "📄 Пометка об авторском праве в этой группе отключена (с {since}).\n\nКаждый файл по-прежнему скачивается по просьбе того, кто прислал ссылку, и за то, как его используют и кому пересылают, отвечает этот человек.",
        "note_button_off": "Да, отключить",
        "note_button_keep": "Нет, оставить",
        "note_button_on": "Включить пометку снова",
        "note_turned_off": "Пометка отключена.",
        "note_turned_on": "Пометка снова включена.",
        "note_kept": "Пометка остаётся.",
        "note_admins_only": "Изменить это могут только админы группы.",
        "note_settings_line": "📄 Пометка об авторском праве под файлами: {state}.",
        "note_settings_button": "📄 Пометка об авторском праве",
        "group_cmd_disclaimer": "Пометка об авторском праве под файлами (админы)",
        "inline_hint": "Добавьте ссылку на пост",
        "inline_not_here": "Недоступно в инлайн-режиме",
        "inline_limit": "Лимит пока исчерпан — подробнее в боте",
        "inline_send_title": "⬇️ Отправить этот пост сюда",
        "inline_send_about": "Ссылка скоро превратится в видео или фото",
        "inline_kept_about": "Готово: отправится сразу",
        "inline_fetching": "⏳ Скачивание…",
        "inline_album": "1 из {count}. Весь альбом: @{username}",
        "quality_choose": "Выберите качество:",
        "quality_choose_or_sound": "Выберите качество или только звук:",
        "quality_audio": "🎵 Только звук",
        "quality_size": "{mb} МБ",
        "quality_more_button": '🎵 MP3 · ✂️ Обрезка · другое ↗️',
        "quality_expired": "Эти кнопки уже устарели — пришлите ссылку заново.",
        "group_hello": "👋 Привет! Отправьте сюда ссылку из Instagram, TikTok, Pinterest, Reddit или X — и видео придёт прямо сюда.\n\n/settings — что и как здесь скачивается.",
        "group_cant_see": "⚠️ Сейчас бот видит только сообщения, адресованные ему. Чтобы он видел ссылки участников, сделайте бота админом группы.",
        "group_settings_text": "⚙️ Что бот делает в этой группе — нажмите, чтобы изменить.\n\nКачество работает там, где сайт даёт выбор; остальные ссылки приходят такими, какими их отдаёт сайт. Файлы больше {free} МБ в группах не отправляются. Если отправитель ссылки не делал пожертвования, видео приходят до {height}p и до {minutes} минут.",
        "group_on": '✅ Скачиваю ссылки',
        "group_paused": '⏸ На паузе — нажмите, чтобы продолжить',
        "group_other_videos": '🎬 Другие видеосайты',
        "group_quality_best": 'Авто',
        "group_quality_best_available": '🏆 Лучшее доступное (файлом)',
        "quality_best_button": '🏆 Лучшее доступное · {quality} · {size}',
        "quality_best_note": "🏆 Лучшее доступное: самое высокое из доступных разрешение, частота кадров и качество звука, с наименьшим возможным сжатием. Отправляется только файлом.",
        "details_button": 'ℹ️ Подробнее',
        "details_mbps": "{rate} Мбит/с",
        "details_kbps": "{rate} кбит/с",
        "details_no_sound": "🔇 Без звука",
        "group_as_video": '📹 Отправляю видео',
        "group_as_file": '📄 Отправляю файлом',
        "group_credit_on": '🏷 Подпись бота: вкл',
        "group_credit_off": '🏷 Подпись бота: выкл',
        "group_anyone": '🔓 Менять может любой',
        "group_admins_only": '🔒 Менять могут только админы',
        "group_who_adder": '🔑 Менять могут админы и тот, кто добавил бота',
        "group_admins_alert": 'Это могут менять только админы группы.',
        "group_adder_alert": 'Это могут менять только админы группы и тот, кто добавил бота.',
        "group_locked_alert": 'Это задал админ группы, поэтому изменить может только админ.',
        "group_saved": 'Сохранено ✅',
        "channel_hello": "✅ Теперь бот в канале «{title}». Если пост там — текст со ссылкой, видео или фото вставляются в сам пост, а текст становится подписью. Подробности — ниже; /channels откроет это снова.",
        "channel_settings_text": "⚙️ Что бот делает в «{title}» — нажмите, чтобы изменить.\n\nВ пост помещается одно фото или видео и подпись до 1024 символов. Если по ссылке несколько файлов, их можно опубликовать новым постом с тем же текстом, а пост со ссылкой удалить. Пост с более длинным текстом остаётся как есть. Качество работает там, где сайт даёт выбор. Файлы больше {free} МБ в каналы не отправляются. Если добавивший бота не делал пожертвования, видео приходят до {height}p и до {minutes} минут.",
        "channel_needs_rights": "⚠️ Для этого боту там нужны права админа: {rights}.",
        "channel_right_edit": "Редактирование чужих публикаций",
        "channel_right_post": "Публикация сообщений",
        "channel_right_delete": "Удаление чужих публикаций",
        "channel_repost_on": "🔁 Несколько файлов: новый пост, пост со ссылкой удаляется",
        "channel_repost_off": "🔁 Несколько файлов: пост остаётся как есть",
        "channels_none": "Бота нет ни в одном канале этого аккаунта. Добавьте бота в канал админом с правом «Редактирование чужих публикаций» — и видео будет вставляться в каждый пост со ссылкой.",
        "channels_pick": "Какой канал?",
        "channel_admins_alert": "Это могут менять только админы этого канала.",
        "channel_gone": "Бота больше нет в этом канале.",
    },
}


# Every problem a person can run into ends with its code, and the code is what
# puts a "Report the issue" button under it -- see problems.py. Imported here,
# below the tables, because it is pure data and nothing above needs it.
import problems  # noqa: E402

_BOT = "downloader_bot"


def t(lang: str | None, key: str, **kwargs) -> str:
    table = STRINGS.get(lang) or STRINGS["en"]
    template = table.get(key) or STRINGS["en"].get(key, key)
    text = template.format(**kwargs) if kwargs else template
    return text + problems.code_line(problems.code_for(_BOT, key))


# Cached in context.user_data to avoid a DB round-trip on every handler
# call. Falls back to "en" for a user who hasn't chosen a language yet
# (only reachable outside /start's first-run gate, e.g. someone who sends
# a link before ever running /start).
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
        "settings": "Izoh va fayl sifati sozlamalari",
        "disclaimer": "Fayllar ostidagi mualliflik huquqi izohi",
        "channels": "Kanallar: havolali postlarga video",
        "cancel": "Yuklab olishni yoki joriy amalni to'xtatish",
        "refresh": "Postni qayta yuklab olish (havolaga javob)",
        "help": "Bot nimalar qila oladi",
        "feedback": "Taklif yoki muammo haqida yozish",
        "balance": "⚡MumuCredits balansi",
        "donate": "Server xarajatlariga hissa qo'shish",
        "paysupport": "To'lov bilan muammo",
        "privacy": "Nimalar saqlanadi",
        "terms": "Botdan foydalanish shartlari",
        "deletemydata": "Saqlangan barcha ma'lumotlarni o'chirish",
    },
    "ru": {
        "start": "Что этот бот делает и с чего начать",
        "settings": "Подпись и качество файлов",
        "disclaimer": "Пометка об авторском праве под файлами",
        "channels": "Каналы: видео в посты со ссылкой",
        "cancel": "Остановить скачивание или текущее действие",
        "refresh": "Скачать пост заново (ответом на ссылку)",
        "help": "Что умеет бот",
        "feedback": "Предложить идею или сообщить о проблеме",
        "balance": "Баланс ⚡MumuCredits",
        "donate": "Помочь с расходами на хостинг",
        "paysupport": "Проблема с оплатой",
        "privacy": "Что хранится",
        "terms": "Для чего можно пользоваться ботом",
        "deletemydata": "Удалить все сохранённые данные",
    },
}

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
#
# The group-chat menu (bot.py's GROUP_COMMANDS), in the other two languages.
GROUP_COMMAND_MENU = {
    "uz": {"settings": "Bu guruhda nima yuklanadi", "help": "Guruhda qanday ishlaydi",
           "disclaimer": "Fayllar ostidagi mualliflik huquqi izohi (adminlar)"},
    "ru": {"settings": "Что скачивается в этой группе", "help": "Как бот работает в группе",
           "disclaimer": "Пометка об авторском праве под файлами (админы)"},
}
