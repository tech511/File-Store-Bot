"""database/link_stats.py - who used which link (clone owner's database, page link_stats).

Every link has a STABLE id (lid = the code it was created with; it never changes,
even when the owner gives the link a custom name).

  {_id: "<lid>:<user id>", lid, uid, first_at, uses}   one document per user
  {_id: "#<lid>", lid, users, uses}                    counters of the link

claim() also enforces the "set limit" of a link, atomically.
"""
from datetime import datetime, timezone

from pymongo.errors import DuplicateKeyError

import config


def _col(clone):
    return clone.db.db[config.LINK_STATS_COLLECTION]


async def claim(clone, lid: str, user_id: int, limit: int | None = None) -> str:
    """A user is about to get the files of link `lid`.

    Returns "new" (first time, a slot was taken), "repeat" (already counted before)
    or "full" (first time, but the user limit of the link is reached).
    """
    col, counter, rec = _col(clone), "#" + lid, f"{lid}:{user_id}"
    try:  # unique _id: a double tap can never count one person twice
        await col.insert_one({"_id": rec, "lid": lid, "uid": user_id, "first_at": datetime.now(timezone.utc), "uses": 1})
    except DuplicateKeyError:
        await col.update_one({"_id": rec}, {"$inc": {"uses": 1}})
        await col.update_one({"_id": counter}, {"$inc": {"uses": 1}, "$setOnInsert": {"lid": lid}}, upsert=True)
        return "repeat"
    flt = {"_id": counter, "users": {"$lt": limit}} if limit else {"_id": counter}
    try:  # +1 user only while the counter is below the limit (atomic)
        await col.update_one(flt, {"$inc": {"users": 1, "uses": 1}, "$setOnInsert": {"lid": lid}}, upsert=True)
    except DuplicateKeyError:  # the counter exists but is not below the limit
        await col.delete_one({"_id": rec})
        return "full"
    return "new"


async def release(clone, lid: str, user_id: int):
    """Undo a "new" claim (the files could not be sent, so the slot is given back)."""
    col = _col(clone)
    if (await col.delete_one({"_id": f"{lid}:{user_id}"})).deleted_count:
        await col.update_one({"_id": "#" + lid}, {"$inc": {"users": -1, "uses": -1}})


async def new_users(clone, lid: str) -> int:
    """People whose very first /start of this bot was this link (they carry ref = lid)."""
    total = 0
    for name in (config.CLONE_USERS_COLLECTION, config.PREMIUM_USERS_COLLECTION, config.BAN_USERS_COLLECTION):
        total += await clone.db.db[name].count_documents({"ref": lid})
    return total


async def summary(clone, lid: str) -> dict:
    doc = await _col(clone).find_one({"_id": "#" + lid}) or {}
    return {"users": max(0, doc.get("users", 0)), "uses": max(0, doc.get("uses", 0)), "new": await new_users(clone, lid)}


async def users_of(clone, lid: str) -> int:
    doc = await _col(clone).find_one({"_id": "#" + lid}) or {}
    return max(0, doc.get("users", 0))


async def delete_for(clone, lid: str):
    await _col(clone).delete_many({"lid": lid})


async def delete_except(clone, keep_lids: list):
    """Used by "delete all": removes the stats of every link except the kept ones."""
    await _col(clone).delete_many({"lid": {"$nin": keep_lids}})
