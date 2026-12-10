"""database/db.py - the connection to ONE clone owner's own MongoDB.

Same logic as the main bot's user_info, but users are saved into the
clone owner's database, never into the platform database.
"""
from motor.motor_asyncio import AsyncIOMotorClient
from pymongo.errors import ConfigurationError, InvalidURI, OperationFailure, ServerSelectionTimeoutError

import config
from database import user_info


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
