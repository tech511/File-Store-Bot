"""service/session.py - one short-lived, private session per user (and per bot).

Used whenever the bot waits for a secret or an answer (bot token, database
link, new text...). Sessions live only in memory, expire after SESSION_TTL
and are wiped as soon as the job is done.
"""
import time
from dataclasses import dataclass, field

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiogram.types import Message

import config


@dataclass
class Session:
    kind: str
    data: dict = field(default_factory=dict)
    expires: float = 0.0
    prompt: tuple | None = None  # (chat_id, message_id) of the question we asked


_sessions: dict[tuple[int, int], Session] = {}  # key = (bot id, user id)


def _purge():
    now = time.time()
    for key in [k for k, s in _sessions.items() if s.expires < now]:
        del _sessions[key]


def start(bot_id: int, user_id: int, kind: str, **data) -> Session:
    _purge()
    session = Session(kind, data, time.time() + config.SESSION_TTL)
    _sessions[(bot_id, user_id)] = session
    return session


def get(bot_id: int, user_id: int) -> Session | None:
    session = _sessions.get((bot_id, user_id))
    if session and session.expires < time.time():
        del _sessions[(bot_id, user_id)]
        return None
    return session


def set_prompt(session: Session, message: Message):
    session.prompt = (message.chat.id, message.message_id)


async def end(bot: Bot, user_id: int):
    """Destroy the session and delete the question message."""
    session = _sessions.pop((bot.id, user_id), None)
    if session and session.prompt:
        try:
            await bot.delete_message(*session.prompt)
        except TelegramAPIError:
            pass


def has_session(*prefixes: str):
    """aiogram filter: true when the user has a session whose kind starts with one of the prefixes."""

    async def _filter(message: Message, bot: Bot):
        if message.from_user is None:
            return False
        if message.text and message.text.startswith("/"):
            return False  # commands are never answers
        session = get(bot.id, message.from_user.id)
        if session and session.kind.startswith(prefixes):
            return {"session": session}
        return False

    return _filter
