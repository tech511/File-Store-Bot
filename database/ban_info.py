"""database/ban_info.py - users banned from the MAIN bot (platform database, page ban_info).

Banning MOVES the user document from user_info to ban_info (with the reason,
date and who banned). Unbanning moves it back. BANNED keeps {user id: reason}
in memory so the guard in handler/ban.py is instant.
"""
from datetime import datetime, timezone

import config
from database import main_db

BANNED: dict = {}
_BAN_FIELDS = ("reason", "banned_at", "banned_by")


def _users():
    return main_db()[config.USER_INFO_COLLECTION]


def _bans():
    return main_db()[config.BAN_INFO_COLLECTION]


async def load():
    """Called once at startup."""
    BANNED.clear()
    async for doc in _bans().find({}, {"reason": 1}):
        BANNED[doc["_id"]] = doc.get("reason", config.DEFAULT_BAN_REASON)


async def ban(user_id: int, reason: str, banned_by: int, name: str = "", username: str | None = None) -> str:
    """Returns "ok" or "already". A person who never started the bot gets a small stub document."""
    if await _bans().count_documents({"_id": user_id}, limit=1):
        return "already"
    doc = await _users().find_one({"_id": user_id})
    if doc is None:
        now = datetime.now(timezone.utc)
        doc = {"_id": user_id, "name": name or "unknown", "first_name": name or "unknown", "last_name": None,
               "username": username, "is_premium": False, "bio": "", "joined": now, "last_seen": now}
    doc.update(reason=reason, banned_at=datetime.now(timezone.utc), banned_by=banned_by)
    await _bans().replace_one({"_id": user_id}, doc, upsert=True)  # save the ban first...
    await _users().delete_one({"_id": user_id})                    # ...then remove from users
    BANNED[user_id] = reason
    return "ok"


async def unban(user_id: int) -> bool:
    doc = await _bans().find_one({"_id": user_id})
    if doc is None:
        return False
    restored = {k: v for k, v in doc.items() if k not in _BAN_FIELDS}
    await _users().replace_one({"_id": user_id}, restored, upsert=True)
    await _bans().delete_one({"_id": user_id})
    BANNED.pop(user_id, None)
    return True


async def count() -> int:
    return await _bans().count_documents({})


async def list_page(page: int, per_page: int) -> list:
    cursor = _bans().find({}).sort("banned_at", -1).skip(page * per_page).limit(per_page)
    return await cursor.to_list(length=per_page)


async def get(user_id: int):
    return await _bans().find_one({"_id": user_id})


async def find_username(username: str):
    """A banned user by @username (case-insensitive, exact)."""
    import re
    return await _bans().find_one({"username": {"$regex": f"^{re.escape(username)}$", "$options": "i"}})
