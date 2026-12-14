"""service/mainaccess.py - who may use the MAIN bot's owner commands (/panal, /ban, /unban, /records)."""
from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery

import config
from service.ui import tiny


class MainOwnerOnly(BaseMiddleware):
    """Inner middleware: only the owner of the main bot (OWNER_ID) passes."""

    text = "only the bot owner can use this"

    async def __call__(self, handler, event, data):
        user = data.get("event_from_user")
        if user is not None and user.id == config.OWNER_ID:
            return await handler(event, data)
        if isinstance(event, CallbackQuery):
            await event.answer(tiny(self.text), show_alert=True)
        else:
            await event.answer(tiny(self.text))
