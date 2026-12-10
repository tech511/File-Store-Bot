"""plugin/del_link.py - /del_link: delete links (owner only).

/del_link          -> numbered list with delete buttons + delete all (asks twice)
/del_link <link>   -> finds that exact link and deletes it after confirmation
"""
import re

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject
from aiogram.types import CallbackQuery, Message
from pymongo.errors import PyMongoError

from database import link_info
from plugin.genlink import link_url
from plugin.setting import DB_ERROR, NEED_DB
from plugin.show_links import NO_PREVIEW, build_view, describe
from service import session as sess
from service.access import StaffOnly
from service.ui import back_close, btn, kb, mono, tiny

URL_RE = re.compile(r"(?:https?://)?t\.me/([A-Za-z0-9_]+)\?start=([A-Za-z0-9_-]+)")
CODE_RE = re.compile(r"[A-Za-z0-9_-]{6,64}")


def extract_code(clone, text: str):
    """Full link of THIS bot or a bare code -> code (else None)."""
    match = URL_RE.fullmatch(text)
    if match:
        return match.group(2) if match.group(1).lower() == clone.username.lower() else None
    return text if CODE_RE.fullmatch(text) else None


async def edit(cb: CallbackQuery, text: str, markup):
    try:
        await cb.message.edit_text(text, reply_markup=markup, link_preview_options=NO_PREVIEW)
    except TelegramBadRequest:
        pass


async def show_list(cb: CallbackQuery, clone, page: int):
    text, markup = await build_view(clone, page, prefix="dl", deletable=True)
    await edit(cb, text, markup)


async def cmd_del_link(message: Message, bot: Bot, clone, command: CommandObject):
    await sess.end(bot, message.from_user.id)
    if not clone.db.connected:
        return await message.answer(tiny(NEED_DB))
    try:
        if not command.args:  # /del_link -> list
            text, markup = await build_view(clone, 0, prefix="dl", deletable=True)
            return await message.answer(text, reply_markup=markup, link_preview_options=NO_PREVIEW)
        # /del_link <link> -> exact search, then confirm
        code = extract_code(clone, command.args.strip())
        doc = await link_info.get(clone, code) if code else None
    except PyMongoError:
        return await message.answer(tiny(DB_ERROR))
    if doc is None:
        return await message.answer(tiny("link not found. send the full link or its code."))
    text = "\n".join(
        [
            f"⚠ <b>{tiny('delete this link?')}</b>",
            "",
            mono(link_url(clone, doc["_id"])),
            tiny(describe(doc)),
            "",
            tiny("anyone who opens it afterwards will see invalid link."),
        ]
    )
    await message.answer(
        text,
        reply_markup=kb([btn("yes, delete", f"dl:yes:{doc['_id']}"), btn("no", "close")]),
        link_preview_options=NO_PREVIEW,
    )


async def on_callback(cb: CallbackQuery, bot: Bot, clone):
    if not clone.db.connected:
        return await cb.answer(tiny(NEED_DB), show_alert=True)
    parts = cb.data.split(":")
    action = parts[1]
    try:
        if action == "page":
            await show_list(cb, clone, int(parts[2]))

        elif action == "del":  # delete one from the list, stay on the page
            if not await link_info.delete(clone, parts[2]):
                await cb.answer(tiny("this link is already deleted."), show_alert=True)
            else:
                await cb.answer(tiny("deleted ✅"))
            await show_list(cb, clone, int(parts[3]))
            return

        elif action == "all":  # delete all: first confirmation
            total = await link_info.count(clone)
            text = "\n".join(
                [
                    f"⚠ <b>{tiny('delete all links?')}</b>",
                    "",
                    tiny(f"this removes all {total} links and cannot be undone."),
                    tiny("anyone who opens them afterwards will see invalid link."),
                ]
            )
            await edit(cb, text, kb([btn("yes, delete all", "dl:allyes"), btn("no", "dl:page:0")]))

        elif action == "allyes":  # delete all: confirmed
            removed = await link_info.delete_all(clone)
            await edit(cb, tiny(f"deleted {removed} links ✅"), kb([btn("close", "close")]))

        elif action == "yes":  # /del_link <link>: confirmed
            done = await link_info.delete(clone, parts[2])
            await edit(cb, tiny("link deleted ✅" if done else "this link is already deleted."), kb([btn("close", "close")]))
    except PyMongoError:
        return await cb.answer(tiny(DB_ERROR), show_alert=True)
    await cb.answer()


def build_router() -> Router:
    router = Router()
    router.message.filter(F.chat.type == "private")
    owner = StaffOnly()  # owner + admins
    router.message.middleware(owner)
    router.callback_query.middleware(owner)
    router.message.register(cmd_del_link, Command("del_link"))
    router.callback_query.register(on_callback, F.data.startswith("dl:"))
    return router
