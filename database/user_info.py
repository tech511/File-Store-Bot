"""database/user_info.py - remembers who already started a bot."""
from datetime import datetime, timezone

from aiogram.exceptions import TelegramAPIError

import config
from database import main_db


async def register_in(collection, bot, user):
    """Save the user if new. Returns the saved document, or None if known."""
    if await collection.count_documents({"_id": user.id}, limit=1):
        return None
    bio = ""
    try:
        bio = (await bot.get_chat(user.id)).bio or ""
    except TelegramAPIError:
        pass
    doc = {
        "_id": user.id,
        "name": user.full_name,
        "first_name": user.first_name,
        "last_name": user.last_name,
        "username": user.username,
        "is_premium": bool(user.is_premium),
        "bio": bio,
        "joined": datetime.now(timezone.utc),
        "last_seen": datetime.now(timezone.utc),
    }
    # upsert + $setOnInsert is atomic: two fast /start can never save twice
    res = await collection.update_one({"_id": user.id}, {"$setOnInsert": doc}, upsert=True)
    return doc if res.upserted_id is not None else None


async def register(bot, user):
    """Main bot version: saves into the platform database."""
    return await register_in(main_db()[config.USER_INFO_COLLECTION], bot, user)


async def count() -> int:
    return await main_db()[config.USER_INFO_COLLECTION].count_documents({})


async def list_page(page: int, per_page: int) -> list:
    """Newest users first."""
    cursor = main_db()[config.USER_INFO_COLLECTION].find({}).sort("joined", -1).skip(page * per_page).limit(per_page)
    return await cursor.to_list(length=per_page)


async def get(user_id: int):
    return await main_db()[config.USER_INFO_COLLECTION].find_one({"_id": user_id})


async def find_username(username: str):
    """A user by @username (case-insensitive, exact)."""
    import re
    return await main_db()[config.USER_INFO_COLLECTION].find_one(
        {"username": {"$regex": f"^{re.escape(username)}$", "$options": "i"}}
    )
