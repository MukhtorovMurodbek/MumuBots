# ManagerBot

[↑ bots](../README.md)

The operator's bot: status, usage, problem reports, broadcasts, backups, restarts. Since 3.0.0 it is also the family's contact bot: anybody else who writes to it reaches the operator. Settings prefix `MBOT_`, database schema `manager_bot`. Its texts file holds only what the people writing in read; the operator's texts stay in English.

| File | What it is |
|---|---|
| [bot.py](bot.py) · [notes](bot.md) | the handlers and `main()`: every operator command |
| [contact.py](contact.py) · [notes](contact.md) | the contact bot: a stranger's message to the operator, and the reply back |
| [i18n.py](i18n.py) · [notes](i18n.md) | the texts the people writing in read, in en, uz and ru |
| [db.py](db.py) · [notes](db.md) | ManagerBot's tables |
| [monitoring.py](monitoring.py) · [notes](monitoring.md) | ManagerBot's own logging, crash and activity tracking |
| [family_db.py](family_db.py) · [notes](family_db.md) | the whole database as an archive (`/backup`), and loading one back |
| [reserve_copies.py](reserve_copies.py) · [notes](reserve_copies.md) | the nightly and the volume's reserve copies |

Code every bot uses is in [shared/](../../shared/README.md).
