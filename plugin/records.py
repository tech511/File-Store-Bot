"""plugin/records.py - /records: browse users (and banned users), 7 per page (owner + admins)."""
import html
import math

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message
from pymongo.errors import PyMongoError

from database import clone_ban_user
from plugin.setting import DB_ERROR, LINE, NEED_DB
from service import session as sess
from service.access import StaffOnly
from service.ui import btn, kb, quote, tiny

PER_PAGE = 7


def entry(number: int, doc: dict, banned: bool) -> str:
    username = f"@{doc['username']}" if doc.get("username") else tiny("no username")
    lines = [
        f"<b>{number}.</b> <b>{html.escape(doc.get('name') or '-')}</b>",
        f"🆔 {tiny('id')} : <code>{doc['_id']}</code>",
        f"🔗 {tiny('username')} : {username}",
        f"📅 {tiny('joined')} : <code>{doc['joined']:%Y-%m-%d}</code>",
    ]
    if doc.get("last_seen"):
        lines.append(f"🕒 {tiny('last seen')} : <code>{doc['last_seen']:%Y-%m-%d %H:%M}</code>")
    if doc.get("bio"):
        lines.append(f"💬 {tiny('bio')} : {html.escape(doc['bio'][:60])}")
    if banned:
        lines.append(f"🚫 {tiny('reason')} : {html.escape(doc.get('reason', ''))}")
        lines.append(f"⛔ {tiny('banned')} : <code>{doc['banned_at']:%Y-%m-%d}</code>")
    return quote("\n".join(lines))


async def build_view(clone, kind: str, page: int):
    """kind "u" = normal users, "b" = banned users. Returns (text, markup)."""
    banned_total = await clone_ban_user.count(clone.db)
    if kind == "b" and banned_total == 0:
        kind = "u"  # nobody is banned anymore
    banned = kind == "b"
    total = banned_total if banned else await clone.db.count_users()
    if total == 0:
        rows = [[btn(f"banned ({banned_total})", "rc:b:0")]] if banned_total else []
        return tiny("no users yet."), kb(*rows, [btn("close", "close")])

    pages = max(1, math.ceil(total / PER_PAGE))
    page = min(max(page, 0), pages - 1)
    docs = await (clone_ban_user.list_page(clone.db, page, PER_PAGE) if banned else clone.db.list_users(page, PER_PAGE))

    title = "banned users" if banned else "users"
    lines = [f"👥 <b>{tiny(title)}</b> - {tiny(f'{total} total')}", LINE, ""]
    for i, doc in enumerate(docs):
        lines += [entry(page * PER_PAGE + i + 1, doc, banned), ""]
    lines.append(tiny(f"page {page + 1}/{pages}"))

    rows = []
    if pages > 1:
        nav = []
        if page > 0:
            nav.append(btn("previous", f"rc:{kind}:{page - 1}"))
        nav.append(btn(f"{page + 1}/{pages}", f"rc:{kind}:{page}"))
        if page < pages - 1:
            nav.append(btn("next", f"rc:{kind}:{page + 1}"))
        rows.append(nav)
    if banned:
        rows.append([btn("users", "rc:u:0")])
    elif banned_total:  # the banned button only exists when someone is banned
        rows.append([btn(f"banned ({banned_total})", "rc:b:0")])
    rows.append([btn("close", "close")])
    return "\n".join(lines), kb(*rows)


async def cmd_records(message: Message, bot: Bot, clone):
    await sess.end(bot, message.from_user.id)
    if not clone.db.connected:
        return await message.answer(tiny(NEED_DB))
    try:
        text, markup = await build_view(clone, "u", 0)
    except PyMongoError:
        return await message.answer(tiny(DB_ERROR))
    await message.answer(text, reply_markup=markup)


async def on_page(cb: CallbackQuery, bot: Bot, clone):
    if not clone.db.connected:
        return await cb.answer(tiny(NEED_DB), show_alert=True)
    _, kind, page = cb.data.split(":")
    try:
        text, markup = await build_view(clone, kind, int(page))
    except PyMongoError:
        return await cb.answer(tiny(DB_ERROR), show_alert=True)
    try:
        await cb.message.edit_text(text, reply_markup=markup)
    except TelegramBadRequest:
        pass  # same page tapped again
    await cb.answer()


def build_router() -> Router:
    router = Router()
    router.message.filter(F.chat.type == "private")
    staff = StaffOnly()  # owner + admins
    router.message.middleware(staff)
    router.callback_query.middleware(staff)
    router.message.register(cmd_records, Command("records"))
    router.callback_query.register(on_page, F.data.startswith("rc:"))
    return router
