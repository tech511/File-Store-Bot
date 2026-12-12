"""database/premium_user.py - the premium_user page, stored in the CLONE OWNER's database.

Promoting a user MOVES the document from the users page to premium_user (with
the date it started, the end date and who promoted). Removing premium (or the
end date passing) moves it back, so the bot always knows whether a person is a
normal user or a premium user.

expires_at = None means lifetime.
"""
import math
from datetime import datetime, timedelta, timezone

import config

_PREMIUM_FIELDS = ("premium_since", "expires_at", "promoted_by")


def collection_name() -> str:
    return config.PREMIUM_USERS_COLLECTION


def _users(db):
    return db.db[config.CLONE_USERS_COLLECTION]


def _prem(db):
    return db.db[config.PREMIUM_USERS_COLLECTION]


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _utc(value: datetime) -> datetime:
    """MongoDB returns naive UTC datetimes."""
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _live() -> dict:
    """Filter: premium that has not ended (lifetime has no end date)."""
    return {"$or": [{"expires_at": None}, {"expires_at": {"$gt": _now()}}]}


def days_left(doc: dict):
    """None = lifetime, otherwise the days left (a started day counts as a full day)."""
    expires = doc.get("expires_at")
    if expires is None:
        return None
    seconds = (_utc(expires) - _now()).total_seconds()
    return max(0, math.ceil(seconds / 86400))


async def _demote(db, doc: dict):
    """premium page -> normal users page."""
    restored = {k: v for k, v in doc.items() if k not in _PREMIUM_FIELDS}
    await _users(db).replace_one({"_id": doc["_id"]}, restored, upsert=True)  # save first...
    await _prem(db).delete_one({"_id": doc["_id"]})                          # ...then remove


async def get(db, user_id: int):
    """The premium document, or None. A user whose time ended is moved back right here."""
    doc = await _prem(db).find_one({"_id": user_id})
    if doc is None:
        return None
    expires = doc.get("expires_at")
    if expires is not None and _utc(expires) <= _now():
        await _demote(db, doc)
        return None
    return doc


async def purge_expired(db) -> list:
    """Moves every ended premium user back to the users page. Returns their ids."""
    moved = []
    async for doc in _prem(db).find({"expires_at": {"$lte": _now()}}):
        await _demote(db, doc)
        moved.append(doc["_id"])
    return moved


async def add(db, user_id: int, days, by: int):
    """days = number of days, or None for lifetime.

    Returns (result, expires) where result is
      "added"          normal user moved to premium
      "extended"       was already premium: the time is added on top
      "lifetime_kept"  already lifetime, nothing to change
      "missing"        the user is not in the users page
    """
    now = _now()
    doc = await _prem(db).find_one({"_id": user_id})
    if doc is not None:
        current = doc.get("expires_at")
        if current is None:
            return "lifetime_kept", None
        current = _utc(current)
        ended = current <= now  # ended but not cleaned up yet: this is a fresh start
        expires = None if days is None else max(current, now) + timedelta(days=days)
        await _prem(db).update_one({"_id": user_id}, {"$set": {"expires_at": expires, "promoted_by": by}})
        return ("added" if ended else "extended"), expires

    user = await _users(db).find_one({"_id": user_id})
    if user is None:
        return "missing", None
    expires = None if days is None else now + timedelta(days=days)
    user.update(premium_since=now, expires_at=expires, promoted_by=by)
    await _prem(db).replace_one({"_id": user_id}, user, upsert=True)  # save premium first...
    await _users(db).delete_one({"_id": user_id})                     # ...then remove from users
    return "added", expires


async def remove(db, user_id: int) -> bool:
    """Premium page -> users page. False if the user is not premium."""
    doc = await _prem(db).find_one({"_id": user_id})
    if doc is None:
        return False
    await _demote(db, doc)
    return True


async def count(db) -> int:
    return await _prem(db).count_documents(_live())


async def list_page(db, page: int, per_page: int) -> list:
    """Newest premium users first (only the ones that have not ended)."""
    cursor = _prem(db).find(_live()).sort("premium_since", -1).skip(page * per_page).limit(per_page)
    return await cursor.to_list(length=per_page)
