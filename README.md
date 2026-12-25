# MumuBots

A family of five Telegram bots that share one codebase, one Docker image and one Postgres database:

- **StickerBot**: turns pictures, GIFs, videos and other stickers into Telegram sticker packs, in a private chat or
  in a group (reply to a picture with `/add`).
- **ConvertBot**: converts files between formats: images, RAW photos, documents, presentations (PowerPoint, through
  LibreOffice), Word and Excel files, spreadsheets, archives, video, and text recognition (OCR).
- **DownloaderBot**: downloads media from Instagram, TikTok, Twitter/X, Pinterest and Reddit links, in a private chat
  or, added to a group, from the links posted there. For some videos a private chat first gets a card: a button per
  quality, with its size, and one for just the sound; nothing is downloaded or counted until a tap.
- **AnonBot**: anonymous-question inboxes.
- **ManagerBot**: the operator's control panel: status, usage, problem reports, broadcasts, backups, restarts.

The public bots speak English, Uzbek and Russian, and take optional Telegram Stars payments for heavy jobs.

## The tree

| Where | What |
|---|---|
| `bots/<bot>_bot/` | one folder per bot (below); its name is also the bot's database schema |
| `shared/` | code every bot gets its own copy of (below); `shared/security/` holds the keys and the walls |
| `scripts/` | operator scripts, run by hand |
| `tests/` | the test suite; each file says what it checks in its first lines |
| [main.py](main.py) | the launcher: loads every bot, runs them, supervises processes |
| [.env.example](.env.example) | every setting, with what it does |
| [LEGAL.md](LEGAL.md) | privacy policy and terms; every public bot's `/privacy` and `/terms` link here |
| [LICENSE](LICENSE) · [LICENSING.md](LICENSING.md) | AGPL-3.0-or-later, and why |
| [Dockerfile](Dockerfile), [start.sh](start.sh) | the image, and what it starts: the volume handed to the bots' user, then the bots without privileges |
| `docker-compose.yml`, `railway.json` | a local Postgres, the Railway service |

The code carries its own notes, as comments beside what they explain (why it is written the way it is, and
the requests behind it). Notes on the files under `security/` folders are kept privately.

Every bot folder has the same core: `bot.py` (the handlers and `main()`, which builds the Application and
starts polling), `db.py` (the bot's tables, in its own schema), `i18n.py` (its texts in English, Uzbek and
Russian) and `db_merge.py` (a one-off merge of two databases, run with `main.py --module`; not ManagerBot).
The rest is the bot's own:

**StickerBot** (`bots/sticker_bot/`, settings prefix `SBOT_`): Makes Telegram sticker packs out of pictures, GIFs, videos and other stickers, in a private chat or in a group.
- `group_mode.py`: StickerBot in group chats, and retagging a sticker by replying to it
- `sticker_ops.py`: adding a sticker and changing its emoji, for private chats and groups alike
- `image_utils.py`: any picture as a PNG that Telegram accepts as a static sticker
- `video_sticker.py`: GIFs and videos as video stickers that fit Telegram's limits
- `emoji_utils.py`: telling an emoji message from anything else
- `import_utils.py`: copying stickers in from another pack, or from a WhatsApp pack file

**ConvertBot** (`bots/convert_bot/`, settings prefix `CBOT_`): Converts files between formats, and reads the text in pictures and scanned PDFs, on its own machine.
- `formats.py`: what can be converted to what, and what this host can actually do
- `jobs.py`: the conversion queue, and what happens to the MumuCredits (⚡)
- `convert_runner.py`: the Telegram side of one conversion job
- `convert_worker.py`: one conversion, in a process of its own, walled in
- `convert_utils.py`: the image, audio and video conversions, and the price table
- `doc_convert.py`: documents: PDF, Word, EPUB, Markdown, HTML
- `office_convert.py`: Office files through LibreOffice, one fresh process and profile per job
- `ocr_convert.py`: text from pictures and scanned PDFs, recognised on this machine
- `data_convert.py`: structured data: CSV, JSON, XML, YAML, spreadsheets
- `archive_convert.py`: archives: opened, checked and packed again
- `raw_convert.py`: camera RAW photos

**DownloaderBot** (`bots/downloader_bot/`, settings prefix `DBOT_`): Sends back the media behind a link to a public post, in a private chat, a group or a channel.
- `platforms.py`: which site a link belongs to, and the two pages read for their text
- `resolvers.py`: a link turned into files, through whichever route still works
- `video.py`: the yt-dlp route
- `net.py`: one HTTP client for the process, and the check that only public addresses are fetched
- `routewatch.py`: a daily check of every download route
- `delivery_cache.py`: the last download, kept for ten minutes for its buttons
- `sent_files.py`: Telegram's file ids of posts already sent, so a post goes again without a download
- `large_files.py`: downloads over 48 MB: off until switched on, then paid for
- `merge.py`: an album as one PDF or ZIP
- `cards.py`: a text post as a picture
- `groups.py`: what a group's settings are, and how a tap changes them
- `channels.py`: the same for a channel
- `inline.py`: inline mode: a post put into any chat by typing the bot's name and its link there
- `probe.py`: a command-line check of every route against sample links

**AnonBot** (`bots/anon_bot/`, settings prefix `ABOT_`): Anonymous inboxes: a permanent link anyone can write to, and a threaded conversation after that.
- `anon_logic.py`: the parts that need no Telegram: cutting long messages, the flood limit

**ManagerBot** (`bots/manager_bot/`, settings prefix `MBOT_`): The operator's bot: status, usage, problem reports, broadcasts, backups, restarts. Since 3.0.0 it is also the family's contact bot: anybody else who writes to it reaches the operator. Its texts file holds only what the people writing in read; the operator's texts stay in English.
- `contact.py`: the contact bot: a stranger's message to the operator, and the reply back
- `monitoring.py`: ManagerBot's own logging, crash and activity tracking
- `family_db.py`: the whole database as an archive (`/backup`), and loading one back
- `reserve_copies.py`: the nightly and the volume's reserve copies

**shared/** (each bot imports these by bare name, `import family_link`; ManagerBot does not get `shared_features`, see `NOT_FOR` in main.py):
- `family_link.py`: the family bus: commands and events between ManagerBot and the others, the ⚡ wallet, heartbeats, usage
- `shared_features.py`: what every public bot does the same way: `/donate`, `/balance`, `/privacy`, `/feedback`, the flood limit, monitoring
- `lifecycle.py`: surviving a redeploy: saving and handing over work in progress
- `problems.py`: every problem a person can run into, by code, with its text and what the operator is told
- `live_message.py`: one progress message that keeps updating while it is the last thing in the chat
- `report_cards.py`: AnonBot's reports as the operator sees them, in ManagerBot or in AnonBot, without either account
- `big_files.py`: files past the Bot API's limits, moved over MTProto
- `pricing.py`: what a job costs the machine, and what it is sold for in ⚡
- `resources.py`: what the machine allows, and what each bot may count on
- `security/`: the offline key for backups, the erasure notes, the walls around programs that open strangers' files, the scrubbing of secrets from logs, and the one-way opening of what versions up to 3.0.0 sealed with a data key (see Security below)

**scripts/**: `scan_secrets.py` refuses a commit or a CI run that would publish a secret (`--install` puts it in a clone's pre-commit hook). `security/`: `backup_key.py` makes the offline key pair for backups, or prints the public half of one; `open_sealed_data.py` opens what versions up to 3.0.0 sealed with the data key (the bots do it themselves at start; the script is for a dry run, a restored copy and TestBot); `restore_reserve.py` restores the database from a reserve copy, and forgets again whoever erased since. Each says how it is run with `--help`.

## How it fits together

The bots run from one process by default. They share one Postgres database, with a schema per bot plus a
`family` schema for what they share (the bus between ManagerBot and the others, the ⚡ wallet, heartbeats,
usage, redeploy state).

The bot code is written as if each bot were alone: `bot.py` does `import db`, `import i18n`,
`import family_link`. main.py makes that work for five bots in one interpreter:

- **One package per bot.** `register(bot)` creates an empty package named after the folder (`sticker_bot`,
  ...). `_BotFinder` resolves `sticker_bot.db` to `bots/sticker_bot/db.py`, and `sticker_bot.family_link`
  to `shared/family_link.py`: every bot gets **its own copy** of each shared module, with its own globals,
  pool and state. Shared modules form one flat name space, `shared/security/` included; two with the same
  name stop the start.
- **Bare imports stay inside the bot.** `import db` becomes `import sticker_bot.db` for any name the bot
  owns (its files plus the shared ones). Third-party imports pass through unchanged.
- **Settings per bot.** Inside a bot, `os.environ` / `os.getenv` is a view: `CBOT_FOO` overrides `FOO` for
  ConvertBot only, and `DB_SCHEMA` is the folder name.
- **A data folder per bot.** Each module's `__file__` is `data/<bot>/<name>.py`, so what a bot writes next
  to "itself" (logs, a per-bot `.env`) lands in `data/<bot>/`, not in the code.
- `NOT_FOR` in main.py lists shared modules a bot does not get (ManagerBot has no `shared_features`).

Heavy or risky work runs in a child process, `python main.py --module <key> <json job>`, with that bot's
imports and settings: `convert_bot.convert_worker` (every conversion, memory-capped and walled in),
`big_files` (transfers over MTProto), `<bot>_bot.db_merge` (one-off merges, by hand).

`MUMU_PROCESSES` decides how the bots are split: `one` (default) runs them all in one asyncio loop;
`separate` gives each its own process; `manager;convert` gives those two a process each and the rest one
together. With more than one process the parent supervises and restarts a crashed child while the others
carry on. `BOTS=convert,sticker` limits which bots run at all (for splitting across services).

## Quick start (local)

Requirements: Python 3.11, `ffmpeg` on PATH, a Postgres database (`docker compose up -d` starts one), and bot
tokens from [@BotFather](https://t.me/BotFather).

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env               # then fill in DATABASE_URL, ADMIN_ID and the tokens
python main.py --check             # loads every bot without starting it
python main.py                     # runs every bot that has a token
```

`python main.py convert sticker` runs only those two; `python main.py --list` shows which bots have tokens.

## Deploying on Railway

1. Create a project with a Postgres database (or use Supabase and copy its session-pooler URL).
2. Add a service from this repository. It builds from the `Dockerfile` (`railway.json` sets this up).
3. Set the variables from `.env.example` on the service: at least `DATABASE_URL`, `ADMIN_ID`, and
   `<PREFIX>_TOKEN` / `<PREFIX>_USERNAME` for each bot that should run.
4. Set `BACKUP_PUBLIC_KEY` to the offline key's public half, and keep the private half somewhere
   safe: backups cannot be opened without it. A database written by 3.0.0 or earlier also needs its
   data key once, as a file on a volume that `DATA_KEY_FILE` points at (never a variable: Railway
   keeps every deployment's variables), until the first start of 3.1.0 has opened what it sealed.

Run a single replica: two copies polling the same token split its updates between them.
To split the bots across services, give each service the same image and its own `BOTS=` list.

> Railway reads `railway.json` only for services that already used it, and only until 2027-01-01
> (its docs, read 2026-12-10). A new service may not read it at all, so set the same values in its
> settings. `.railway/railway.ts` is the draft replacement; read its header before applying it.

## Working on the code

| What changes | Where it goes |
|---|---|
| What one bot does | `bots/<bot>_bot/` (handlers in `bot.py`, tables in `db.py`, texts in `i18n.py`) |
| Something every public bot does | `shared/` (each bot gets its own copy) |
| Keys, backups' encryption, walls around strangers' files | `shared/security/` |
| A new module for one bot | `bots/<bot>_bot/<name>.py`, then `import <name>` from that bot's code |
| A new shared module | `shared/<name>.py`; add it to `NOT_FOR` in `main.py` for bots that must not get it |
| How the bots are started or supervised | `main.py` |
| A one-off operator script | `scripts/` |
| Why a piece of code is the way it is | a comment beside it |

Rules that keep the bots apart:

- Inside bot code, import bot modules by bare name (`import db`, `import family_link`). Never
  `from sticker_bot import ...` and never `sys.path` tricks. Tests and scripts go through
  `main.register()` + `importlib.import_module("<bot>_bot.<name>")`, as `tests/conftest.py` does.
- Read settings with `os.environ` / `os.getenv` inside the bot module; main.py gives each bot its own view.
- Every user-facing text goes in that bot's `i18n.py`, in all three languages (en, uz, ru), and says what
  happens rather than who does it ("The file has been converted.").
- A bot's tables live in its own schema (`DB_SCHEMA`); cross-bot state goes through `family_link`.
- Anything new that is kept about people is described in `LEGAL.md` and the bot's `/privacy` text, with how
  long it is kept.

To add a sixth bot: create `bots/<name>_bot/bot.py` with a `main()` that builds a `telegram.ext.Application`
and calls `run_polling()`, add `db.py` / `i18n.py` as the others do, and add a line to `BOTS` in `main.py`
with its display name and settings prefix.

Before pushing:

```bash
pip install -r requirements-dev.txt
docker compose up -d               # the local Postgres the tests use by default
python main.py --check             # every bot loads; worker, OCR and ffprobe self-tests
pytest tests                       # creates and drops a database named mumu_tests (TEST_ADMIN_URL to move it)
python scripts/scan_secrets.py --install   # once per clone: every commit is scanned for secrets first
```

CI runs the same, audits the dependencies and builds the Docker image. Files use LF line endings
(`.gitattributes`).

## Licence

[AGPL-3.0-or-later](LICENSE): anybody may run, change and share these bots, and anybody who runs a
changed version as a public service has to publish their changes. [LICENSING.md](LICENSING.md)
explains why (in short: ConvertBot depends on PyMuPDF, which is AGPL). What the bots keep about
people, and their terms of use, are in [LEGAL.md](LEGAL.md).

## Security

How the bots keep what they hold about people, and their own keys, out of reach. The notes on these files and the operator's runbooks are kept privately, outside this repository. `shared/security/` holds:

- `unseal.py` and `vault.py`: until 3.0.0 personal data was sealed with a data key (keyed pseudonyms for ids, AES-256-GCM for what had to be read back); since 3.1.0 it is stored plain, and each bot opens what is still sealed in its schema at start. Both go once no database written by 3.0.0 is left
- `offline_key.py`: encrypting backups to an offline key (the standard age format); the bots hold only its public half
- `reserve.py`: the erasure notes that keep a restored copy from bringing back someone who used `/deletemydata`
- `sandbox.py`: the walls around the programs that open strangers' files
- `redact.py`: secrets scrubbed from logs, alerts and problem reports

**Personal data at rest.** Stored as it is: people and chats by their Telegram ids, usernames as Telegram gave
them. Until 3.1.0 AnonBot's ids, saved conversation state and some names were sealed with a data key kept on the
server's volume; the operator judged that layer not worth its cost, and 3.1.0 removed it (a one-way migration at
its first start). The database is reached only over TLS, and what is in it is protected by the host's access
controls and by the encrypted backups below, not by encryption of its own.

**Backups.** Every reserve copy and every backup sent to the operator is encrypted to an offline key (X25519,
in the standard `age` format). The bots hold only the public half, so nothing on the server can open a copy.
In production a backup that cannot be encrypted is not sent, unless the operator explicitly allows plain
backups. No copy older than 30 days is restored, and
the erasure notes make a restore forget again everyone who used `/deletemydata` since the copy was made.

**Strangers' files.** Files people send are opened only by programs walled in for that one job: ffmpeg and
ffprobe, LibreOffice, and the conversion worker. They run with no secrets in their environment, can read only
the system's own folders and the job's folder and write only the latter, and cannot open internet connections
or trace other processes (Landlock and a seccomp filter, on Linux). A conversion that runs past its time limit
is killed. Archives are checked against path tricks and zip bombs before they are opened.

**The running bots.** Tokens, the database address and the keys are taken out of the process environment at
start, so no program the bots start inherits them; the process cannot be read or traced by other processes of
the same user and leaves no core dump. Logs, alerts and problem reports have secrets removed before they are
written or sent. Connections to a database that is not on the same machine must be encrypted (TLS). The image
starts as root only to hand everything to an unprivileged user with no capabilities.

**Fetching links.** DownloaderBot fetches only public addresses: every name is resolved and checked, the
connection goes to the checked address, and every redirect is checked again.

**The repository.** A commit or a CI run that would publish a token, a key or a cookie file is refused
(`scripts/scan_secrets.py`); CI pins its actions by commit and audits the
dependencies.

Never commit `.env`, cookie files or the data key; `.gitignore` excludes them. A vulnerability is reported
privately, never in a public issue: [.github/SECURITY.md](.github/SECURITY.md) says how.

## Credits

Much of this code was written with Claude, Anthropic's AI assistant, directed and reviewed by the operator.
