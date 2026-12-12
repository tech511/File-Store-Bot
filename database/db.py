"""database/db.py - the connection to ONE clone owner's own MongoDB.

Same logic as the main bot's user_info, but users are saved into the
clone owner's database, never into the platform database.

It also keeps the daily POINTS of every user (page user_points):
  {_id: user id, day: "2026-12-11", used: points spent that day}
A new UTC day starts with 0 spent, so every user gets fresh points every day.
"""
from datetime import datetime, timezone

from motor.motor_asyncio import AsyncIOMotorClient
from pymongo.errors import (
    ConfigurationError,
    DuplicateKeyError,
    InvalidURI,
    OperationFailure,
    ServerSelectionTimeoutError,
)

import config
from database import user_info


def _today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _reason(error: Exception) -> str:
    """Short, safe reason (never contains the link or password)."""
    if isinstance(error, OperationFailure):
        return "authentication failed"
    if isinstance(error, ServerSelectionTimeoutError):
        return "could not reach the server"
    if isinstance(error, (InvalidURI, ConfigurationError)):
        return "invalid link"
    return "connection failed"


class CloneDB:
    def __init__(self):
        self.client = None
        self.db = None
        self.connected = False

    async def connect(self, url: str):
        """Returns (ok, reason)."""
        client = None
        try:
            client = AsyncIOMotorClient(url, serverSelectionTimeoutMS=5000)
            await client.admin.command("ping")
            db = client.get_default_database(default=config.CLONE_DEFAULT_DB_NAME)
        except Exception as error:
            if client is not None:
                client.close()
            return False, _reason(error)
        self.client, self.db, self.connected = client, db, True
        return True, "connected"

    async def disconnect(self):
        if self.client is not None:
            self.client.close()
        self.client = self.db = None
        self.connected = False

    async def ping(self) -> bool:
        if self.client is None:
            return False
        try:
            await self.client.admin.command("ping")
            self.connected = True
        except Exception:
            self.connected = False
        return self.connected

    async def register(self, bot, user):
        """Save a new clone user. Returns the document if new, else None."""
        return await user_info.register_in(self.db[config.CLONE_USERS_COLLECTION], bot, user)

    async def count_users(self) -> int:
        try:
            return await self.db[config.CLONE_USERS_COLLECTION].count_documents({})
        except Exception:
            return 0

    async def list_users(self, page: int, per_page: int) -> list:
        """Newest users first."""
        cursor = self.db[config.CLONE_USERS_COLLECTION].find({}).sort("joined", -1).skip(page * per_page).limit(per_page)
        return await cursor.to_list(length=per_page)

    # ───────────── daily points (skip the ads) ─────────────
    def _points(self):
        return self.db[config.POINTS_COLLECTION]

    async def refresh_points(self, user_id: int, daily: int) -> int:
        """Points this user still has TODAY (daily = the amount the owner set).

        Nothing is stored here: a user who has not spent anything today simply
        has all `daily` points, so a new day (00:00 UTC) refreshes everybody.
        """
        doc = await self._points().find_one({"_id": user_id})
        used = doc.get("used", 0) if doc and doc.get("day") == _today() else 0
        return max(0, daily - used)

    async def spend_point(self, user_id: int, daily: int) -> bool:
        """Uses ONE point. False when no point is left today. Safe against double taps."""
        if daily <= 0:
            return False
        today, col = _today(), self._points()
        # 1) already used something today and still below the limit -> +1 (atomic)
        res = await col.update_one({"_id": user_id, "day": today, "used": {"$lt": daily}}, {"$inc": {"used": 1}})
        if res.modified_count:
            return True
        # 2) first use of a new day (or first use ever) -> start the day at 1
        try:
            res = await col.update_one(
                {"_id": user_id, "day": {"$ne": today}}, {"$set": {"day": today, "used": 1}}, upsert=True
            )
        except DuplicateKeyError:
            return False  # the record is from today and is already at the limit
        return bool(res.modified_count or res.upserted_id is not None)
