"""database/special_links.py - the special_link page (clone owner's database).

A link becomes SPECIAL the first time the owner customizes it with /link
(custom name, user limit, password, extra files). Its document is MOVED from
link_info to special_link and from then on every change edits ONE field
($set / $unset / $push) - the document is never deleted and re-created.

  _id        stable id = the code the link was created with (never changes, stats use it)
  code       the code people use right now (custom name or the original code)
  extra      [{"c": channel id, "m": message id, "s": size}]  files added with "add file"
  limit      max number of users, missing = no limit
  pw_hash / pw_salt   password (stored hashed, nobody can read it back)
  files / size        cached file count and size of the original files
  everything else is copied from the original link (type, channel_id, first_id, last_id, created_at ...)
"""
import asyncio
import hashlib
import hmac
import secrets
from datetime import datetime, timezone

from pymongo.errors import DuplicateKeyError

import config
from database import link_info, link_stats, monetize_links

_PBKDF_ROUNDS = 120_000


def _col(clone):
    return clone.db.db[config.SPECIAL_LINKS_COLLECTION]


def _now():
    return datetime.now(timezone.utc)


def public_code(doc: dict) -> str:
    """The code people use (works for normal and special documents)."""
    return doc.get("code") or doc["_id"]


def is_protected(doc: dict) -> bool:
    return bool(doc.get("pw_hash"))


# ───────────────────────── lookup ─────────────────────────
async def resolve(clone, code: str):
    """Link by the code people use. Returns (document, is_special) or (None, False)."""
    doc = await link_info.get(clone, code)
    if doc is not None:
        return doc, False
    doc = await _col(clone).find_one({"code": code})
    return doc, doc is not None


async def get_by_id(clone, lid: str):
    """Link by its stable id. Returns (document, is_special) or (None, False)."""
    doc = await _col(clone).find_one({"_id": lid})
    if doc is not None:
        return doc, True
    doc = await link_info.get(clone, lid)
    return doc, False


# ───────────────────────── editing ─────────────────────────
async def promote(clone, lid: str):
    """Make sure the link lives in special_link. Returns its special document (None if it cannot)."""
    doc = await _col(clone).find_one({"_id": lid})
    if doc is not None:
        return doc
    doc = await link_info.get(clone, lid)
    if doc is None or doc.get("type") == "tlink":  # time links cannot be customized
        return None
    try:
        await _col(clone).create_index("code", unique=True)
    except Exception:
        pass  # the checks in rename() still protect the names
    fresh = {k: v for k, v in doc.items() if k != "_id"}
    fresh.update(code=doc["_id"], moved_at=_now())
    await _col(clone).update_one({"_id": lid}, {"$setOnInsert": fresh}, upsert=True)  # safe if two taps race
    await link_info._col(clone).delete_one({"_id": lid})  # saved first, then removed (shortener links stay)
    return await _col(clone).find_one({"_id": lid})


async def set_fields(clone, lid: str, fields: dict | None = None, unset: tuple = ()):
    """Edit ONLY the given fields of the link. Returns the special document, or None."""
    doc = await promote(clone, lid)
    if doc is None:
        return None
    update = {"$set": {**(fields or {}), "updated_at": _now()}}
    if unset:
        update["$unset"] = {name: "" for name in unset}
    await _col(clone).update_one({"_id": lid}, update)
    return await _col(clone).find_one({"_id": lid})


async def rename(clone, lid: str, new_code: str) -> str:
    """Give the link a custom name. Returns "ok", "same", "taken" or "missing".
    The old code stops working (nobody has it anymore) and shortener links follow the new code."""
    doc = await promote(clone, lid)
    if doc is None:
        return "missing"
    old_code = public_code(doc)
    if new_code == old_code:
        return "same"
    if await link_info.get(clone, new_code) or await _col(clone).find_one({"code": new_code}):
        return "taken"
    try:
        await _col(clone).update_one({"_id": lid}, {"$set": {"code": new_code, "updated_at": _now()}})
    except DuplicateKeyError:
        return "taken"
    await monetize_links.retarget(clone, old_code, new_code, f"https://t.me/{clone.username}?start={new_code}")
    return "ok"


async def add_files(clone, lid: str, items: list):
    """items = [{"c": channel id, "m": message id, "s": size}]. Returns the special document."""
    doc = await promote(clone, lid)
    if doc is None:
        return None
    await _col(clone).update_one({"_id": lid}, {"$push": {"extra": {"$each": items}}, "$set": {"updated_at": _now()}})
    return await _col(clone).find_one({"_id": lid})


async def cache_size(clone, lid: str, files: int, size: int):
    """Remember the measured file count / size of the ORIGINAL files (normal or special link)."""
    res = await _col(clone).update_one({"_id": lid}, {"$set": {"files": files, "size": size}})
    if not res.matched_count:
        await link_info.set_fields(clone, lid, {"files": files, "size": size})


# ───────────────────────── password ─────────────────────────
def _hash(password: str, salt: bytes) -> str:
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt, _PBKDF_ROUNDS).hex()


async def set_password(clone, lid: str, password: str):
    salt = secrets.token_bytes(16)
    digest = await asyncio.to_thread(_hash, password, salt)  # slow on purpose, so keep the bot responsive
    return await set_fields(clone, lid, {"pw_hash": digest, "pw_salt": salt.hex()})


async def clear_password(clone, lid: str):
    return await set_fields(clone, lid, unset=("pw_hash", "pw_salt"))


async def verify_password(doc: dict, password: str) -> bool:
    if not is_protected(doc):
        return True
    digest = await asyncio.to_thread(_hash, password, bytes.fromhex(doc["pw_salt"]))
    return hmac.compare_digest(digest, doc["pw_hash"])


# ───────────────────────── listing / deleting ─────────────────────────
async def count_special(clone) -> int:
    return await _col(clone).count_documents({})


async def list_special(clone, page: int, per_page: int) -> list:
    cursor = _col(clone).find({}).sort("created_at", -1).skip(page * per_page).limit(per_page)
    return await cursor.to_list(length=per_page)


async def count_protected(clone) -> int:
    return await _col(clone).count_documents({"pw_hash": {"$exists": True}})


async def count_all(clone) -> int:
    """Normal (not expired) links + special links."""
    return await link_info.count(clone) + await count_special(clone)


async def list_all(clone, page: int, per_page: int) -> list:
    """Normal and special links together, newest first."""
    need = (page + 1) * per_page
    merged = await link_info.list_page(clone, 0, need) + await list_special(clone, 0, need)
    merged.sort(key=lambda d: d["created_at"], reverse=True)
    return merged[page * per_page:need]


async def delete(clone, lid: str) -> bool:
    """Delete one link completely (normal or special) with its shortener links and stats."""
    doc, special = await get_by_id(clone, lid)
    if doc is None:
        return False
    if special:
        await _col(clone).delete_one({"_id": lid})
        await monetize_links.delete_by_code(clone, public_code(doc))
    else:
        await link_info.delete(clone, lid)  # also removes its shortener links
    await link_stats.delete_for(clone, lid)
    return True


async def delete_all_unprotected(clone):
    """"Delete all": removes every link EXCEPT the password protected ones.
    Returns (removed, kept)."""
    kept = await _col(clone).find({"pw_hash": {"$exists": True}}).to_list(length=None)
    kept_ids = [d["_id"] for d in kept]
    kept_codes = [public_code(d) for d in kept]
    removed = (await _col(clone).delete_many({"pw_hash": {"$exists": False}})).deleted_count
    removed += (await link_info._col(clone).delete_many({})).deleted_count
    await monetize_links.delete_except(clone, kept_codes)
    await link_stats.delete_except(clone, kept_ids)
    return removed, len(kept)
