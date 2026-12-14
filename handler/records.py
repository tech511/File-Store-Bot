"""handler/records.py - /records: every user the MAIN bot knows (main bot owner only), 7 per page.

users        people who started the bot (database/user_info.py)
banned       banned people with the reason (database/ban_info.py)
clone users  people who created clones: id, name, username, all their bot usernames, how many, when

build_view() is also used by the "users" button of /panal.
"""
import html
import math

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message
from pymongo.errors import PyMongoError

from database import ban_info, bot_info, user_info
from service.mainaccess import MainOwnerOnly
from service.ui import btn, kb, quote, tiny

PER_PAGE = 7
LINE = "━━━━━━━━━━━━━━━━━━"
ICONS = {"running": "🟢", "paused": "⏸", "revoked": "⚠️", "suspended": "🚫"}
TITLES = {"u": "users", "b": "banned users", "c": "clone users"}
ICON_OF = {"u": "👥", "b": "🚫", "c": "🤖"}
DB_ERROR = "database error. please try again."


def _date(value, fmt="%Y-%m-%d %H:%M UTC") -> str:
    return value.strftime(fmt) if value else "-"


def identity_lines(number: int, doc: dict) -> list:
    username = f"@{doc['username']}" if doc.get("username") else tiny("no username")
    return [
        f"<b>{number}.</b> <b>{html.escape(doc.get('name') or '-')}</b>",
        f"🆔 {tiny('id')} : <code>{doc['_id']}</code>",
        f"🔗 {tiny('username')} : {username}",
    ]


def user_entry(number: int, doc: dict, banned: bool = False) -> str:
    lines = identity_lines(number, doc)
    lines.append(f"📅 {tiny('joined')} : <code>{_date(doc.get('joined'), '%Y-%m-%d')}</code>")
    if doc.get("last_seen"):
        lines.append(f"🕒 {tiny('last seen')} : <code>{_date(doc['last_seen'])}</code>")
    if doc.get("bio"):
        lines.append(f"💬 {tiny('bio')} : {html.escape(doc['bio'][:60])}")
    if banned:
        lines.append(f"🚫 {tiny('reason')} : {html.escape(doc.get('reason', ''))}")
        lines.append(f"⛔ {tiny('banned')} : <code>{_date(doc.get('banned_at'), '%Y-%m-%d')}</code>")
    return quote("\n".join(lines))


def clone_entry(number: int, doc: dict, bots: list) -> str:
    lines = identity_lines(number, doc)
    lines.append(f"🤖 {tiny('bots created')} : <code>{len(bots)}</code>")
    for info in bots:
        lines.append(f"   {ICONS.get(info['state'], '•')} @{info['username']} · <code>{_date(info['created_at'])}</code>")
    return quote("\n".join(lines))


def group_owners(clones: list) -> list:
    """[(user id, [clone, ...])], the person who created a clone most recently first."""
    groups: dict = {}
    for info in clones:
        groups.setdefault(info["user_id"], []).append(info)

    def newest(item):
        dates = [c["created_at"] for c in item[1] if c["created_at"]]
        return max(dates).timestamp() if dates else 0

    return sorted(groups.items(), key=newest, reverse=True)


async def identify(bot: Bot, user_id: int) -> dict:
    """The saved info of a person (normal or banned). Someone who never started the bot is asked from Telegram."""
    doc = await user_info.get(user_id) or await ban_info.get(user_id)
    if doc is not None:
        return doc
    try:
        chat = await bot.get_chat(user_id)
        return {"_id": user_id, "name": chat.full_name or "unknown", "username": chat.username}
    except TelegramAPIError:
        return {"_id": user_id, "name": "unknown", "username": None}


async def build_view(bot: Bot, kind: str, page: int, src: str = ""):
    """kind: "u" users, "b" banned, "c" clone users. src "p" = opened from /panal (adds a back button)."""
    users_total = await user_info.count()
    banned_total = await ban_info.count()
    owners = group_owners(await bot_info.all_docs())
    totals = {"u": users_total, "b": banned_total, "c": len(owners)}
    total = totals[kind]
    suffix = f":{src}" if src else ""

    def switch_rows():
        buttons = [btn(f"{TITLES[k]} ({totals[k]})", f"rc:{k}:0{suffix}") for k in ("u", "b", "c") if k != kind]
        return [buttons[:2], buttons[2:]] if len(buttons) > 2 else [buttons]

    def bottom():
        return [btn("back", "pn:users"), btn("close", "close")] if src == "p" else [btn("close", "close")]

    if total == 0:
        return tiny(f"no {TITLES[kind]} yet."), kb(*switch_rows(), bottom())

    pages = max(1, math.ceil(total / PER_PAGE))
    page = min(max(page, 0), pages - 1)
    lines = [f"{ICON_OF[kind]} <b>{tiny(TITLES[kind])}</b> - {tiny(f'{total} total')}", LINE, ""]
    start = page * PER_PAGE
    if kind == "u":
        for i, doc in enumerate(await user_info.list_page(page, PER_PAGE)):
            lines += [user_entry(start + i + 1, doc), ""]
    elif kind == "b":
        for i, doc in enumerate(await ban_info.list_page(page, PER_PAGE)):
            lines += [user_entry(start + i + 1, doc, banned=True), ""]
    else:
        for i, (user_id, bots) in enumerate(owners[start:start + PER_PAGE]):
            lines += [clone_entry(start + i + 1, await identify(bot, user_id), bots), ""]
    lines.append(tiny(f"page {page + 1}/{pages}"))

    rows = []
    if pages > 1:
        nav = []
        if page > 0:
            nav.append(btn("previous", f"rc:{kind}:{page - 1}{suffix}"))
        nav.append(btn(f"{page + 1}/{pages}", f"rc:{kind}:{page}{suffix}"))
        if page < pages - 1:
            nav.append(btn("next", f"rc:{kind}:{page + 1}{suffix}"))
        rows.append(nav)
    return "\n".join(lines), kb(*rows, *switch_rows(), bottom())


async def cmd_records(message: Message, bot: Bot):
    try:
        text, markup = await build_view(bot, "u", 0)
    except PyMongoError:
        return await message.answer(tiny(DB_ERROR))
    await message.answer(text, reply_markup=markup)


async def on_page(cb: CallbackQuery, bot: Bot):
    parts = cb.data.split(":")
    kind, page, src = parts[1], int(parts[2]), parts[3] if len(parts) > 3 else ""
    try:
        text, markup = await build_view(bot, kind, page, src)
    except PyMongoError:
        return await cb.answer(tiny(DB_ERROR), show_alert=True)
    try:
        await cb.message.edit_text(text, reply_markup=markup)
    except TelegramBadRequest:
        pass  # nothing changed
    await cb.answer()


def build_router() -> Router:
    router = Router()
    router.message.filter(F.chat.type == "private")
    owner = MainOwnerOnly()
    router.message.middleware(owner)
    router.callback_query.middleware(owner)
    router.message.register(cmd_records, Command("records"))
    router.callback_query.register(on_page, F.data.regexp(r"^rc:[ubc]:\d+(:p)?$"))
    return router
