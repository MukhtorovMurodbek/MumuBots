from __future__ import annotations

import base64
import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path

import db
import family_link
import offline_key

logger = logging.getLogger(__name__)

RESERVE_DIR = os.environ.get("RESERVE_DIR", "").strip()

KEEP_DAYS = 30

JOURNAL_NAME = "erasures.jsonl"

BOT = __name__.partition(".")[0]


def journal_path() -> "Path | None":
    return Path(RESERVE_DIR) / JOURNAL_NAME if RESERVE_DIR else None


# The id encrypted to the offline key while backups are (BACKUP_PUBLIC_KEY), else None: the note then
# keeps the plain id (3.1.0; until then it was sealed with the data key).
def _encrypted_id(user_id: int) -> "bytes | None":
    try:
        public = offline_key.recipient()
    except offline_key.OfflineKeyError:
        logger.exception("Erasure notes keep the plain id: the offline key is not usable")
        public = None
    return offline_key.encrypt(b"%d" % int(user_id), public) if public else None


def note_erasure(user_id: int) -> bool:
    try:
        sealed = _encrypted_id(user_id)
    except Exception:
        logger.exception("An erasure could not be noted")
        return False
    plain = None if sealed is not None else int(user_id)
    now = datetime.now(timezone.utc)
    kept = False
    try:
        with db.pooled() as conn:
            conn.execute(
                f"INSERT INTO {family_link.FAMILY_SCHEMA}.erasures (bot, db_schema, sealed_user, user_id, erased_at) "
                f"VALUES (%s, %s, %s, %s, %s)",
                (BOT, db.DB_SCHEMA, sealed, plain, now))
            conn.commit()
        kept = True
    except Exception:
        logger.exception("An erasure could not be noted in the database")
    path = journal_path()
    if path is not None:
        note = {"bot": BOT, "db_schema": db.DB_SCHEMA, "at": now.isoformat()}
        if sealed is not None:
            note["user"] = base64.b64encode(sealed).decode("ascii")
        else:
            note["user_id"] = plain
        try:
            with open(path, "a", encoding="ascii") as handle:
                handle.write(json.dumps(note) + "\n")
                handle.flush()
                os.fsync(handle.fileno())
            kept = True
        except OSError:
            logger.exception("An erasure could not be noted on the reserve volume")
    return kept
