"""database/bot_info.py - the clone registry (platform database).

Encrypted: bot token, bot username, database link.  Plain: bot id, owner id.
The bot id is already public (it is the first part of the token) and is
needed as a unique key. After a restart, all_active() gives every clone back.
"""
import logging
from datetime import datetime, timezone

from cryptography.fernet import Fernet

import config
from database import main_db

log = logging.getLogger("bot_info")
_fernet = Fernet(config.ENCRYPTION_KEY.encode())


def _enc(text: str) -> str:
    return _fernet.encrypt(text.encode()).decode()


def _dec(text: str) -> str:
    return _fernet.decrypt(text.encode()).decode()


def _col():
    return main_db()[config.BOT_INFO_COLLECTION]


def _decode(doc: dict) -> dict:
    return {
        "bot_id": doc["_id"],
        "user_id": doc["user_id"],
        "token": _dec(doc["bot_token"]),
        "username": _dec(doc["bot_username"]),
        "db_url": _dec(doc["db_url"]) if doc.get("db_url") else None,
        "active": doc.get("active", True),
    }


async def ensure_indexes():
    await _col().create_index("user_id")


async def save_bot(bot_id: int, user_id: int, token: str, username: str):
    await _col().update_one(
        {"_id": bot_id},
        {
            "$set": {
                "user_id": user_id,
                "bot_token": _enc(token),
                "bot_username": _enc(username),
                "active": True,
            },
            "$setOnInsert": {"db_url": None, "created_at": datetime.now(timezone.utc)},
        },
        upsert=True,
    )


async def get_bot(bot_id: int):
    doc = await _col().find_one({"_id": bot_id})
    return _decode(doc) if doc else None


async def get_by_owner(user_id: int):
    doc = await _col().find_one({"user_id": user_id})
    return _decode(doc) if doc else None


async def count() -> int:
    return await _col().count_documents({})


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
