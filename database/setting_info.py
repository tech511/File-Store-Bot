"""database/setting_info.py - clone settings, stored in the CLONE OWNER's database.

One document per clone (_id = bot id) that also keeps the owner id.
A copy lives in memory (clone.settings) so handlers stay fast.
"""
from copy import deepcopy
from datetime import datetime, timezone

from pymongo.errors import PyMongoError

import config
from service.ui import tiny

DEFAULTS = {
    "texts": {},
    "images": {},
    "fsub": {"enabled": False, "channels": []},
    "auto_del": 0,
    "db_channels": [],   # up to config.MAX_DB_CHANNELS storage channels
    "log_channel": None,
    "buttons": {},       # "post" / "autodel" -> {"text", "url"}
    "admins": [],        # [{"id", "name", "username", "added_at"}]
}

_DEFAULT_TEXT = {
    "start": config.CLONE_START_CAPTION,
    "help": config.CLONE_HELP_CAPTION,
    "about": config.CLONE_ABOUT_CAPTION,
    "fsub": config.CLONE_FSUB_CAPTION,
    "autodel": config.CLONE_AUTODEL_CAPTION,
}
_DEFAULT_IMAGE = {
    "start": config.CLONE_START_IMAGE,
    "help": config.CLONE_HELP_IMAGE,
    "about": config.CLONE_ABOUT_IMAGE,
    "fsub": config.CLONE_FSUB_IMAGE,
    "autodel": config.CLONE_AUTODEL_IMAGE,
}


def get_text(settings: dict, key: str) -> str:
    """Owner's custom text (HTML) or the tiny-styled default from config."""
    return settings.get("texts", {}).get(key) or tiny(_DEFAULT_TEXT[key])


def get_image(settings: dict, key: str) -> str:
    return settings.get("images", {}).get(key) or _DEFAULT_IMAGE[key]


async def load(db, owner_id: int, bot_id: int):
    """Load (or create) this clone's settings from a freshly connected DB.

    Returns None when the database already belongs to ANOTHER owner, so two
    owners can never share (and read) the same database.
    """
    col = db.db[config.SETTING_INFO_COLLECTION]
    if await col.find_one({"owner_id": {"$ne": owner_id}}, {"_id": 1}):
        return None
    doc = await col.find_one({"_id": bot_id})
    if doc is None:
        doc = {
            "_id": bot_id,
            "owner_id": owner_id,
            "created_at": datetime.now(timezone.utc),
            **deepcopy(DEFAULTS),
        }
        await col.insert_one(doc)
    # older versions kept ONE storage channel in "db_channel": move it into the new list
    if doc.get("db_channel") and not doc.get("db_channels"):
        doc["db_channels"] = [doc["db_channel"]]
        await col.update_one({"_id": bot_id}, {"$set": {"db_channels": doc["db_channels"]}, "$unset": {"db_channel": ""}})
    doc.pop("db_channel", None)
    return doc


def _apply(settings: dict, path: str, value):
    *parents, last = path.split(".")
    node = settings
    for part in parents:
        node = node.setdefault(part, {})
    if value is None:
        node.pop(last, None)
    else:
        node[last] = value


async def save(clone, path: str, value) -> bool:
    """Edit ONE section (dotted path, e.g. "texts.start"). value=None removes it."""
    if not clone.db.connected:
        return False
    operation = {"$unset": {path: ""}} if value is None else {"$set": {path: value}}
    try:
        await clone.db.db[config.SETTING_INFO_COLLECTION].update_one({"_id": clone.bot_id}, operation)
    except PyMongoError:
        return False
    _apply(clone.settings, path, value)
    return True
