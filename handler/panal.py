"""handler/panal.py - /panal: the owner's control panel of the main bot (main bot owner only).

      [state]   [users]
      [bot status]
      [close]

state       clones created / running / paused / need a fix / banned, and which bot was created when
users       normal users, banned users, clone users (the lists live in handler/records.py)
bot status  uptime, ping, memory, counts - with an image and a refresh button
"""
import math
import platform
import time

import aiogram
from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message
from pymongo.errors import PyMongoError

import config
from database import ban_info, bot_info, main_db, user_info
from service import runtime
from service.mainaccess import MainOwnerOnly
from service.ui import bar, btn, edit_panel, kb, quote, send_panel, swap, tiny

STARTED_AT = time.time()
AIOGRAM = getattr(aiogram, "__version__", "?")
PER_PAGE = 5
LINE = "━━━━━━━━━━━━━━━━━━"
ICONS = {"running": "🟢", "paused": "⏸", "revoked": "⚠️", "suspended": "🚫"}
DB_ERROR = "database error. please try again."


def fmt_time(value) -> str:
    return value.strftime("%Y-%m-%d %H:%M UTC") if value else "-"


def uptime_text(seconds: float) -> str:
    d, rest = divmod(int(seconds), 86400)
    h, rest = divmod(rest, 3600)
    m, s = divmod(rest, 60)
    return " ".join(p for p in (f"{d}d" if d else "", f"{h}h" if h or d else "", f"{m}m", f"{s}s" if not d else "") if p)


def memory_mb():
    """Resident memory of this process (Linux). None where it cannot be read."""
    try:
        with open("/proc/self/status") as handle:
            for line in handle:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) / 1024
    except (OSError, ValueError):
        pass
    return None


# ───────────────────────── views ─────────────────────────
async def home_view():
    users, banned, clones = await user_info.count(), await ban_info.count(), await bot_info.count()
    running = len(runtime.RUNNING)
    text = "\n".join([
        f"🛠 <b>{tiny('control panel')}</b>",
        LINE,
        "",
        quote("\n".join([
            f"👥 {tiny('users')} : <code>{users}</code>",
            f"🚫 {tiny('banned')} : <code>{banned}</code>",
            f"🤖 {tiny('clones')} : <code>{clones}</code>",
            f"🟢 {tiny('running now')} : <code>{running}</code>",
        ])),
        "",
        tiny("choose what you want to see."),
    ])
    markup = kb([btn("state", "pn:state:0"), btn("users", "pn:users")], [btn("bot status", "pn:status")], [btn("close", "close")])
    return text, markup


async def state_view(page: int):
    clones = await bot_info.all_docs()
    counts = {s: 0 for s in ICONS}
    for info in clones:
        counts[info["state"]] = counts.get(info["state"], 0) + 1
    live = sum(1 for info in clones if info["state"] == "running" and info["bot_id"] in runtime.RUNNING)
    summary = quote("\n".join([
        f"🤖 {tiny('clones created')} : <code>{len(clones)}</code>",
        f"🟢 {tiny('running')} : <code>{live}</code>",
        f"⏸ {tiny('paused')} : <code>{counts['paused']}</code>",
        f"⚠️ {tiny('need a fix')} : <code>{counts['revoked']}</code>",
        f"🚫 {tiny('banned (suspended)')} : <code>{counts['suspended']}</code>",
    ]))
    pages = max(1, math.ceil(len(clones) / PER_PAGE))
    page = min(max(page, 0), pages - 1)
    lines = [f"📊 <b>{tiny('clone state')}</b>", LINE, "", summary, ""]
    newest = list(reversed(clones))  # newest first
    if not clones:
        lines.append(tiny("no clones yet."))
    for i, info in enumerate(newest[page * PER_PAGE:(page + 1) * PER_PAGE], page * PER_PAGE + 1):
        lines.append(quote("\n".join([
            f"<b>{i}.</b> {ICONS.get(info['state'], '•')} @{info['username']}",
            f"🕒 {tiny('created')} : <code>{fmt_time(info['created_at'])}</code>",
            f"👤 {tiny('owner')} : <code>{info['user_id']}</code>",
        ])))
    lines += ["", tiny(f"page {page + 1}/{pages}")]
    nav = []
    if page > 0:
        nav.append(btn("previous", f"pn:state:{page - 1}"))
    nav.append(btn("refresh", f"pn:state:{page}"))
    if page < pages - 1:
        nav.append(btn("next", f"pn:state:{page + 1}"))
    return "\n".join(lines), kb(nav, [btn("back", "pn:home"), btn("close", "close")])


async def users_menu():
    users, banned, owners = await user_info.count(), await ban_info.count(), len({c["user_id"] for c in await bot_info.all_docs()})
    text = "\n".join([
        f"👥 <b>{tiny('users')}</b>",
        LINE,
        "",
        quote("\n".join([
            f"👥 {tiny('normal users')} : <code>{users}</code>",
            f"🚫 {tiny('banned users')} : <code>{banned}</code>",
            f"🤖 {tiny('clone users')} : <code>{owners}</code>",
        ])),
        "",
        tiny("choose a list."),
    ])
    markup = kb(
        [btn("normal users", "rc:u:0:p"), btn("banned users", "rc:b:0:p")],
        [btn("clone users", "rc:c:0:p")],
        [btn("back", "pn:home"), btn("close", "close")],
    )
    return text, markup


async def status_view(bot: Bot):
    started = time.perf_counter()
    try:
        await bot.get_me()
        telegram_ms = f"{(time.perf_counter() - started) * 1000:.0f} ms"
    except Exception:
        telegram_ms = tiny("no answer")
    started = time.perf_counter()
    try:
        await main_db().command("ping")
        db_ms = f"{(time.perf_counter() - started) * 1000:.0f} ms"
    except Exception:
        db_ms = tiny("no answer")
    try:
        users, clones = await user_info.count(), await bot_info.count()
    except PyMongoError:
        users = clones = "?"
    ram = memory_mb()
    lines = [
        f"🟢 {tiny('status')} : {tiny('online')}",
        f"⏱ {tiny('uptime')} : <code>{uptime_text(time.time() - STARTED_AT)}</code>",
        f"📡 {tiny('telegram ping')} : <code>{telegram_ms}</code>",
        f"🗄 {tiny('database ping')} : <code>{db_ms}</code>",
        f"🧠 {tiny('memory')} : <code>{f'{ram:.0f} MB' if ram else '-'}</code>" + (f" {bar(min(100, ram / 512 * 100))}" if ram else ""),
        f"🤖 {tiny('clones running')} : <code>{len(runtime.RUNNING)}/{clones}</code>",
        f"👥 {tiny('users')} : <code>{users}</code>",
        f"🐍 {tiny('python')} : <code>{platform.python_version()}</code> · aiogram <code>{AIOGRAM}</code>",
    ]
    text = "\n".join([f"📈 <b>{tiny('bot status')}</b>", LINE, "", quote("\n".join(lines)), "", tiny(time.strftime("updated %H:%M:%S UTC", time.gmtime()))])
    return text, kb([btn("refresh", "pn:status:r")], [btn("back", "pn:home"), btn("close", "close")])


# ───────────────────────── handlers ─────────────────────────
async def show(cb: CallbackQuery, text: str, markup, image: str = ""):
    """Edit in place; swap (delete + send) when a photo is involved."""
    if cb.message.photo or image:
        await swap(cb, image, text, markup)
    else:
        await edit_panel(cb, text, markup)


async def cmd_panal(message: Message, bot: Bot):
    try:
        text, markup = await home_view()
    except PyMongoError:
        return await message.answer(tiny(DB_ERROR))
    await send_panel(bot, message.chat.id, config.PANEL_IMAGE, text, markup)


async def on_panel(cb: CallbackQuery, bot: Bot):
    parts = cb.data.split(":")
    action = parts[1]
    try:
        if action == "home":
            text, markup = await home_view()
            return await show(cb, text, markup, config.PANEL_IMAGE)
        if action == "state":
            text, markup = await state_view(int(parts[2]))
            return await show(cb, text, markup)
        if action == "users":
            text, markup = await users_menu()
            return await show(cb, text, markup)
        if action == "status":
            text, markup = await status_view(bot)
            if len(parts) > 2:  # refresh: same message, new numbers
                return await edit_panel(cb, text, markup, toast="refreshed")
            return await show(cb, text, markup, config.STATUS_IMAGE)
    except PyMongoError:
        return await cb.answer(tiny(DB_ERROR), show_alert=True)
    await cb.answer()


def build_router() -> Router:
    router = Router()
    router.message.filter(F.chat.type == "private")
    owner = MainOwnerOnly()
    router.message.middleware(owner)
    router.callback_query.middleware(owner)
    router.message.register(cmd_panal, Command("panal", "panel"))
    router.callback_query.register(on_panel, F.data.regexp(r"^pn:(home|state|users|status)(:\d+|:r)?$"))
    return router
