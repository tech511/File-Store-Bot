"""plugin/records.py - /records: browse users, premium users and banned users, 7 per page (owner + admins)."""
import html
import math

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message
from pymongo.errors import PyMongoError

from database import clone_ban_user, premium_user
from plugin.setting import DB_ERROR, LINE, NEED_DB
from service import session as sess
from service.access import StaffOnly
from service.ui import btn, kb, quote, tiny

PER_PAGE = 7


def entry(number: int, doc: dict, kind: str) -> str:
    """One user as a quote block. kind: "u" normal, "p" premium, "b" banned."""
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
    if kind == "p":
        left = premium_user.days_left(doc)
        if left is None:
            lines.append(f"⭐ {tiny('premium')} : {tiny('lifetime')}")
        else:
            lines.append(f"⭐ {tiny('premium')} : <code>{left}</code> {tiny('days left' if left != 1 else 'day left')}")
            lines.append(f"⏳ {tiny('ends')} : <code>{doc['expires_at']:%Y-%m-%d %H:%M} UTC</code>")
        if doc.get("premium_since"):
            lines.append(f"🗓 {tiny('premium since')} : <code>{doc['premium_since']:%Y-%m-%d}</code>")
    if kind == "b":
        lines.append(f"🚫 {tiny('reason')} : {html.escape(doc.get('reason', ''))}")
        lines.append(f"⛔ {tiny('banned')} : <code>{doc['banned_at']:%Y-%m-%d}</code>")
    return quote("\n".join(lines))


TITLES = {"u": "users", "p": "premium users", "b": "banned users"}


async def build_view(clone, kind: str, page: int):
    """kind "u" = normal users, "p" = premium users, "b" = banned users. Returns (text, markup)."""
    await premium_user.purge_expired(clone.db)  # users whose premium ended go back to the normal list
    banned_total = await clone_ban_user.count(clone.db)
    premium_total = await premium_user.count(clone.db)
    if (kind == "b" and banned_total == 0) or (kind == "p" and premium_total == 0):
        kind = "u"  # nobody left in that list
    totals = {"b": banned_total, "p": premium_total}
    total = totals[kind] if kind in totals else await clone.db.count_users()

    def switch_rows():
        """Buttons to the other lists. A list that is empty has no button."""
        buttons = []
        if kind != "u":
            buttons.append(btn("users", "rc:u:0"))
        if premium_total and kind != "p":
            buttons.append(btn(f"premium ({premium_total})", "rc:p:0"))
        if banned_total and kind != "b":
            buttons.append(btn(f"banned ({banned_total})", "rc:b:0"))
        return [buttons[i:i + 2] for i in range(0, len(buttons), 2)]

    if total == 0:
        return tiny("no users yet."), kb(*switch_rows(), [btn("close", "close")])

    pages = max(1, math.ceil(total / PER_PAGE))
    page = min(max(page, 0), pages - 1)
    if kind == "b":
        docs = await clone_ban_user.list_page(clone.db, page, PER_PAGE)
    elif kind == "p":
        docs = await premium_user.list_page(clone.db, page, PER_PAGE)
    else:
        docs = await clone.db.list_users(page, PER_PAGE)

    lines = [f"{'⭐' if kind == 'p' else '👥'} <b>{tiny(TITLES[kind])}</b> - {tiny(f'{total} total')}", LINE, ""]
    for i, doc in enumerate(docs):
        lines += [entry(page * PER_PAGE + i + 1, doc, kind), ""]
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
    rows += switch_rows()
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
