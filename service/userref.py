"""service/userref.py - find a user from a @username, a user id or a forwarded message."""
import re

import config
from database import premium_user


async def lookup(clone, message):
    """Returns (doc, status, error). status = "normal" | "premium" | "banned".
    May raise PyMongoError (the caller shows a database error)."""
    origin = message.forward_origin
    user_id = username = None
    if origin is not None:
        if origin.type != "user":
            return None, None, "that forward hides the sender. send the user id or username instead."
        user_id = origin.sender_user.id
    elif message.text:
        text = message.text.strip()
        if text.isdigit():
            user_id = int(text)
        elif re.fullmatch(r"@?[A-Za-z][A-Za-z0-9_]{3,31}", text):
            username = text.lstrip("@")
    if user_id is None and username is None:
        return None, None, "send a username, a user id, or forward a message from the user."

    query = {"_id": user_id} if user_id is not None else {"username": {"$regex": f"^{re.escape(username)}$", "$options": "i"}}
    for status, name in (
        ("normal", config.CLONE_USERS_COLLECTION),
        ("premium", premium_user.collection_name()),
        ("banned", config.BAN_USERS_COLLECTION),
    ):
        doc = await clone.db.db[name].find_one(query)
        if doc:
            return doc, status, None
    return None, None, "this user is not in your database."
