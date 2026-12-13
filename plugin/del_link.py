"""plugin/del_link.py - /del_link: delete links (owner + admins).

/del_link          -> numbered list with delete buttons + delete all (asks twice)
/del_link <link>   -> finds that exact link and deletes it after confirmation

Password protected links (see /link) are special:
  * deleting one needs its password (nobody can delete it without it)
  * "delete all" removes every other link and KEEPS the protected ones
"""
import re

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.filters import Command, CommandObject
from aiogram.types import CallbackQuery, Message
from pymongo.errors import PyMongoError

from database import special_links
from plugin.genlink import link_url
from plugin.setting import DB_ERROR, NEED_DB
from plugin.show_links import NO_PREVIEW, build_view, describe
from service import linkgate
from service import session as sess
from service.access import StaffOnly
from service.session import has_session
from service.ui import btn, kb, mono, tiny

URL_RE = re.compile(r"(?:https?://)?t\.me/([A-Za-z0-9_]+)\?start=([A-Za-z0-9_-]+)")
CODE_RE = re.compile(r"[A-Za-z0-9_-]{3,64}")  # custom link names can be 3 letters long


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


async def ask_password(target: Message, bot: Bot, user_id: int, doc: dict, page: int | None = None):
    """A protected link: nothing is deleted before the right password is sent."""
    await sess.end(bot, user_id)
    session = sess.start(bot.id, user_id, "dlpw", lid=doc["_id"], page=page)
    text = "\n".join([
        f"🔒 <b>{tiny('password protected')}</b>",
        "",
        tiny(describe(doc)),
        "",
        tiny("send the password of this link to delete it."),
        tiny("if you forgot it, this link cannot be deleted."),
    ])
    prompt = await target.answer(text, reply_markup=kb([btn("cancel", "dl:cancel")]), link_preview_options=NO_PREVIEW)
    sess.set_prompt(session, prompt)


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
        doc = (await special_links.resolve(clone, code))[0] if code else None
    except PyMongoError:
        return await message.answer(tiny(DB_ERROR))
    if doc is None:
        return await message.answer(tiny("link not found. send the full link or its code."))
    if special_links.is_protected(doc):
        return await ask_password(message, bot, message.from_user.id, doc)
    text = "\n".join(
        [
            f"⚠ <b>{tiny('delete this link?')}</b>",
            "",
            mono(link_url(clone, special_links.public_code(doc))),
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


async def on_password(message: Message, bot: Bot, clone, session):
    user_id = message.from_user.id
    try:
        await message.delete()  # the password must not stay in the chat
    except TelegramAPIError:
        pass
    try:
        doc, _ = await special_links.get_by_id(clone, session.data["lid"])
        if doc is None:
            await sess.end(bot, user_id)
            return await message.answer(tiny("this link is already deleted."))
        state, info = await linkgate.check(bot.id, user_id, doc, (message.text or "").strip())
        if state != "ok":
            return await message.answer(linkgate.answer_text(state, info))
        await special_links.delete(clone, doc["_id"])
    except PyMongoError:
        return await message.answer(tiny(DB_ERROR))
    await sess.end(bot, user_id)
    await message.answer(tiny("link deleted ✅"), reply_markup=kb([btn("close", "close")]))


async def on_callback(cb: CallbackQuery, bot: Bot, clone):
    if not clone.db.connected:
        return await cb.answer(tiny(NEED_DB), show_alert=True)
    parts = cb.data.split(":")
    action = parts[1]
    if action == "cancel":
        await sess.end(bot, cb.from_user.id)
        return await cb.answer(tiny("cancelled"))
    await sess.end(bot, cb.from_user.id)  # any other button closes an open password question
    try:
        if action == "page":
            await show_list(cb, clone, int(parts[2]))

        elif action == "del":  # delete one from the list, stay on the page
            doc, _ = await special_links.get_by_id(clone, parts[2])
            if doc is None:
                await cb.answer(tiny("this link is already deleted."), show_alert=True)
            elif special_links.is_protected(doc):  # needs the password first
                await ask_password(cb.message, bot, cb.from_user.id, doc, int(parts[3]))
                return await cb.answer()
            else:
                await special_links.delete(clone, doc["_id"])
                await cb.answer(tiny("deleted ✅"))
            await show_list(cb, clone, int(parts[3]))
            return

        elif action == "all":  # delete all: first confirmation
            total = await special_links.count_all(clone)
            kept = await special_links.count_protected(clone)
            lines = [
                f"⚠ <b>{tiny('delete all links?')}</b>",
                "",
                tiny(f"this removes {total - kept} links and cannot be undone."),
                tiny("anyone who opens them afterwards will see invalid link."),
            ]
            if kept:
                lines += ["", f"🔒 {tiny(f'{kept} password protected links stay safe. to delete one, send /del_link with that link and give its password.')}"]
            await edit(cb, "\n".join(lines), kb([btn("yes, delete all", "dl:allyes"), btn("no", "dl:page:0")]))

        elif action == "allyes":  # delete all: confirmed (protected links are kept)
            removed, kept = await special_links.delete_all_unprotected(clone)
            text = tiny(f"deleted {removed} links ✅")
            if kept:
                text += "\n" + f"🔒 {tiny(f'{kept} password protected links were kept.')}"
            await edit(cb, text, kb([btn("close", "close")]))

        elif action == "yes":  # /del_link <link>: confirmed
            doc, _ = await special_links.get_by_id(clone, parts[2])
            if doc is not None and special_links.is_protected(doc):  # protected after the question was asked
                return await ask_password(cb.message, bot, cb.from_user.id, doc)
            done = await special_links.delete(clone, parts[2]) if doc is not None else False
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
    router.message.register(on_password, has_session("dlpw"))
    router.callback_query.register(on_callback, F.data.startswith("dl:"))
    return router
