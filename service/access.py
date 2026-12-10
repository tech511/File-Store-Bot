"""service/access.py - who may do what inside a clone bot.

owner  = the person who created the clone (id comes from the platform registry)
admin  = a normal user the owner promoted from /setting -> add admin
"""
from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery

from service.ui import tiny


def is_owner(clone, user_id: int) -> bool:
    return user_id == clone.owner_id


def is_admin(clone, user_id: int) -> bool:
    return any(a["id"] == user_id for a in clone.settings.get("admins", []))


def is_staff(clone, user_id: int) -> bool:
    return is_owner(clone, user_id) or is_admin(clone, user_id)


class OwnerOnly(BaseMiddleware):
    """Inner middleware: only the owner passes. Everybody else gets a polite refusal."""

    text = "only the bot owner can use this"

    def allowed(self, clone, user_id: int) -> bool:
        return is_owner(clone, user_id)

    async def __call__(self, handler, event, data):
        if self.allowed(data["clone"], data["event_from_user"].id):
            return await handler(event, data)
        if isinstance(event, CallbackQuery):
            await event.answer(tiny(self.text), show_alert=True)
        else:
            await event.answer(tiny(self.text))


class StaffOnly(OwnerOnly):
    """Owner + admins (used by /genlink, /batch, /del_link and /setting)."""

    text = "only the bot owner and admins can use this"

    def allowed(self, clone, user_id: int) -> bool:
        return is_staff(clone, user_id)
