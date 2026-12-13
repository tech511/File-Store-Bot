"""service/filesize.py - size of the file inside a message, and measuring a range of channel messages."""
import asyncio
import logging

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramRetryAfter

log = logging.getLogger("filesize")

_KINDS = ("document", "video", "audio", "voice", "video_note", "animation", "sticker")


def of(message) -> int | None:
    """Bytes of the file in this message. None = the message holds no file."""
    for kind in _KINDS:
        obj = getattr(message, kind, None)
        if obj:
            return getattr(obj, "file_size", 0) or 0
    photo = getattr(message, "photo", None)
    if photo:
        return getattr(photo[-1], "file_size", 0) or 0
    return None


async def measure(bot: Bot, chat_id: int, channel_id: int, ids: list, progress=None, pause: float = 0.3):
    """Counts the files and adds their sizes by forwarding them one by one to `chat_id`
    (the Bot API gives no other way) and deleting the copy right away.

    Returns (files, size) or None when nothing could be measured (for example the
    channel does not allow forwarding)."""
    files = size = 0
    for done, message_id in enumerate(ids, 1):
        for _ in range(3):
            try:
                sent = await bot.forward_message(chat_id, channel_id, message_id, disable_notification=True)
            except TelegramRetryAfter as error:
                await asyncio.sleep(error.retry_after + 1)
                continue
            except TelegramAPIError:
                sent = None  # deleted message, or forwarding not allowed
            break
        else:
            sent = None
        if sent is not None:
            value = of(sent)
            if value is not None:
                files += 1
                size += value
            try:
                await bot.delete_message(chat_id, sent.message_id)
            except TelegramAPIError:
                pass
        if progress and done % 20 == 0:
            await progress(done, len(ids))
        await asyncio.sleep(pause)
    return (files, size) if files else None
