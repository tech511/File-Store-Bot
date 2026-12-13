"""plugin/show_links.py - /show_links: genlink / batch / time / shortener links (owner + admins).

Default tab = links made by /genlink. The button of the tab you are on is
hidden; the other tabs are one tap away. The shortener tab lists only the
links made by /shortener (page monetize_links).
"""
import html
import math
from datetime import datetime, timezone

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.types import CallbackQuery, LinkPreviewOptions, Message
from pymongo.errors import PyMongoError

from database import link_info, monetize_links, special_links
from plugin.genlink import link_url
from plugin.setting import DB_ERROR, LINE, NEED_DB
from service import session as sess
from service.access import StaffOnly
from service.ui import btn, format_duration, kb, quote, tiny

PER_PAGE = 7
NO_PREVIEW = LinkPreviewOptions(is_disabled=True)
SEP = "┈┈┈┈┈┈┈┈┈┈┈┈┈┈"

# tab key -> (link type in the database, button label, command that creates them)
TABS = {
    "g": ("single", "genlink", "/genlink"),
    "b": ("batch", "batch links", "/batch"),
    "t": ("tlink", "time links", "/tlink"),
    "s": ("shortener", "shortener", "/shortener"),  # not a link_info type: lives in monetize_links
    "x": ("special", "special links", "/link"),     # customized links: live in special_link
}


def _utc(value):
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def describe(doc: dict) -> str:
    """One short line (used by /del_link confirmation)."""
    date = doc["created_at"].strftime("%Y-%m-%d")
    total = doc["last_id"] - doc["first_id"] + 1
    if doc.get("pw_hash"):
        return f"password protected · {date}"
    if doc["type"] == "batch":
        return f"batch · up to {total} messages · {date}"
    if doc["type"] == "tlink":
        kind = "single file" if doc.get("mode") == "single" else f"multiple files ({total} messages)"
        return f"time link · {kind} · {format_duration(doc['duration'])} · {date}"
    return f"file · {date}"


def format_entry(clone, doc: dict, number: int) -> str:
    """One link as a quote block: link (tap to copy), date, extra info, then a separator."""
    total = doc["last_id"] - doc["first_id"] + 1
    code = special_links.public_code(doc)  # a customized link shows its custom name
    lines = [
        f"<b>{number}.</b> <code>{html.escape(link_url(clone, code))}</code>",
        f"📅 {tiny('created')} : <code>{doc['created_at']:%Y-%m-%d %H:%M} UTC</code>",
    ]
    if doc["type"] == "batch":
        lines.append(f"📦 {tiny('includes')} : <code>{total}</code> {tiny('messages')}")
    elif doc["type"] == "tlink":
        kind = "single file" if doc.get("mode") == "single" else f"multiple files - {total} messages"
        left = int((_utc(doc["expires_at"]) - datetime.now(timezone.utc)).total_seconds())
        lines += [
            f"🧩 {tiny('type')} : {tiny(kind)}",
            f"⏱ {tiny('duration')} : <code>{format_duration(doc['duration'])}</code>",
            f"⏳ {tiny('expires in')} : <code>{format_duration(max(0, left))}</code>",
        ]
    if doc.get("pw_hash"):
        lines.append(f"🔒 {tiny('password')} : {tiny('on')}")
    if doc.get("limit"):
        lines.append(f"👥 {tiny('user limit')} : <code>{doc['limit']}</code>")
    if doc.get("extra"):
        lines.append(f"➕ {tiny('extra files')} : <code>{len(doc['extra'])}</code>")
    return quote("\n".join(lines)) + "\n" + SEP


def format_short_entry(clone, doc: dict, number: int) -> str:
    """One shortener link: the link to share, the ads link and the real link it unlocks."""
    share = f"https://t.me/{clone.username}?start=mon_{doc['_id']}"
    lines = [
        f"<b>{number}.</b> <code>{html.escape(share)}</code>",
        f"📅 {tiny('created')} : <code>{doc['created_at']:%Y-%m-%d %H:%M} UTC</code>",
        f"🌐 {tiny('ads link')} : <code>{html.escape(doc['short_url'])}</code>",
        f"🔓 {tiny('real link')} : <code>{html.escape(doc['real_url'])}</code>",
    ]
    return quote("\n".join(lines)) + "\n" + SEP


# ───────────────────────── tab view (/show_links) ─────────────────────────
async def build_tab_view(clone, tab: str, page: int):
    kind, label, command = TABS[tab]
    short, special = tab == "s", tab == "x"
    if short:
        total = await monetize_links.count(clone)
    elif special:
        total = await special_links.count_special(clone)
    else:
        total = await link_info.count(clone, kind)
    pages = max(1, math.ceil(total / PER_PAGE))
    page = min(max(page, 0), pages - 1)
    if not total:
        docs = []
    elif short:
        docs = await monetize_links.list_page(clone, page, PER_PAGE)
    elif special:
        docs = await special_links.list_special(clone, page, PER_PAGE)
    else:
        docs = await link_info.list_page(clone, page, PER_PAGE, kind)

    lines = [f"🔗 <b>{tiny(label)}</b> - {tiny(f'{total} total')}", LINE, ""]
    if docs:
        make = format_short_entry if short else format_entry
        lines += [make(clone, d, page * PER_PAGE + i + 1) for i, d in enumerate(docs)]
    else:
        lines.append(tiny(f"no {label} yet. create one with") + f" <code>{command}</code>")
    stamp = datetime.now(timezone.utc)
    lines += ["", f"{tiny(f'page {page + 1}/{pages}')} · {tiny('updated')} <code>{stamp:%H:%M:%S}</code>"]

    others = [btn(lbl, f"sl:{key}:0") for key, (_, lbl, _) in TABS.items() if key != tab]
    rows = [others[i:i + 2] for i in range(0, len(others), 2)]  # 2 tab buttons per row
    nav = []
    if page > 0:
        nav.append(btn("previous", f"sl:{tab}:{page - 1}"))
    if page < pages - 1:
        nav.append(btn("next", f"sl:{tab}:{page + 1}"))
    if nav:
        rows.append(nav)
    rows.append([btn("refresh", f"sl:{tab}:{page}"), btn("close", "close")])
    return "\n".join(lines), kb(*rows)


async def cmd_show_links(message: Message, bot: Bot, clone):
    await sess.end(bot, message.from_user.id)
    if not clone.db.connected:
        return await message.answer(tiny(NEED_DB))
    try:
        text, markup = await build_tab_view(clone, "g", 0)
    except PyMongoError:
        return await message.answer(tiny(DB_ERROR))
    await message.answer(text, reply_markup=markup, link_preview_options=NO_PREVIEW)


async def on_tab(cb: CallbackQuery, bot: Bot, clone):
    if not clone.db.connected:
        return await cb.answer(tiny(NEED_DB), show_alert=True)
    _, tab, page = cb.data.split(":")
    try:
        text, markup = await build_tab_view(clone, tab, int(page))
    except PyMongoError:
        return await cb.answer(tiny(DB_ERROR), show_alert=True)
    try:
        await cb.message.edit_text(text, reply_markup=markup, link_preview_options=NO_PREVIEW)
    except TelegramBadRequest:
        pass
    await cb.answer()


# ───────────────────────── all-links view (used by /del_link) ─────────────────────────
async def build_view(clone, page: int, prefix: str = "sl", deletable: bool = False):
    """Every link type together. Returns (text, markup)."""
    total = await special_links.count_all(clone)  # normal + special links
    if total == 0:
        text = (
            tiny("you have no links yet. create one with")
            + " <code>/genlink</code> <code>/batch</code> "
            + tiny("or")
            + " <code>/tlink</code>"
        )
        return text, kb([btn("close", "close")])

    pages = max(1, math.ceil(total / PER_PAGE))
    page = min(max(page, 0), pages - 1)
    docs = await special_links.list_all(clone, page, PER_PAGE)

    lines = [f"🔗 <b>{tiny('your links')}</b> - {tiny(f'{total} total')}", LINE, ""]
    lines += [format_entry(clone, d, page * PER_PAGE + i + 1) for i, d in enumerate(docs)]
    if deletable:
        lines += ["", tiny("tap a number to delete that link. 🔒 links ask for their password.")]

    rows = []
    if deletable:
        numbers = [
            btn(("🔒 " if d.get("pw_hash") else "🗑 ") + str(page * PER_PAGE + i + 1), f"dl:del:{d['_id']}:{page}")
            for i, d in enumerate(docs)
        ]
        rows += [r for r in (numbers[:4], numbers[4:]) if r]
    if pages > 1:
        nav = []
        if page > 0:
            nav.append(btn("previous", f"{prefix}:page:{page - 1}"))
        nav.append(btn(f"{page + 1}/{pages}", f"{prefix}:page:{page}"))
        if page < pages - 1:
            nav.append(btn("next", f"{prefix}:page:{page + 1}"))
        rows.append(nav)
    if deletable:
        rows.append([btn("delete all", "dl:all")])
    rows.append([btn("close", "close")])
    return "\n".join(lines), kb(*rows)


def build_router() -> Router:
    router = Router()
    router.message.filter(F.chat.type == "private")
    staff = StaffOnly()  # owner + admins
    router.message.middleware(staff)
    router.callback_query.middleware(staff)
    router.message.register(cmd_show_links, Command("show_links"))
    router.callback_query.register(on_tab, F.data.regexp(r"^sl:[gbtsx]:\d+$"))
    return router
