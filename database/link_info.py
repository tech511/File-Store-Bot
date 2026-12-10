"""database/link_info.py - shareable links, stored in the CLONE OWNER's database.

A link is only a random code. The code points to the saved channel id and
message id(s), so links keep working after a restart and cannot be guessed.

type "single" = made by /genlink     type "batch" = made by /batch
type "tlink"  = made by /tlink: code starts with "tl_", has a duration and
                an expires_at date (a MongoDB TTL index deletes it when it ends)
"""
import secrets
from datetime import datetime, timedelta, timezone

import config

TLINK_PREFIX = "tl_"


def _col(clone):
    return clone.db.db[config.LINK_INFO_COLLECTION]


def _new_code(prefix: str = "") -> str:
    while True:
        code = prefix + secrets.token_urlsafe(8 if prefix else 9)
        if prefix or not code.startswith(TLINK_PREFIX):  # normal links never look like time links
            return code


def _live(kind: str | None = None) -> dict:
    """Filter: links that are not expired (and optionally of one type)."""
    now = datetime.now(timezone.utc)
    flt = {"$or": [{"expires_at": {"$exists": False}}, {"expires_at": {"$gt": now}}]}
    if kind:
        flt["type"] = kind
    return flt


async def create(clone, kind: str, channel_id: int, first_id: int, last_id: int | None = None) -> str:
    """kind = "single" or "batch". Returns the new link code."""
    code = _new_code()
    await _col(clone).insert_one(
        {
            "_id": code,
            "type": kind,
            "channel_id": channel_id,
            "first_id": first_id,
            "last_id": last_id or first_id,
            "created_by": clone.owner_id,
            "created_at": datetime.now(timezone.utc),
        }
    )
    return code


async def create_tlink(clone, mode: str, channel_id: int, first_id: int, last_id: int, duration: int) -> str:
    """mode = "single" or "multi". duration in seconds is saved with the link."""
    try:  # the database itself removes expired links (about once a minute)
        await _col(clone).create_index("expires_at", expireAfterSeconds=0)
    except Exception:
        pass  # delivery and listings also ignore expired links, so this is only a clean-up
    code = _new_code(TLINK_PREFIX)
    now = datetime.now(timezone.utc)
    await _col(clone).insert_one(
        {
            "_id": code,
            "type": "tlink",
            "mode": mode,
            "channel_id": channel_id,
            "first_id": first_id,
            "last_id": last_id,
            "duration": duration,
            "expires_at": now + timedelta(seconds=duration),
            "created_by": clone.owner_id,
            "created_at": now,
        }
    )
    return code


async def get(clone, code: str):
    return await _col(clone).find_one({"_id": code})


async def count(clone, kind: str | None = None) -> int:
    return await _col(clone).count_documents(_live(kind))


async def count_tlinks(clone) -> int:
    """Active (not expired) time links."""
    return await _col(clone).count_documents(_live("tlink"))


async def list_page(clone, page: int, per_page: int, kind: str | None = None) -> list:
    """Newest links first."""
    cursor = _col(clone).find(_live(kind)).sort("created_at", -1).skip(page * per_page).limit(per_page)
    return await cursor.to_list(length=per_page)


async def delete(clone, code: str) -> bool:
    return (await _col(clone).delete_one({"_id": code})).deleted_count > 0


async def delete_all(clone) -> int:
    return (await _col(clone).delete_many({})).deleted_count
