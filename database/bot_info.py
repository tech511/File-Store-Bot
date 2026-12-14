"""database/bot_info.py - the clone registry (platform database).

Encrypted: bot token, bot username, database link.  Plain: bot id, owner id.
The bot id is already public (it is the first part of the token) and is
needed as a unique key. After a restart, all_active() gives every clone back.

state of a clone:
  running    polling right now (active = True)
  paused     stopped on purpose by the user, or automatically after IDLE_DAYS without use
  revoked    the token was changed in BotFather, the owner has to "fix it" with the new token
  suspended  the owner was banned from the main bot
A user can own several clones.
"""
import logging
from datetime import datetime, timezone

from cryptography.fernet import Fernet

import config
from database import main_db

log = logging.getLogger("bot_info")
_fernet = Fernet(config.ENCRYPTION_KEY.encode())

STATES = ("running", "paused", "revoked", "suspended")


def _enc(text: str) -> str:
    return _fernet.encrypt(text.encode()).decode()


def _dec(text: str) -> str:
    return _fernet.decrypt(text.encode()).decode()


def _col():
    return main_db()[config.BOT_INFO_COLLECTION]


def _utc(value):
    """MongoDB returns naive UTC datetimes."""
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def _decode(doc: dict) -> dict:
    created = _utc(doc.get("created_at"))
    return {
        "bot_id": doc["_id"],
        "user_id": doc["user_id"],
        "token": _dec(doc["bot_token"]),
        "username": _dec(doc["bot_username"]),
        "db_url": _dec(doc["db_url"]) if doc.get("db_url") else None,
        "active": doc.get("active", True),
        # clones saved before states existed: active = running, inactive = revoked token
        "state": doc.get("state") or ("running" if doc.get("active", True) else "revoked"),
        "paused_by": doc.get("paused_by"),
        "created_at": created,
        "last_active": _utc(doc.get("last_active")) or created,
    }


def _safe_decode(doc: dict) -> dict:
    """Like _decode, but a document that cannot be decrypted still shows up (for the owner's panel)."""
    try:
        return _decode(doc)
    except Exception:
        log.exception("could not decrypt clone %s (wrong ENCRYPTION_KEY?)", doc.get("_id"))
        created = _utc(doc.get("created_at"))
        return {"bot_id": doc["_id"], "user_id": doc.get("user_id", 0), "token": "", "username": "?", "db_url": None,
                "active": False, "state": doc.get("state") or "revoked", "paused_by": None,
                "created_at": created, "last_active": created}


async def ensure_indexes():
    await _col().create_index("user_id")


async def save_bot(bot_id: int, user_id: int, token: str, username: str):
    now = datetime.now(timezone.utc)
    await _col().update_one(
        {"_id": bot_id},
        {
            "$set": {
                "user_id": user_id,
                "bot_token": _enc(token),
                "bot_username": _enc(username),
                "active": True,
                "state": "running",
                "last_active": now,
            },
            "$setOnInsert": {"db_url": None, "created_at": now},
        },
        upsert=True,
    )


async def get_bot(bot_id: int):
    doc = await _col().find_one({"_id": bot_id})
    return _decode(doc) if doc else None


async def get_by_owner(user_id: int):
    """First clone of a user (kept for old callers). Use list_by_owner for all of them."""
    doc = await _col().find_one({"user_id": user_id})
    return _decode(doc) if doc else None


async def list_by_owner(user_id: int) -> list:
    """Every clone of one user, oldest first."""
    docs = await _col().find({"user_id": user_id}).sort("created_at", 1).to_list(length=None)
    return [_safe_decode(d) for d in docs]


async def count_by_owner(user_id: int) -> int:
    return await _col().count_documents({"user_id": user_id})


async def count() -> int:
    return await _col().count_documents({})


async def count_state(state: str) -> int:
    if state == "running":  # old documents have no state: active = running
        return await _col().count_documents({"$or": [{"state": "running"}, {"state": None, "active": True}]})
    return await _col().count_documents({"state": state})


async def all_docs() -> list:
    """Every clone (any state), oldest first. Used by the owner's panel."""
    docs = await _col().find({}).sort("created_at", 1).to_list(length=None)
    return [_safe_decode(d) for d in docs]


async def all_active() -> list:
    result = []
    async for doc in _col().find({"active": True}):
        try:
            result.append(_decode(doc))
        except Exception:
            log.exception("could not decrypt clone %s (wrong ENCRYPTION_KEY?)", doc.get("_id"))
    return result


async def set_db_url(bot_id: int, url: str):
    await _col().update_one({"_id": bot_id}, {"$set": {"db_url": _enc(url)}})


async def clear_db_url(bot_id: int):
    await _col().update_one({"_id": bot_id}, {"$set": {"db_url": None}})


async def set_active(bot_id: int, active: bool):
    await _col().update_one({"_id": bot_id}, {"$set": {"active": active}})


async def set_state(bot_id: int, state: str, paused_by: str | None = None):
    """Changes ONE clone's state. Only "running" clones are started again after a restart."""
    fields = {"state": state, "active": state == "running", "paused_by": paused_by if state == "paused" else None}
    if state == "running":
        fields["last_active"] = datetime.now(timezone.utc)  # a fresh start: the idle clock begins again
    await _col().update_one({"_id": bot_id}, {"$set": fields})


async def touch(bot_id: int):
    """The clone was used just now."""
    await _col().update_one({"_id": bot_id}, {"$set": {"last_active": datetime.now(timezone.utc)}})


async def delete_bot(bot_id: int) -> bool:
    """Removes the clone from the platform (the owner's own database is never touched)."""
    return (await _col().delete_one({"_id": bot_id})).deleted_count > 0


async def replace_token(bot_id: int, token: str, username: str):
    """The owner sent a new token: save it encrypted and mark the clone running again."""
    await _col().update_one(
        {"_id": bot_id},
        {"$set": {"bot_token": _enc(token), "bot_username": _enc(username), "active": True, "state": "running",
                  "paused_by": None, "last_active": datetime.now(timezone.utc)}},
    )


async def suspend_owner(user_id: int) -> list:
    """The owner was banned: every RUNNING clone of this user is suspended. Returns their ids."""
    ids = [d["_id"] async for d in _col().find({"user_id": user_id, "active": True})]
    for bot_id in ids:
        await _col().update_one({"_id": bot_id}, {"$set": {"state": "suspended", "active": False, "paused_by": None}})
    return ids


async def unsuspend_owner(user_id: int) -> list:
    """The owner was unbanned: suspended clones run again. Returns their (decoded) documents."""
    result = []
    async for doc in _col().find({"user_id": user_id, "state": "suspended"}):
        await set_state(doc["_id"], "running")
        fresh = await _col().find_one({"_id": doc["_id"]})
        result.append(_safe_decode(fresh))
    return result


async def shift_last_active(seconds: float):
    """The platform was offline for `seconds`: that time does not count as "unused"."""
    from datetime import timedelta
    now = datetime.now(timezone.utc)
    async for doc in _col().find({"active": True}):
        last = _utc(doc.get("last_active") or doc.get("created_at"))
        if last is not None:
            await _col().update_one({"_id": doc["_id"]}, {"$set": {"last_active": min(now, last + timedelta(seconds=seconds))}})


async def get_heartbeat():
    doc = await main_db()[config.PLATFORM_STATE_COLLECTION].find_one({"_id": "heartbeat"})
    return _utc(doc["at"]) if doc else None


async def set_heartbeat():
    await main_db()[config.PLATFORM_STATE_COLLECTION].update_one(
        {"_id": "heartbeat"}, {"$set": {"at": datetime.now(timezone.utc)}}, upsert=True
    )
