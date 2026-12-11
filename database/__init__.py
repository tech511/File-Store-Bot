"""One shared connection to the PLATFORM database (the owner's own MongoDB)."""
from motor.motor_asyncio import AsyncIOMotorClient

import config

_client = None


def main_db():
    global _client
    if _client is None:
        _client = AsyncIOMotorClient(config.DATABASE_URL, serverSelectionTimeoutMS=8000)
    return _client[config.MAIN_DB_NAME]
