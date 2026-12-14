"""service/seen.py - keeps "last seen", premium status and names of users up to date.

Runs on every update but writes to the database at most once per
INTERVAL seconds per user, so it stays cheap.
"""
import time
from datetime import datetime, timezone

from aiogram import BaseMiddleware

import config

INTERVAL = 120   # seconds between two writes for the same user
MAX_TRACKED = 5000  # keeps memory small: the table is simply reset when it grows


class SeenTracker(BaseMiddleware):
    def __init__(self):
        self._last: dict[int, float] = {}  # one tracker per clone = isolated memory

    async def __call__(self, handler, event, data):
        user, clone = data.get("event_from_user"), data["clone"]
        if user and not user.is_bot:
            clone.touch()  # the clone is in use (the main bot pauses clones nobody uses for 7 days)
        if user and not user.is_bot and clone.db.connected:
            now = time.monotonic()
            if now - self._last.get(user.id, 0) > INTERVAL:
                if len(self._last) >= MAX_TRACKED:
                    self._last.clear()
                self._last[user.id] = now
                fresh = {"$set": {
                    "last_seen": datetime.now(timezone.utc),
                    "name": user.full_name,
                    "first_name": user.first_name,
                    "last_name": user.last_name,
                    "username": user.username,
                    "is_premium": bool(user.is_premium),
                }}
                try:  # no upsert: unknown / banned users are simply not touched
                    done = await clone.db.db[config.CLONE_USERS_COLLECTION].update_one({"_id": user.id}, fresh)
                    if not done.matched_count:  # not a normal user: maybe a premium user
                        await clone.db.db[config.PREMIUM_USERS_COLLECTION].update_one({"_id": user.id}, fresh)
                except Exception:
                    pass
        return await handler(event, data)
