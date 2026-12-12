"""database/setting_info.py - clone settings, stored in the CLONE OWNER's database.

One document per clone (_id = bot id) that also keeps the owner id.
A copy lives in memory (clone.settings) so handlers stay fast.
"""
from copy import deepcopy
from datetime import datetime, timezone

from pymongo.errors import PyMongoError

import config
from service.ui import kb, link_btn, tiny

DEFAULTS = {
    "texts": {},
    "images": {},
    "fsub": {"enabled": False, "channels": [], "premium_bypass": False},
    "auto_del": 0,
    "db_channels": [],   # up to config.MAX_DB_CHANNELS storage channels
    "log_channel": None,
    "buttons": {},       # "post" / "autodel" -> {"text", "url"}
    "admins": [],        # [{"id", "name", "username", "added_at"}]
    "protect": False,    # protect content: normal users cannot forward / save the files
    "points": 0,         # points every user gets per day (0 = the use point button is hidden)
    "shortener": None,   # {"domain", "api", "tutorial"} - set from /setting
}

_DEFAULT_TEXT = {
    "start": config.CLONE_START_CAPTION,
    "help": config.CLONE_HELP_CAPTION,
    "about": config.CLONE_ABOUT_CAPTION,
    "fsub": config.CLONE_FSUB_CAPTION,
    "autodel": config.CLONE_AUTODEL_CAPTION,
    "shortener": config.CLONE_SHORTENER_CAPTION,
}
_DEFAULT_IMAGE = {
    "start": config.CLONE_START_IMAGE,
    "help": config.CLONE_HELP_IMAGE,
    "about": config.CLONE_ABOUT_IMAGE,
    "fsub": config.CLONE_FSUB_IMAGE,
    "autodel": config.CLONE_AUTODEL_IMAGE,
    "shortener": config.CLONE_SHORTENER_IMAGE,
}


MAX_BUTTONS = 5       # link buttons per type ("post" and "autodel")
BUTTONS_PER_ROW = 2   # automatic layout: 2 buttons in one row


def get_buttons(settings: dict, key: str) -> list:
    """The owner's buttons of one type. Older versions saved a single button (a dict)."""
    value = settings.get("buttons", {}).get(key)
    if not value:
        return []
    return [value] if isinstance(value, dict) else list(value)


def button_rows(buttons: list) -> list:
    """Automatic layout: 2 per row, so 5 buttons become 2 + 2 + 1."""
    items = [link_btn(b["text"], b["url"]) for b in buttons]
    return [items[i:i + BUTTONS_PER_ROW] for i in range(0, len(items), BUTTONS_PER_ROW)]


def button_markup(settings: dict, key: str):
    """Keyboard for a file / notice message, or None when no button is set."""
    rows = button_rows(get_buttons(settings, key))
    return kb(*rows) if rows else None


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
