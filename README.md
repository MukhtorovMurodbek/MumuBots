# MumuBots

A family of five Telegram bots with shared database:

**StickerBot**: turns pictures, GIFs, videos and other stickers into Telegram sticker packs, in a private chat or
in a group (reply to a picture with `/add`).

**ConvertBot**: converts files between formats: images, RAW photos, documents, presentations (PowerPoint, through
LibreOffice), Word and Excel files, spreadsheets, archives, video, and text recognition (OCR).

**DownloaderBot**: downloads media from Instagram, TikTok, Twitter/X, Pinterest and Reddit links, in a private chat,
through inline commands or, added to a group, from the links posted there. For some videos a
private chat first gets a card: a button per quality, with its size, and one for just the sound; nothing is downloaded
or counted until a tap.

**AnonBot**: anonymous-question inboxes.

**ManagerBot**: the operator's control panel: status, usage, problem reports, broadcasts, backups, restarts.

The public bots speak English, Uzbek and Russian, and take optional Telegram Stars payments for heavy jobs.

## Run your own

Needed: Python 3.11, `ffmpeg`, a Postgres database (`docker compose up -d` starts one) and bot tokens from
[@BotFather](https://t.me/BotFather).

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env               # then fill it in
python main.py --check             # loads every bot without starting it
python main.py                     # runs every bot that has a token
```

- **Required:** `DATABASE_URL`, `ADMIN_ID`, and `<PREFIX>_TOKEN` and `<PREFIX>_USERNAME` for each bot that should run.
- **Shown to users:** `LEGAL_URL` (a privacy policy and terms; [LEGAL.md](LEGAL.md) belongs to the original bots, so
  write your own), `OPERATOR_CONTACT` and `BRAND`.
- Everything else is optional and listed in [.env.example](.env.example).
- DownloaderBot sees links in a group only as an admin, or with `/setprivacy` off in BotFather.

`python main.py convert sticker` runs only those two, and `python main.py --list` shows which bots have tokens.

**On Railway:** make a project with a Postgres database, add a service from the repository, and set the same variables
on it. Run one replica: two copies on one token split its updates. `BOTS=convert,sticker` limits what a service runs.
All five bots fit in one service, which takes the least memory.

**Backups:** ManagerBot sends the database every night and on `/backup`. `python main.py --module offline_key` makes the
key pair they are encrypted to: put the public half in `BACKUP_PUBLIC_KEY` and keep the private half off the server.
`python main.py --module manager.restore --help` restores one.

## The code

| Where | What |
|---|---|
| `main.py` | starts, supervises and checks the bots |
| `bots/<bot>/` | `sticker`, `convert`, `download`, `anon`, `manager`: `bot.py` has the handlers, `db.py` the tables, `i18n.py` the texts |
| `shared/` | modules every bot gets its own copy of; `shared/names.py` lists the bots and their names |
| `shared/security/` | encrypted backups, walls around programs that open strangers' files, secrets kept out of logs |
| `tests/` | one file per bot, and `test_main.py` for the rest |

Each bot is loaded as a package of its own. Inside it, `import db` means its own `db.py`, a shared module is imported by
its bare name, and `os.environ` is that bot's view: `CBOT_X` overrides `X` for ConvertBot alone. The bots share one
database, with a schema per bot and a `family` schema for what they have in common.

To add a bot: `bots/<name>/bot.py` with a `main()` that ends in `run_polling()`, and a line in `shared/names.py`.

```bash
pip install -r requirements-dev.txt
pytest tests                        # uses the Postgres from docker compose (TEST_ADMIN_URL for another)
python scan_secrets.py --install    # once per clone: refuses a commit with a secret in it
```

## Security

- Files people send are opened only by programs without network access, secrets or a view of other files (Linux).
- Tokens and the database address are kept out of the environment of every program the bots start, and out of logs.
- DownloaderBot fetches public addresses only. The database is reached over TLS.
- Ids and usernames are stored as they are, not encrypted; backups are encrypted. AnonBot stores no messages, except
  reported ones for 90 days.

Report a vulnerability privately: [.github/SECURITY.md](.github/SECURITY.md).

## Licence

[AGPL-3.0-or-later](LICENSE): anybody may run, change and share these bots, and whoever runs a changed version as a
public service has to publish the changes.

Much of this code was written with Claude, Anthropic's AI assistant.
