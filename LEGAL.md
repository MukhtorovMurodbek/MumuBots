# Privacy and terms

For the four public bots: **StickerBot**, **ConvertBot**, **DownloaderBot** and
**AnonBot**. Each bot's `/privacy` and `/terms` are the short versions, in
English, Uzbek and Russian, and link to their own sections below. The shared
sections apply to all four; a bot's own section adds what is particular to it.
**ManagerBot**, the contact bot, has [its own short section](#managerbot-contact-privacy).

**Operator contact:** mukhtorovmurodbek@gmail.com

_Last reviewed: 2 January 2027._

**Privacy:** [every bot](#privacy-every-bot) ·
[StickerBot](#stickerbot-privacy) · [ConvertBot](#convertbot-privacy) ·
[DownloaderBot](#downloaderbot-privacy) · [AnonBot](#anonbot-privacy)
**Terms:** [every bot](#terms-every-bot) · [StickerBot](#stickerbot-terms) ·
[ConvertBot](#convertbot-terms) · [DownloaderBot](#downloaderbot-terms) ·
[AnonBot](#anonbot-terms)

---

## Privacy, every bot

### What is held

- **A Telegram user id.** A number, held from the first message, because it is
  the only thing a bot can address a person by.
- **A chosen language**, once one is picked.
- **A timestamp per use** — one row saying this id used a bot at this minute,
  so the operator can tell whether anybody is using it. It carries no content
  and says nothing about what was done. What outlives it is only a count: how
  many people used each bot on a day and in a month — numbers, with no id or
  anything else that says who.
- **Button taps, counted.** How many times each button is tapped, per day for the whole bot. Nothing about who
  tapped it.
- **What was done, counted.** Per day for the whole bot: how many links came from each site, which conversions
  were made, how many stickers and packs, how many messages were relayed, how much was fetched and sent in private
  chats and in groups, how big files were and how long they took. For statistics and for setting the limits. Also the
  most any one account used in a day, as a number that does not say whose: who used how much is counted in the bot's
  memory during the day and never written down.
- **Payments and donations**, if any: the amount, the currency, what it was
  for, the status, and Telegram's payment id.
- **A balance of MumuCredits (⚡), and its ledger**, once some have been bought or
  given. One balance is shared by all four bots: the balance, and one row for
  every top-up, bonus, charge, return and correction, with
  the amount, which bot, and why. `/balance` and `/mystars` read it.
- **MumuCredits given as a gift, and when they expire** — for each gift: how many, how
  many of them are left, and the date they run out. What runs out unused is taken off
  the balance, and the ledger says so.
- **Gifts given** — that a gift, by its name, was given to an id and
  when, so that it is given only once across the family. Kept like the ledger;
  `/deletemydata` does not remove it.
- **Problems, whenever one is shown to anybody** — the error code, an incident
  number, when it happened and the bot's version. This is written down
  automatically, because a fault nobody reports is still a fault, and nothing in
  it is about the person who saw it: not their id, their name or what they sent.
  The message that carries the code says so.
- **A person's own details, only if they add them** — under a crash, a failed
  `/deletemydata` or `/feedback`, a reply that went astray, or an error that
  keeps happening to someone, tapping "Send more details" offers to attach four
  things to that incident: their Telegram user id, their @username if they have one, the language they picked, and whether the
  chat is private or a group. All four are named on screen before anything is
  sent, and nothing is sent unless Send is tapped. Never what they wrote and never
  a file they sent. Those four are **cleared after 30 days**, automatically; the
  record of the error stays, without them, and is deleted after **180 days**.
  `/deletemydata` clears them straight away.

  The operator is messaged the moment a serious error happens — a crash, or a
  message a bot accepted and failed to deliver. That message says which error
  and when. It does not say who, even when somebody has attached their
  details; those have to be looked up deliberately.
- **Work in progress**, so it survives a restart — what each bot means by that
  is in its own section.
- **Feedback, if any is sent** — what is written with `/feedback`, which bot it
  was sent from, the language in use, and when. Not the sender's user id, name
  or username. The operator receives it as a Telegram message — straight
  away, or with the nightly summary, as they choose — and the copy in the
  database is **deleted after 30 days**. Because nothing in it says who sent
  it, `/deletemydata` cannot find it to erase it sooner. For the same reason it
  is **one-way**: only the operator reads it, and they cannot reply.

### What is not held

Card or payment details. Telegram processes every payment; a bot is told only
that one succeeded, and its id.

### Who else sees it

- **Telegram.** Every message in either direction passes through Telegram,
  which is a separate company operating under its own terms and privacy
  policy. Nothing reaches a bot that Telegram has not already handled, except a
  file chosen on [ConvertBot's tools page](#convertbot-privacy).
- **The hosting provider.** The bots run on a commercial host and write to a
  managed Postgres database. Both are operated by third parties under their own
  terms; neither is given access for any purpose beyond running the bots. A page
  opened inside Telegram is loaded from that host, which sees the IP address it is
  opened from, as the host of any website does; the bots neither read nor keep it.

Anything beyond those two is named in the bot's own section. Nothing is sold,
rented, shared for advertising, or used to build a profile of anybody. There is
no analytics service, no advertising identifier and no tracking of any kind,
neither in the bots nor on the pages they open.

### How it is protected

Records are stored as they are: people and chats by their Telegram ids, and
usernames as Telegram gave them. (Until version 3.1.0 AnonBot's ids were stored
as keyed pseudonyms, with the ids needed for delivery encrypted; that layer was
removed.) A copy of the database therefore shows which Telegram ids use each
bot and when, and in AnonBot which two ids are in a conversation, but never
what was written, because messages are not stored. The one exception in AnonBot
is a reported message: for 90 days a copy also shows the message, who sent it
and who reported it. The database is reached only
over an encrypted connection, and every reserve copy of it is encrypted to a key
the operator keeps offline, which the bots never hold. None of this protects
against someone who takes over the machine running the bots.

### Why

Every item exists because a bot cannot do what it is for without it, or — for
the timestamp per use — because the person running the bots would otherwise
have no way of telling whether they are worth continuing to run. Nothing is
collected speculatively, and nothing is collected to be sold later.

### How long it is kept

| what | how long |
|---|---|
| user id, language, and what a bot's own section lists as kept "until erased" | until erased, or indefinitely while the bot is in use |
| timestamp per use | about 90 days |
| how many people used a bot per day and per month (numbers only) | kept |
| button tap counts | 45 days |
| daily counts of what was done | 400 days |
| work in progress | 12 hours |
| details added to a problem report | 30 days |
| problem records | 180 days |
| payments and donations | kept, for accounts and payment disputes |
| the balance of MumuCredits and its ledger | kept, like the payments |
| gifts given (which gift was given to which id, and when) | kept, like the ledger |
| feedback sent with `/feedback` | 30 days |
| reserve copies of the database | see below; never used once older than 30 days |
| a note that `/deletemydata` was used (which bot, the id, and when) | 30 days |

Reserve copies of the whole database are made every night, whenever a bot is
shut down on purpose and, for what changes, within minutes, and kept by the
operator (in the operator's Telegram and on the host's storage). They are used only to recover from an emergency —
the database lost or broken — and never once older than 30 days.

### Erasing it

`/deletemydata`, inside the bot. It asks once, then erases in that moment. No
account, no form, and no waiting period. It erases what that bot holds; each
bot has its own `/deletemydata`.

A reserve copy taken before an erase still holds what was erased. So the erase
leaves a note — which bot, the id, and when — and a restore
from a reserve copy erases again everyone whose note is newer than the copy.
The note is deleted after 30 days, the age past which no copy is used.

What survives is the payment record, without the username on it. A payment
record has to outlive the payer asking to be forgotten: it is what a payment
dispute is settled against, and what the totals are counted from. The username
is cleared because it is the one free-text identifier on the row; the numeric
id stays, because a dispute cannot be settled with nobody. The balance
of MumuCredits and its ledger survive for the same reason and hold no username at
all. Erasing does not forfeit MumuCredits: they are still there for a person who comes
back, and the operator removes them on request.

Blocking a bot in Telegram stops it from sending anything, but erases nothing —
`/deletemydata` is the one that removes data. There is no separate export
command: everything held is listed here, and `/deletemydata` reports how many
records it removed.

### Age

Telegram sets the minimum age for holding a Telegram account, and the bots are
available to anyone who has one. They do not ask for a date of birth, do not
hold one, and have no way of telling how old anyone is.

### Changes and contact

The date at the top of this file is when it was last reviewed. Questions,
complaints and data requests go to the operator contact at the top.

---

## StickerBot privacy

StickerBot turns images, GIFs, videos and stickers into Telegram sticker packs.
Everything under [Privacy, every bot](#privacy-every-bot) applies. Also held:

- **The packs made through the bot** — each pack's short name and title, and
  the display name and username its creator had at the time. This is what
  `/mypacks`, `/addsticker` and `/whomade` read.
- **Co-editing records** — the share links issued for a pack (with how many
  co-editors each lets in, until when, and whether co-editors may delete
  stickers), who has been granted permission to add
  to it, and the Telegram usernames its creator invited who have not used the bot
  yet. An invited username is deleted when that person next uses the bot (they
  then become a co-editor), when the creator removes it, or after 30 days.
- **Whether each pack is public.** Packs are private unless their creator makes
  them public. A public pack is listed by `/packs` in the group chats where its
  creator or a co-editor uses the bot, and anybody in such a group can add to it.
- **Who has used the bot in which group chat** — the group's id and the person's
  id, so that a group's `/packs` can list its own members' public packs (Telegram
  does not let a bot see who is in a group). Kept 90 days from the person's last
  use of the bot in that group; deleted sooner when they leave the group, when the
  bot leaves it, or with `/deletemydata`.
- **Which message stands for which sticker** — for the last stickers added, the
  message that was turned into a sticker and the bot's reply to it, so that a reply
  with an emoji changes the right sticker; and, while the bot waits for an answer to
  "add it again, or remove it?" (a sticker sent that is already in the pack), who
  was asked and which sticker, for an hour at most. In memory only: gone on every restart.
- **A clip open on the trimming page** — opening ✂️ Trim makes a silent copy of that clip for the page to play. It
  is deleted when the sticker is made, on every restart, and at the latest about half an hour after it was last
  played. Only the person who sent the clip can open it: Telegram tells the page who that is. The page keeps
  nothing on the device and counts nobody; it loads one script from Telegram, as every page inside Telegram does.
- **Work in progress** — a pack half-built when the bot restarts.

Not held: the images, videos and stickers sent in (they are handed to
Telegram, which builds the pack), any message content beyond a pack title, and
anything about anyone who has not messaged the bot. In a group the bot acts only
on the commands sent to it and on replies to its own messages, and keeps nothing
from any other message there; with Telegram's default settings for bots it is not
even shown the others, only the group's join and leave notices. Stickers are
prepared on the machine the bot runs on; no outside service is called.

Packs and co-editing records are kept until erased. Erasing makes the bot
forget the packs created through it: it stops listing them and can no longer
add to them. **The packs themselves are not deleted** — they exist on Telegram,
keep working for everyone who installed them, and can only be removed by their
creator, from Telegram.

## ConvertBot privacy

ConvertBot converts files between formats: pictures, video, audio, documents,
e-books, spreadsheets, subtitles, camera raw photos and archives, and reads the
text in a picture or a scanned PDF. Everything under
[Privacy, every bot](#privacy-every-bot) applies. Also held:

- **The file being converted, while it is being converted.** It is written to a
  staging directory, converted, sent back, and deleted. An archive is opened into a
  folder of its own, packed again and deleted with it; the bot never asks for a
  password and cannot use one. Anything a crash leaves
  behind is removed by a sweeper that runs every five minutes and again at
  startup, and nothing survives longer than 15 minutes. **With "keep file for
  more formats" turned on** under the format menu, the file is kept until 15
  minutes pass without a conversion of it, so it can be converted again. It is
  off until it is turned on, the choice is remembered, and /cancel deletes the
  file sooner. A file waiting in the queue is kept until its conversion has
  run. **If the text language is changed** under the format menu — the language
  the words in a picture or a scanned PDF are read in: English, Russian or
  Uzbek — that choice is remembered too, for the next file. Until one is picked
  it follows the language the bot is used in; it is about the language, never
  about what the text says.
- **A file chosen on the tools page** — the page behind the menu button sends the chosen file, with its name, straight
  to the bot, not through Telegram's servers. An upload that breaks off is deleted within minutes. Once it is
  complete it is held and deleted exactly as a file sent to the chat
  is. What the page shows is the file on the device; nothing is sent back to be shown. Telegram tells the page who
  opened it. The page keeps nothing on the device and counts nobody; it loads one script from Telegram, as every page
  inside Telegram does.
- **Work in progress** — a conversion waiting on a format choice; and, while
  a paid conversion runs, who it is for, its price and its formats, so that its
  ⚡ can be given back even if the bot is stopped in the middle of it. That
  record goes when the conversion ends — or, after a restart, a day after the ⚡
  has been returned.

Not held: the converted file once it has been sent back, and the contents of
any file, at any point, in the database. Files are converted on the machine the
bot runs on — by ffmpeg, Pillow, PyMuPDF, LibreOffice and a handful of other libraries, all
running locally — and are never handed to an outside service. That includes
reading the text in a picture or a scanned PDF: it is recognised on the same
machine, by the Tesseract engine inside PyMuPDF, never by an outside service,
and the text it finds is kept no longer than the file it came from. A file over
20 MB is fetched from Telegram and sent back to Telegram over Telegram's own
protocol rather than its Bot API; it still travels only between Telegram and
the bot. So does a video shot in HDR, which is tone-mapped on the way; nothing
about how it is handled changes.

Erasing does not touch files: whatever was converted was deleted when the
conversion ended, and a file kept for more formats is gone within 15 minutes of
its last conversion.

## DownloaderBot privacy

DownloaderBot takes a link to a public post on Instagram, TikTok, Pinterest,
Reddit or X and sends back the media behind it. Everything under
[Privacy, every bot](#privacy-every-bot) applies. Also held:

- **The caption, quality and large-file settings** that go with the chosen
  language, and how many free large downloads are left, with
  the date of the week that was counted for. For all of the free ones together, the megabytes sent
  each day, which say nothing about who; kept 31 days.
- **Which large files a person has had**, so that the same link sent again takes nothing: their Telegram ID,
  the scrambled name of the post and its quality (below), and the day it was last sent to them. The name cannot be turned back into
  the link. Kept 90 days from that day, or until `/deletemydata`.
- **Whether the copyright note is off** in a chat, for a chat where it was
  turned off with `/disclaimer`: the chat, who confirmed it, and when. Removed
  when the note is turned back on, or with `/deletemydata` by the person who
  confirmed it (the note then comes back in that chat).
- **The last download, for 10 minutes.** What the bot has just sent stays on
  its server for 10 minutes, so that the buttons under it, or the same link sent
  again, are answered without fetching the post a second time. Each of those starts
  the 10 minutes again, but it never lasts past 12 hours after the download. It is
  deleted sooner when the next download replaces it, when the bot restarts, when
  the server is short of space, or with `/deletemydata`. Only the person it was sent
  to can get it back, and a download over 100 MB is never kept.
- **For a group chat the bot was added to:** the group's id and its `/settings`
  (which sites' links to download, the quality, video or file, the credit line,
  who may change them and which of them an admin set), the Telegram ID of whoever
  added the bot, who may change those settings, and whether its admins turned the
  copyright note off. Nothing about the group's other members. Deleted when the bot
  leaves the group or is removed from it; the ID also with `/deletemydata`. To see the links, the bot reads every
  message in the group (it can only as an admin, or with Telegram's privacy mode
  off for it) and keeps nothing from those without one. A link it downloads is
  handled like one sent in a private chat, on the allowance of the person who
  posted it, who then counts as having used the bot; nobody else in the group does.
- **For a channel the bot was added to (it can only be added as an admin):** the
  channel's id and its settings (which sites' links, the quality, video or file, the
  credit line and its language, whether to post anew), and the Telegram ID of the admin
  who added the bot, whose donation decides the limits there, until the bot leaves the
  channel or is removed from it; the ID also goes with `/deletemydata`. Nothing about
  the channel's subscribers or other admins. The admin who adds the bot gets the
  settings once in a private chat. The bot reads the channel's new posts and keeps nothing from them. It puts the
  media a link holds into the post itself (or posts it anew and deletes the link post),
  and deletes the files from its server right after. A channel's links use nobody's
  daily allowance and count nobody as having used the bot.
- **References to files the bot has already sent** (Telegram's file IDs), filed
  under a scrambled name of the post and not under who asked for it. They let the
  bot send the same post again without downloading it. Before re-using one, the
  bot checks at least every 12 hours that the post is still public. References
  nobody uses are deleted after 90 days. A reference is not about anyone: it holds
  no user id, chat, username, link, platform name or caption (for a large file it
  holds the size, for the price), and the scrambled
  name cannot be turned back into the link. When `/refresh` has the post fetched
  again, the time of that is kept under the same kind of name for 2 days, so that a
  post is fetched again at most once a day; it holds nothing about anyone either.
- **The links of a person's last five downloads** (with the sent file's
  resolution, frame rate, codecs, bitrates and size, for its ℹ️ Details button),
  and of the last five links a
  quality was asked for (with the video's title), so the buttons under them work,
  until they have not used the bot for 12 hours. Every link is cut down to the address of
  the post before the bot does anything else with it: the share-tracking parts that
  apps add when a link is copied (such as `igsh`, `utm_source` or `si`) are removed,
  and what is held is the plain link.
- **One row per download** — only when. The daily allowance is counted from it;
  the link and the platform are not part of the row. Kept 2 days.
- **Work in progress** — a download waiting on a choice.

Not held: the media itself beyond those 10 minutes (fetched, sent, and
deleted); who asked for which post, in the references to files already sent (they
are kept under a scrambled name of the post alone, and nothing in them says who the
post was sent to); and anything about the author of the post beyond what is inside
the media file they published. A large file (over 48 MB, with large
files switched on) is sent over Telegram's own protocol rather than its Bot
API; it still travels only between Telegram and the bot.

Also sees it:

- **The site the link points to.** The bot requests the post from it directly
  first, so that site sees a request from the bot's server.
- **Fallback download services.** When a site refuses the bot directly, the link
  is handed to a third-party resolver instead. That service receives the link
  and sees the request as coming from the bot's server, not from the person who
  sent it. What those services log is governed by their own policies.

Erasing the download rows resets the daily allowance along with them. It also
deletes the last download if it is still being held; nothing older was ever kept
here.

`/deletemydata` has nothing to delete among the references to files already
sent, because they hold nothing about anyone: no id, no chat, no username,
no link. They go on their own, 90 days after they were last used.

## AnonBot privacy

AnonBot gives each of its users a permanent personal link. Anyone who opens it
can send that person an anonymous message, and the two can then hold a real
threaded conversation. Everything under [Privacy, every bot](#privacy-every-bot)
applies. Also held:

- **An inbox link**, for anyone who has created one: a random token, and
  whether it is currently accepting new conversations.
- **The pairing behind each conversation** — the two user ids, a conversation
  number, when it started, when it was last spoken in, and whether the inbox
  holder has filed it away. This is what makes a reply reach the right thread.
  Kept until erased, or until the conversation is. A link tap cancelled with
  its Cancel button before anything was sent is deleted straight away.
- **A message-id map** — which message belongs to which conversation, and
  nothing about when or by whom. This is what lets a reply be matched to what it
  answers. Deleted 30 days after a conversation's last message, which closes
  that conversation.
- **A block list** — who an inbox holder has blocked.
- **Reports** — when a message is reported to the operator (with the ⚠️ Report
  button under it, or `/report` sent as a reply to it): the reported message
  (its text, or the file Telegram holds for a picture, video or voice message),
  which conversation it was in, the account that sent it, the account that
  reported it, and when. The reporter is told this before anything is stored;
  the reported account is told nothing. The report reaches the operator in the
  chat with ManagerBot (or with AnonBot while ManagerBot is not running), where it
  stays until the operator deletes it. It shows the message and which side sent
  it, the guest or the inbox holder, but neither account. If the reporter adds
  the whole conversation, up to its newest 100 messages are shown the same way.
  To read them, the bot forwards each one inside the reporter's own chat and
  deletes the forward at once. On the way to ManagerBot a report passes through
  the database, and is removed from that queue as soon as it is shown, normally
  within seconds; the conversation is written down nowhere else. The report
  itself is kept 90 days; `/deletemydata` by
  either account removes them sooner. A person may send at most 10 reports a
  day, and one per message.
- **A count of reports** against each account, and when the last one came.
  Kept until the account is erased.
- **Bars** — the accounts the operator has barred from AnonBot, when, and the
  report it followed. A barred account can still read `/privacy` and `/terms`
  and erase its data, but can do nothing else in the bot, and its inbox link
  stops working. Kept until the operator lifts the bar, **including after
  `/deletemydata`**: erasing does not lift a bar.

Not held: **what anybody writes**, unless it is reported. Messages are relayed and never stored. They
exist in the two Telegram chats, where each side can delete their own copy, and
in no database belonging to this bot. An edit is carried to the other side's
copy the same way, from the edited message, and `/delete` uses the message-id
map to find the other side's copy; neither writes anything down. The exceptions are a reported
message (above) and what a person chooses to send the operator themselves, with `/feedback`. Nor are **reactions**: a reaction
on a message in a conversation is put on the other side's copy by the bot,
beside the bot's own picture, so the other person sees the reaction and not
who made it, and nothing about it is written down. Nor are the names, usernames or profile
photos of the people writing anonymously. Messages travel over Telegram and no
further; no outside service is called.

**What "anonymous" means here.** Anonymity is towards the person being written
to: they are never shown a sender's name, username or user id, and there is no
command, button or inbox-side view that reveals one. It is not anonymity from
the service: the pairing above is stored as the two Telegram ids behind each
conversation (see "How it is protected"). The operator, and anyone who obtained
a copy of the database, could see which two ids are in a conversation — though
not anything that was said, because none of it is stored, unless a message is
reported. A report is shown to the operator without either account, as "the
guest" and "the inbox holder"; the two ids stay in the database, so that a side
can be barred. Anyone who needs anonymity from the
service as well should not use a service like this one.

For an inbox holder, erasing invalidates the link — permanently, including every
copy of it anybody has posted — and open conversations stop being routable, so
neither side can reply into them again. Messages already sent are untouched:
they were never held here, and each side deletes their own copy.

## ManagerBot (contact) privacy

ManagerBot runs the bots for the operator, and anybody else who writes to it
reaches the operator through it.

- **What happens to a message.** It is copied straight into the operator's
  Telegram chat, together with the sender's name, @username and Telegram ID,
  so that a reply can be sent back. A reply is copied back the same way,
  without the operator's account being shown.
- **What is held: nothing.** No copy of the message, no list of who wrote,
  no record of the conversation and no chosen language. The sender's ID
  travels inside the copied message in the operator's chat, which is how a
  reply finds its way. For a few minutes, in memory only, the bot counts how
  many messages each sender has just sent, to stop a flood; a restart clears it.
- **Where it lives.** Only in the two Telegram chats, where each side can
  delete its own copy. Telegram's own terms apply to both.

---

## Terms, every bot

Using a bot means accepting these terms and its own section below.

### Use

Use the bots for what they are for, within the law and within Telegram's own
terms of service. They may not be used to harass anyone, to break the law of
the place they are used from, or to place load on them beyond the limits they
set.

### Money

A payment in Telegram Stars adds **MumuCredits (⚡)** to one balance shared by all four
bots. They pay for conversions in ConvertBot, where `/recharge` buys them,
and for DownloaderBot's large files; in the other three, `/donate` is voluntary
and goes towards what the bots cost to run. `/balance` shows the balance and everything it was spent on.

**Anybody who has paid any amount, once, in any of the bots, is a premium user**, for as long
as the bots run: DownloaderBot's limits without a donation do not hold for them (its terms, below),
and its daily allowance is larger. Large files still cost MumuCredits or a free download.
This has nothing to do with Telegram Premium.

How many MumuCredits a payment adds depends on how many Stars have been paid in
total, over every payment in every bot. The ordinary rate is two ⚡ for each
Star. The first 50 Stars anybody pays earn three times that, six ⚡ each. Paying in
several small amounts earns exactly what paying once
would. The bot says what the next Stars earn before payment.

**MumuCredits that were bought do not expire, the bonus on the first Stars included.**

**MumuCredits given free in a promotion (a gift) have no cash
value, cannot be transferred to another account, are not refundable, and expire
at the end of the last day stated when they are given (UTC).** They are spent first, the
soonest to expire first, so what expires is only what went unused.

**Payments are final. Stars are not refunded, and MumuCredits are not money and they are
not Stars: they cannot be withdrawn, turned back into Stars, or transferred.**
Every bot says so in `/help`, and ConvertBot again before a paid conversion.
The one exception is a payment the bot could not turn into MumuCredits, because of a
fault on its side: **it is refunded automatically, in full**, and the person who
paid is told. If it cannot be refunded either, the person is told that too, and
the operator adds the MumuCredits by hand. If a payment went wrong in any other way —
charged with nothing to show for it, or charged twice — `/paysupport` says how
to reach the operator, and it is put right with MumuCredits. Telegram processes every payment; the bots never see a card number.

### Availability

The bots are run by one person and come with no promise of availability,
correctness or continuity. They can be slow, wrong, or switched off entirely,
with or without notice. Nothing here should be relied on for anything that
cannot be lost; anyone who needs a copy of something should keep their own.
Nothing in these terms limits any right that cannot be limited under the law
that applies to the person using a bot.

### Suspension

Use that breaks these terms, breaks Telegram's own terms, or costs other people
the service — automated flooding especially — is blocked, without notice and at
the operator's discretion.

### Changes and contact

Questions and complaints go to the operator contact at the top.

## StickerBot terms

Everything under [Terms, every bot](#terms-every-bot) applies.

Stickers are made out of what the person making them uploads, and uploading
something is a claim that it is theirs to upload. Building a pack out of
somebody else's photographs, artwork or footage without their permission is not
what this is for, and neither is a pack of anything Telegram's own terms forbid.

A pack, once created, lives on Telegram under this bot's name. The bot can be
made to forget a pack; deleting one for real is done through Telegram, by the
person who created it.

Making a pack public lets anybody in a group where its creator or a co-editor uses
the bot add stickers to it and change their emoji, and posting a pack's co-edit
link anywhere lets whoever opens it do the same, within the link's limits (10
co-editors and one week unless the creator sets others). Only the creator deletes
stickers, unless the creator lets co-editors do it too (never the last sticker,
which would delete the pack), and nothing is deleted from a group chat. The creator
decides all of it, can make the pack private again, reset the link, invite people
by username and remove any co-editor; what others added stays in the pack until
the creator removes it. Complaints about a specific pack are best taken to
Telegram, which hosts it and can remove it; the operator can also be told, and
will forget the pack here.

## ConvertBot terms

Everything under [Terms, every bot](#terms-every-bot) applies.

**Files and copyright.** Convert what there is a right to convert. The bot does
not inspect what it is given and takes no view on it, which is not the same as
permission: converting somebody else's file does not create a right to it, and
re-publishing the result is the sender's responsibility, not the operator's.

**Price.** Conversions under 3 MB are free. Above that the price is set by the
size of the file, what it is estimated to become, and how hard the conversion
is to run -- from ⚡6, and never more than ⚡84 -- is shown in MumuCredits
before the conversion is confirmed, and is taken from the balance **when the
conversion starts** — not when it is queued, so a conversion removed from the
queue costs nothing. When the balance does not cover it, the bot asks only for
the Stars needed to make up the difference.

**Cancelling a running conversion does NOT give its ⚡ back.** The note
shown when a file arrives says so.

**A conversion that fails for the bot's reasons gives its ⚡ back
automatically**, to the balance, with the reason: it ran past its time limit
(or was on course to, and was stopped early), it crashed, the result came out larger than the bot could send back for it,
sending it failed, or the bot was restarted in the middle of it. A file the bot
cannot read gets its ⚡ back the same way. A picture too large to convert, or a
format that would come out too large to send, is refused before anything is
charged. MumuCredits come back as MumuCredits; the Stars paid for them are never refunded.
MumuCredits expected back that do not arrive are put right by hand, on request.

## DownloaderBot terms

Everything under [Terms, every bot](#terms-every-bot) applies.

**What it fetches, and copyright.** The bot fetches posts that are already
public and hands them back. It is not a way around a private account, does not
attempt to be one, and will say so rather than try. Downloading something does
not create a right to it. A photograph, a video or a post belongs to whoever
made it, and what happens to it after it has been downloaded — republishing it,
selling it, presenting it as somebody else's own work — is between the person
who downloaded it, the person who made it, and the law. The operator neither
reviews nor licenses any of it. Rights holders who want a specific post to stop
being retrievable should approach the platform hosting it. Remove the post at the
platform: once neither the platform nor the download services the bot asks still
serve it, the bot stops sending it within 12 hours. This bot keeps no copy of any
post. It holds only each person's last download, for 10 minutes, and references to files it
has already sent (see below); before it re-uses one of those it checks, at least
every 12 hours, that the post is still public. It has nothing else to take down.

**The note under files.** Every file the bot sends carries a short copyright
note. A person can turn it off in their own chat, and a group's admins in their
group, with `/disclaimer`: the bot first shows the note in full and turns it off
only when that is confirmed. Turning it off changes nothing above. What happens
to a download stays the responsibility of the person who asked for it.

**The last download.** What the bot has just sent is held on its server for 10
minutes, so that the buttons under it, or the same link sent again, are answered
without fetching the post a second time. It is a convenience, not storage: it is
deleted when the next download replaces it, after 10 minutes, on a restart, or
with `/deletemydata`, and it may be deleted sooner when the server is short of
space. It never lasts past 12 hours after the download. The DownloaderBot privacy
section above has the details.

**References to files already sent.** So that the same post can be sent again
without being fetched again, the bot keeps Telegram's file IDs for what it has
sent, under a scrambled name of the post and not under who asked for it; they hold
nothing about anyone. Before re-using one, the bot checks, at least every 12 hours,
that the post is still public; if the post has been removed, or the bot cannot
tell, it does not send the old file and goes to the platform as usual instead.
References nobody uses are deleted after 90 days. They are a convenience, not storage.
`/refresh`, sent as a reply to a link, has the post fetched again instead, once a day
per post. The DownloaderBot privacy section above has the details.

**Fair share.** There is a daily allowance per person, so that one heavy user
cannot make the bot unusable or unaffordable for everyone else. Working around
it, by any means, is grounds for being blocked.

**Premium users, and everybody else.** Without a donation a video comes in up to 720p and up to 3 minutes long, from any
site; where a site offers one quality only, that one is sent. Any donation through
`/donate`, once and of any size, makes a premium user, for whom 1080p and videos of up to 3 hours are open for good; it is
still a voluntary contribution, and it is not refunded. In a group it is the person who
posted the link whose donation counts, in a channel whoever added the bot. Without a
donation, a video over these limits can be had in a private chat as a large download, on
the terms below, whatever its size. Photos and the sound alone are not limited.

**Large files.** A download over 48 MB costs **⚡7 for the first 100 MB and less
for each 100 MB after (⚡76 for 2000 MB)**.
One large download a week is free for each account, up to 2000 MB, with
nothing to switch on. One that is not used is kept, up to three at a time; one over 1024 MB takes two,
the second from the next week when there is no other; and one that is not
delivered does not count. The week starts on
Monday at 00:00 UTC. The free ones of all accounts together stop for the week once
3 GB have been sent for them; those left are kept. Beyond the free ones
the bot fetches a large file only once large files have been switched on in
`/settings` -- they are off until then -- says before it starts that it
costs MumuCredits, and charges only once the file has arrived. A balance that does
not cover it is charged nothing. A large file that fails for the bot's reasons costs
nothing: its MumuCredits, or the free one it used, go back.
**Stopping one with `/cancel` does NOT give anything back:** the free one is used up, and
MumuCredits already taken stay taken; stopped before the file has arrived, it costs the least
a large file does (⚡7). The bot says so while the download runs. A large file the bot has already sent is sent again at once, from the copy
Telegram keeps: to the same person for nothing, to anybody else for the same price. When it has to be
fetched again -- with `/refresh`, or because that copy is gone -- it is paid for again, and the bot asks first.

**In other chats.** What is typed after the bot's name in any chat is sent to the bot by
Telegram, letter by letter, so that it can answer; the bot reads it for a link and keeps none
of it. Telegram does not say which chat it is. When the result is picked, the post is sent
there in the name of whoever picked it, marked "via" the bot, within the same limits as any
download. On the way the file passes through a private chat of the operator's, without a
name, and is deleted there at once. A person answers for what they post this way as for
anything else they send.

## AnonBot terms

Everything under [Terms, every bot](#terms-every-bot) applies.

A hidden name is not a licence. Threats, harassment, extortion and anything
otherwise illegal are all still exactly those things when the sender is
anonymous, and they are grounds for being blocked by the recipient and by the
operator.

An inbox holder is responsible for the inbox they open. Inviting people to send
things that should not be sent is the holder's doing, not the bot's.

What other people write to a person is theirs to keep or share, and theirs to
answer for. Publishing what somebody wrote anonymously can still harm them, and it is
subject to the same law as sharing any other private correspondence.

Every inbox holder can block a sender permanently, pause new conversations, or
issue a new link that invalidates the old one, and they work immediately. Either
side of a conversation can report a message to the operator (⚠️ Report, or
`/report` as a reply), alone or with the whole conversation; what a report
stores is described under [AnonBot privacy](#anonbot-privacy). The operator
reads reports and can bar an account from the bot. Own messages cannot be
reported. Abuse that involves a Telegram account can also be reported to
Telegram, the only party able to act on the account itself.

**Edits and deletions.** An edit to a message that was already passed on is
carried over to the other side's copy. `/delete`, sent as a reply to one's own
message, deletes it on both sides; Telegram allows that for 48 hours after it
was sent. The other side may have read, copied or saved it before then. When a
guest deletes a message, the inbox owner keeps a short line in its place, so
the guest can still be blocked. The operator can switch this off.
