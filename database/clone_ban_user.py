"""database/clone_ban_user.py - the ban_user page, stored in the CLONE OWNER's database.

Banning MOVES the user document from the users page to ban_user (with the
reason, date and who banned). Unbanning moves it back, so the bot always
knows whether a person is a normal user or a banned one.
"""
from datetime import datetime, timezone

import config

_BAN_FIELDS = ("reason", "banned_at", "banned_by")
_PREMIUM_FIELDS = ("premium_since", "expires_at", "promoted_by")  # a banned user loses premium


def _users(db):
    return db.db[config.CLONE_USERS_COLLECTION]


def _bans(db):
    return db.db[config.BAN_USERS_COLLECTION]


async def ban(db, user_id: int, reason: str, banned_by: int) -> str:
    """Returns "ok", "already" (already banned) or "missing" (not in users / premium)."""
    if await _bans(db).count_documents({"_id": user_id}, limit=1):
        return "already"
    source = _users(db)
    doc = await source.find_one({"_id": user_id})
    if doc is None:  # a premium user can be banned too (premium ends)
        source = db.db[config.PREMIUM_USERS_COLLECTION]
        doc = await source.find_one({"_id": user_id})
    if doc is None:
        return "missing"
    doc = {k: v for k, v in doc.items() if k not in _PREMIUM_FIELDS}
    doc.update(reason=reason, banned_at=datetime.now(timezone.utc), banned_by=banned_by)
    await _bans(db).replace_one({"_id": user_id}, doc, upsert=True)  # save the ban first...
    await source.delete_one({"_id": user_id})                        # ...then remove from users / premium
    return "ok"


async def unban(db, user_id: int) -> bool:
    """Moves the user back to the normal users page. False if not banned."""
    doc = await _bans(db).find_one({"_id": user_id})
    if doc is None:
        return False
    restored = {k: v for k, v in doc.items() if k not in _BAN_FIELDS}
    await _users(db).replace_one({"_id": user_id}, restored, upsert=True)
    await _bans(db).delete_one({"_id": user_id})
    return True


async def load_banned(db) -> dict:
    """{user id: reason} for every banned user (loaded once, kept in memory)."""
    result = {}
    async for doc in _bans(db).find({}, {"reason": 1}):
        result[doc["_id"]] = doc.get("reason", config.DEFAULT_BAN_REASON)
    return result


async def count(db) -> int:
    return await _bans(db).count_documents({})


async def list_page(db, page: int, per_page: int) -> list:
    """Most recently banned first."""
    cursor = _bans(db).find({}).sort("banned_at", -1).skip(page * per_page).limit(per_page)
    return await cursor.to_list(length=per_page)


async def get(db, user_id: int):
    """The ban document of one user (or None)."""
    return await _bans(db).find_one({"_id": user_id})
