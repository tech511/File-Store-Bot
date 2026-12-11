"""plugin/setting.py - /setting for clone bots (2 pages).

page 1 : db state, configure db, set text, set image, add fsub, db channel
page 2 : auto del, log channel, add button, add admin, bot status

owner : every button
admin : set text, set image, db state, bot status (nothing else)
other : rejected

Flow: /setting -> panel -> button (callback "st:<action>:<args>") -> on_callback
-> ACTIONS[action]. Buttons that need a typed answer open a secure session
(service/session.py); the answer arrives in on_session_message.
"""
import asyncio
import html
import re
import time
from datetime import datetime, timezone

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message
from pymongo.errors import PyMongoError

import config
from database import bot_info, clone_ban_user, link_info, setting_info
from service import runtime
from service import session as sess
from service.access import OwnerOnly, StaffOnly, is_owner  # noqa: F401  (OwnerOnly is re-exported for other plugins)
from service.session import has_session
from service.ui import (
    back_close,
    bar,
    btn,
    edit_panel,
    format_duration,
    human_size,
    kb,
    link_btn,
    mono,
    parse_duration,
    quote,
    send_panel,
    swap,
    tiny,
)

# dashboard image: SETTING_IMAGE_URL from config.py (falls back to CLONE_SETTING_IMAGE)
IMG = getattr(config, "SETTING_IMAGE_URL", "") or config.CLONE_SETTING_IMAGE
LINE = "▬" * 16
ARROW = "&gt;&gt;"  # ">>" written for Telegram HTML (used instead of emoji)
MAX_BUTTONS = setting_info.MAX_BUTTONS
NEED_DB = "setup your own database first"
DB_ERROR = "database error - check your database and try again"
OWNER_ONLY = "only the bot owner can use this"
URI_RE = re.compile(r"mongodb(\+srv)?://\S+")
URL_RE = re.compile(r"(https?://[^\s/.]+\.\S+|tg://\S+)", re.I)

TEXT_KEYS = [("start", "start text"), ("help", "help text"), ("about", "about text"),
             ("fsub", "fsub text"), ("autodel", "auto del text")]
IMAGE_KEYS = [("start", "start image"), ("help", "help image"), ("about", "about image"),
              ("fsub", "fsub image"), ("autodel", "auto del image")]
BUTTON_KEYS = [("post", "post button"), ("autodel", "auto del message button")]
CHANNEL_KINDS = {"log": ("log_channel", "log channel")}  # single channels
POST_KINDS = {"db", "log"}  # channels where the bot must be able to post

OPEN_WITHOUT_DB = {"home", "p2", "dbstate", "cfgdb", "setdb", "status"}  # owner, no database needed
NEEDS_SAVED_LINK = {"showdb", "deldb"}
ADMIN_ACTIONS = {"home", "dbstate", "status", "text", "image", "reset"}  # what admins may press
ADMIN_SESSIONS = ("text:", "image:")


# ───────────────────────── small helpers ─────────────────────────
def dot(ok: bool) -> str:
    """Status mark without emoji."""
    return "●" if ok else "○"


def boxes(count: int, limit: int) -> str:
    """Counter bar:  ■■□□□ 2/5"""
    count = max(0, min(count, limit))
    return f"{'■' * count}{'□' * (limit - count)} {count}/{limit}"


def section(text: str) -> str:
    """Small title inside a quote box:  >> TEXT"""
    return f"{ARROW} <b>{tiny(text)}</b>"


def head(text: str) -> str:
    """Panel title:  >> TITLE  + a line."""
    return f"{ARROW} <b>{tiny(text)}</b>\n{LINE}"


def good(text: str) -> str:
    """Success message:  >> text"""
    return f"{ARROW} {tiny(text)}"


def header(emoji: str, title: str) -> str:
    """Kept for the other plugins (tlink, profile, broadcast) that import it."""
    return f"{emoji} <b>{tiny(title)}</b>\n{LINE}"


def row(label: str, value: str) -> str:
    return f"{tiny(label)} : {value}"


def channel_name(ch) -> str:
    return html.escape(ch["title"]) if ch else tiny("not set")


async def channel_ok(bot: Bot, ch) -> bool:
    try:
        member = await bot.get_chat_member(ch["id"], bot.id)
    except TelegramAPIError:
        return False
    return member.status in ("administrator", "creator")


async def channel_state(bot: Bot, ch) -> str:
    if not ch:
        return tiny("not set")
    return f"{dot(await channel_ok(bot, ch))} {html.escape(ch['title'])}"


async def save_cb(cb: CallbackQuery, clone, path: str, value) -> bool:
    if await setting_info.save(clone, path, value):
        return True
    await cb.answer(tiny(DB_ERROR), show_alert=True)
    return False


async def save_msg(message: Message, clone, path: str, value) -> bool:
    if await setting_info.save(clone, path, value):
        return True
    await message.answer(tiny(DB_ERROR))
    return False


async def ask(cb: CallbackQuery, bot: Bot, kind: str, caption: str, markup):
    """Replace the clicked panel with a question and wait for the answer."""
    session = sess.start(bot.id, cb.from_user.id, kind)
    msg = await swap(cb, None, caption, markup)
    sess.set_prompt(session, msg)


async def next_step(message: Message, bot: Bot, session, kind: str, caption: str, markup, **data):
    """Move a running session to its next question."""
    session.kind = kind
    session.data.update(data)
    session.expires = time.time() + config.SESSION_TTL
    try:
        await bot.delete_message(*session.prompt)
    except TelegramAPIError:
        pass
    sess.set_prompt(session, await message.answer(caption, reply_markup=markup))


def pick_markup(prefix: str, keys, clone):
    """Text/image menu - a ✓ marks every section the owner already customized."""
    done = clone.settings.get("texts" if prefix == "text" else "images", {})
    buttons = [btn(("✓ " if key in done else "") + label, f"st:{prefix}:{key}") for key, label in keys]
    grid = [buttons[i:i + 2] for i in range(0, len(buttons), 2)]
    grid.append([btn("back", "st:home"), btn("close", "close")])
    return kb(*grid)


# ───────────────────────── main panel (2 pages) ─────────────────────────
def main_markup(owner: bool, page: int = 1):
    if not owner:  # admins see a smaller panel
        return kb(
            [btn("db state", "st:dbstate"), btn("bot status", "st:status")],
            [btn("set text", "st:text"), btn("set image", "st:image")],
            [btn("close", "close")],
        )
    if page == 1:
        return kb(
            [btn("db state", "st:dbstate"), btn("configure db", "st:cfgdb")],
            [btn("set text", "st:text"), btn("set image", "st:image")],
            [btn("add fsub", "st:fsub"), btn("db channel", "st:dbch")],
            [btn("close", "close"), btn("next >>", "st:p2")],
        )
    return kb(
        [btn("auto del", "st:autodel"), btn("log channel", "st:logch")],
        [btn("add button", "st:btn"), btn("add admin", "st:admin")],
        [btn("bot status", "st:status")],
        [btn("<< previous", "st:home"), btn("close", "close")],
    )


def main_caption(clone, owner: bool = True, page: int = 1) -> str:
    s = clone.settings
    connected = clone.db.connected
    db_text = f"{dot(connected)} " + tiny("connected" if connected else "not connected")
    texts = boxes(len(s.get("texts", {})), len(TEXT_KEYS))
    images = boxes(len(s.get("images", {})), len(IMAGE_KEYS))

    if not owner:  # admin dashboard
        title = f"{ARROW} <b>{tiny('settings - admin')}</b>"
        box = quote("\n".join([
            section("access"),
            row("role", tiny("admin")),
            row("database", db_text),
            "",
            section("customized"),
            row("texts", texts),
            row("images", images),
        ]))
        hint = f"{ARROW} {tiny('you can edit texts and images and view db state and bot status.')}"
        return "\n".join([title, LINE, "", box, "", hint])

    title = f"{ARROW} <b>{tiny('clone settings')}</b>"
    if page == 1:
        fsub = s.get("fsub", {})
        fsub_count = len(fsub.get("channels", []))
        fsub_text = boxes(fsub_count, config.MAX_FSUB)
        if fsub_count:
            fsub_text += " · " + tiny("on" if fsub.get("enabled") else "off")
        log = s.get("log_channel")
        running = clone.task is not None and not clone.task.done()
        uptime = format_duration(int(time.time() - clone.started_at))
        box = quote("\n".join([  # one single box
            section("bot"),
            row("name", f"@{clone.username}"),
            row("runtime", f"{dot(running)} {tiny(clone.status)} · {tiny(uptime)}"),
            "",
            section("storage"),
            row("database", db_text),
            row("storage channels", boxes(len(s.get("db_channels", [])), config.MAX_DB_CHANNELS)),
            row("log channel", str(log["id"]) if log else tiny("not set")),
            "",
            section("access"),
            row("force subscribe", fsub_text),
            "",
            section("customized"),
            row("texts", texts),
            row("images", images),
        ]))
    else:
        auto = s.get("auto_del", 0)
        box = quote("\n".join([
            section("delivery"),
            row("auto delete", tiny(format_duration(auto)) if auto else tiny("off")),
            row("post buttons", boxes(len(setting_info.get_buttons(s, "post")), MAX_BUTTONS)),
            row("message buttons", boxes(len(setting_info.get_buttons(s, "autodel")), MAX_BUTTONS)),
            "",
            section("logging"),
            row("log channel", str(s["log_channel"]["id"]) if s.get("log_channel") else tiny("not set")),
            "",
            section("team"),
            row("admins", boxes(len(s.get("admins", [])), config.MAX_ADMINS)),
            row("access", tiny("owner + admins")),
        ]))

    if not connected:
        hint = f"{ARROW} {tiny('connect your own database first. other settings stay locked until then.')}"
    elif page == 1:
        hint = f"{ARROW} {tiny('tap a button to configure your bot. use next for more settings.')}"
    else:
        hint = f"{ARROW} {tiny('tap a button to configure your bot. use previous to go back.')}"
    return "\n".join([title, LINE, "", box, "", hint, tiny(f"page {page}/2")])


async def cmd_setting(message: Message, bot: Bot, clone):
    await sess.end(bot, message.from_user.id)
    try:
        await message.delete()
    except TelegramAPIError:
        pass
    owner = is_owner(clone, message.from_user.id)
    await send_panel(bot, message.chat.id, IMG, main_caption(clone, owner), main_markup(owner))


# ───────────────────────── callback router ─────────────────────────
async def on_callback(cb: CallbackQuery, bot: Bot, clone):
    parts = cb.data.split(":")
    action, args = parts[1], parts[2:]
    handler = ACTIONS.get(action)
    if handler is None:
        return await cb.answer()
    if not is_owner(clone, cb.from_user.id) and action not in ADMIN_ACTIONS:
        return await cb.answer(tiny(OWNER_ONLY), show_alert=True)
    await sess.end(bot, cb.from_user.id)  # any button press cancels an open question

    if action in NEEDS_SAVED_LINK:
        info = await bot_info.get_bot(clone.bot_id)
        locked = not (info and info["db_url"])
    else:
        locked = action not in OPEN_WITHOUT_DB and not clone.db.connected
    if locked:
        return await cb.answer(tiny(NEED_DB), show_alert=True)
    await handler(cb, bot, clone, args)


# ───────────────────────── actions ─────────────────────────
async def a_home(cb, bot, clone, args):
    """Page 1."""
    owner = is_owner(clone, cb.from_user.id)
    await swap(cb, IMG, main_caption(clone, owner, 1), main_markup(owner, 1))


async def a_p2(cb, bot, clone, args):
    """Page 2."""
    await swap(cb, IMG, main_caption(clone, True, 2), main_markup(True, 2))


# ---- db state ----
async def _safe(coro):
    try:
        return await coro
    except Exception:
        return 0


def _num(value) -> str:
    return f"{value:,}" if isinstance(value, (int, float)) else "-"


async def dbstate_view(clone):
    markup = kb([btn("refresh", "st:dbstate:r")], [btn("back", "st:home"), btn("close", "close")])
    title = head("database state")
    stamp = row("updated", f"<code>{datetime.now(timezone.utc):%H:%M:%S} UTC</code>")

    began = time.perf_counter()
    ok = await clone.db.ping()
    ms = int((time.perf_counter() - began) * 1000)
    if not ok:
        body = quote(row("status", f"{dot(False)} {tiny('not connected')}")) + "\n\n" + tiny("use configure db to connect your database.")
        return f"{title}\n\n{body}\n\n{stamp}", markup

    try:
        stats = await clone.db.db.command("dbStats")
    except Exception:
        stats = {}
    users, banned, links = await asyncio.gather(
        _safe(clone.db.count_users()), _safe(clone_ban_user.count(clone.db)), _safe(link_info.count(clone))
    )

    connection = quote("\n".join([
        row("status", f"{dot(True)} {tiny('connected')} · <code>{ms} ms</code>"),
        row("database", mono(clone.db.db.name)),
    ]))
    if stats:
        used = stats.get("storageSize", 0) + stats.get("indexSize", 0)
        quota = config.CLONE_DB_QUOTA_MB * 1024 * 1024
        percent = min(100.0, used * 100 / quota)
        storage = quote("\n".join([
            f"<code>{bar(percent)}</code> <b>{percent:.1f}%</b>",
            row("used", f"<code>{human_size(used)}</code> / <code>{human_size(quota)}</code>"),
            row("free", f"<code>{human_size(max(0, quota - used))}</code>"),
            row("data", f"<code>{human_size(stats.get('dataSize', 0))}</code>"),
            row("indexes", f"<code>{human_size(stats.get('indexSize', 0))}</code>"),
        ]))
    else:
        storage = quote(tiny("storage details are not available for this database."))
    contents = quote("\n".join([
        row("users", f"<code>{_num(users)}</code>"),
        row("banned", f"<code>{_num(banned)}</code>"),
        row("links", f"<code>{_num(links)}</code>"),
        row("admins", f"<code>{len(clone.settings.get('admins', []))}</code>"),
        row("collections", f"<code>{_num(stats.get('collections'))}</code>"),
        row("documents", f"<code>{_num(stats.get('objects'))}</code>"),
    ]))
    text = "\n".join([
        title, "", connection, "",
        f"{ARROW} <b>{tiny('storage')}</b>", storage, "",
        f"{ARROW} <b>{tiny('contents')}</b>", contents, "",
        stamp,
    ])
    return text, markup


async def a_dbstate(cb, bot, clone, args):
    text, markup = await dbstate_view(clone)
    if args and args[0] == "r":
        await edit_panel(cb, text, markup, toast="refreshed")
    else:
        await swap(cb, IMG, text, markup)


# ---- configure db ----
async def a_cfgdb(cb, bot, clone, args):
    caption = "\n".join([
        head("configure database"),
        "",
        quote("\n".join([
            f"<b>{tiny('set database')}</b> - {tiny('connect your own mongodb link')}",
            f"<b>{tiny('del database')}</b> - {tiny('remove the saved link')}",
            f"<b>{tiny('show database')}</b> - {tiny('view the saved link')}",
        ])),
    ])
    markup = kb(
        [btn("set database", "st:setdb")],
        [btn("del database", "st:deldb"), btn("show database", "st:showdb")],
        [btn("back", "st:home"), btn("close", "close")],
    )
    await swap(cb, IMG, caption, markup)


async def a_setdb(cb, bot, clone, args):
    caption = "\n".join([
        head("set database"),
        "",
        tiny("send your mongodb link (mongodb:// or mongodb+srv://)."),
        tiny("your message is deleted right after reading. this session ends in 5 minutes."),
    ])
    await ask(cb, bot, "db_url", caption, kb([btn("cancel", "st:cfgdb")]))


async def a_deldb(cb, bot, clone, args):
    await runtime.disconnect_db(clone)
    await bot_info.clear_db_url(clone.bot_id)
    await swap(cb, IMG, tiny("database removed. settings are locked until you connect a database again."), back_close("st:cfgdb"))


async def a_showdb(cb, bot, clone, args):
    info = await bot_info.get_bot(clone.bot_id)
    caption = f"{head('your database link')}\n\n{mono(info['db_url'])}\n\n{tiny('tap the link to copy. keep it private.')}"
    await swap(cb, None, caption, back_close("st:cfgdb"))


# ---- set text / set image ----
async def a_text(cb, bot, clone, args):
    if not args:
        done = len(clone.settings.get("texts", {}))
        caption = "\n".join([
            head("set text"), "",
            tiny("pick a text to change. without a custom text the default is used. tiny text, bold, italic and quote formatting are kept."),
            "",
            row("customized", boxes(done, len(TEXT_KEYS))) + "  ·  ✓ = " + tiny("changed"),
        ])
        return await swap(cb, IMG, caption, pick_markup("text", TEXT_KEYS, clone))
    key = args[0]
    label = dict(TEXT_KEYS).get(key)
    if not label:
        return
    custom = clone.settings.get("texts", {}).get(key)
    lines = [head(label), "", tiny("send the new text now.")]
    if key == "autodel":
        lines.append(tiny("your text must contain [time]. it is replaced by the delete time. example: files are deleted in [time]"))
    lines.append(tiny(f"max {config.MAX_TEXT_LENGTH} characters. " + ("a custom text is set." if custom else "using the default text.")))
    rows = [[btn("reset to default", f"st:reset:text:{key}")]] if custom else []
    rows.append([btn("cancel", "st:text")])
    await ask(cb, bot, f"text:{key}", "\n".join(lines), kb(*rows))


async def a_image(cb, bot, clone, args):
    if not args:
        done = len(clone.settings.get("images", {}))
        caption = "\n".join([
            head("set image"), "",
            tiny("pick an image to change. without a custom image the default is used."),
            "",
            row("customized", boxes(done, len(IMAGE_KEYS))) + "  ·  ✓ = " + tiny("changed"),
        ])
        return await swap(cb, IMG, caption, pick_markup("image", IMAGE_KEYS, clone))
    key = args[0]
    label = dict(IMAGE_KEYS).get(key)
    if not label:
        return
    custom = clone.settings.get("images", {}).get(key)
    lines = [
        head(label), "",
        tiny("send a photo now (or an image link)."),
        tiny("a custom image is set." if custom else "using the default image."),
    ]
    rows = [[btn("reset to default", f"st:reset:image:{key}")]] if custom else []
    rows.append([btn("cancel", "st:image")])
    await ask(cb, bot, f"image:{key}", "\n".join(lines), kb(*rows))


async def a_reset(cb, bot, clone, args):
    kind, key = args[0], args[1]
    path = f"{'texts' if kind == 'text' else 'images'}.{key}"
    if not await save_cb(cb, clone, path, None):
        return
    await cb.answer(tiny("reset to default"))
    await (a_text if kind == "text" else a_image)(cb, bot, clone, [])


# ---- force subscribe ----
def fsub_view(clone):
    fsub = clone.settings.get("fsub", {})
    channels, enabled = fsub.get("channels", []), fsub.get("enabled", False)
    info = [
        row("status", f"{dot(enabled)} " + tiny("enabled" if enabled else "disabled")),
        row("channels", boxes(len(channels), config.MAX_FSUB)),
    ]
    info += [f"{i}. {html.escape(ch['title'])}" for i, ch in enumerate(channels, 1)]
    rows = [[btn(f"remove {ch['title'][:18]}", f"st:fsub:rm:{ch['id']}")] for ch in channels]
    if len(channels) < config.MAX_FSUB:
        rows.append([btn("add channel", "st:fsub:add")])
    rows.append([btn("disable" if enabled else "enable", "st:fsub:toggle")])
    rows.append([btn("back", "st:home"), btn("close", "close")])
    return "\n".join([head("force subscribe"), "", quote("\n".join(info))]), kb(*rows)


async def a_fsub(cb, bot, clone, args):
    fsub = clone.settings.get("fsub", {})
    channels = list(fsub.get("channels", []))
    action = args[0] if args else None

    if action == "add":
        if len(channels) >= config.MAX_FSUB:
            return await cb.answer(tiny(f"maximum {config.MAX_FSUB} channels"), show_alert=True)
        return await ask(cb, bot, "chan:fsub", channel_prompt("force subscribe channel", None, "fsub"), kb([btn("cancel", "st:fsub")]))
    if action == "rm":
        channels = [c for c in channels if c["id"] != int(args[1])]
        if not await save_cb(cb, clone, "fsub.channels", channels):
            return
        if not channels:
            await save_cb(cb, clone, "fsub.enabled", False)
    elif action == "toggle":
        enable = not fsub.get("enabled", False)
        if enable and not channels:
            return await cb.answer(tiny("add a channel first"), show_alert=True)
        if not await save_cb(cb, clone, "fsub.enabled", enable):
            return
    text, markup = fsub_view(clone)
    await swap(cb, IMG, text, markup)


# ---- storage (db) channels: up to 5 ----
def dbch_view(clone):
    channels = clone.settings.get("db_channels", [])
    info = [row("channels", boxes(len(channels), config.MAX_DB_CHANNELS))]
    info += [f"{i}. {html.escape(ch['title'])}" for i, ch in enumerate(channels, 1)] or [tiny("no storage channel yet.")]
    rows = [[btn(f"remove {ch['title'][:18]}", f"st:dbch:rm:{ch['id']}")] for ch in channels]
    if len(channels) < config.MAX_DB_CHANNELS:
        rows.append([btn("add channel", "st:dbch:add")])
    rows.append([btn("back", "st:home"), btn("close", "close")])
    note = tiny("files for /genlink and /batch come from these channels.")
    return "\n".join([head("storage channels"), "", quote("\n".join(info)), "", note]), kb(*rows)


async def a_dbch(cb, bot, clone, args):
    channels = list(clone.settings.get("db_channels", []))
    action = args[0] if args else None
    if action == "add":
        if len(channels) >= config.MAX_DB_CHANNELS:
            return await cb.answer(tiny(f"maximum {config.MAX_DB_CHANNELS} channels"), show_alert=True)
        return await ask(cb, bot, "chan:db", channel_prompt("storage channel", None, "db"), kb([btn("cancel", "st:dbch")]))
    if action == "rm":
        channels = [c for c in channels if c["id"] != int(args[1])]
        if not await save_cb(cb, clone, "db_channels", channels):
            return
    text, markup = dbch_view(clone)
    await swap(cb, IMG, text, markup)


# ---- log channel (page 2) ----
def channel_prompt(label: str, current, kind: str) -> str:
    lines = [head("set " + label)]
    if kind == "log":
        lines += ["", row("current", str(current["id"]) if current else tiny("not set"))]
    lines += [
        "",
        tiny("send one of these:"),
        tiny("- a message forwarded from the channel"),
        tiny("- the channel id (-100...)"),
        tiny("- the channel @username or link"),
        "",
        tiny("add me as admin there first" + ("." if kind == "fsub" else " with permission to post messages.")),
    ]
    return "\n".join(lines)


async def a_logch(cb, bot, clone, args):
    key, label = CHANNEL_KINDS["log"]
    if args and args[0] == "rm":
        if await save_cb(cb, clone, key, None):
            await swap(cb, IMG, main_caption(clone, True, 2), main_markup(True, 2))
        return
    current = clone.settings.get(key)
    rows = [[btn("remove channel", "st:logch:rm")]] if current else []
    rows.append([btn("cancel", "st:p2")])
    await ask(cb, bot, "chan:log", channel_prompt(label, current, "log"), kb(*rows))


# ---- auto delete (page 2) ----
PRESETS = [[30, 60, 300], [600, 1800, 3600], [21600, 43200, 86400]]


async def a_autodel(cb, bot, clone, args):
    current = clone.settings.get("auto_del", 0)
    if args and args[0] == "custom":
        caption = "\n".join([
            head("custom time"), "",
            tiny("send the time in this format, no spaces:"),
            "<code>1h30m56s</code>",
            tiny(f"minimum {format_duration(config.AUTO_DEL_MIN)}, maximum {format_duration(config.AUTO_DEL_MAX)}."),
        ])
        return await ask(cb, bot, "autodel", caption, kb([btn("cancel", "st:autodel")]))
    if args:
        current = int(args[0])
        if not await save_cb(cb, clone, "auto_del", current):
            return
    rows = [[btn(("✓ " if current == s else "") + format_duration(s), f"st:autodel:{s}") for s in line] for line in PRESETS]
    rows.append([btn("custom time", "st:autodel:custom"), btn(("✓ " if not current else "") + "off", "st:autodel:0")])
    rows.append([btn("back", "st:p2"), btn("close", "close")])
    caption = "\n".join([
        head("auto delete"), "",
        tiny("choose when the bot deletes the files it sends."),
        "",
        quote(row("current", tiny(format_duration(current)) if current else tiny("off"))),
    ])
    await swap(cb, IMG, caption, kb(*rows))


# ---- add button (page 2): up to 5 buttons per type, 2 per row ----
def buttons_view(clone):
    info = []
    for key, label in BUTTON_KEYS:
        info.append(row(label, boxes(len(setting_info.get_buttons(clone.settings, key)), MAX_BUTTONS)))
    lines = [
        head("add button"), "",
        tiny(f"add up to {MAX_BUTTONS} link buttons under your files and under the auto delete notice. they are arranged automatically, 2 in a row."),
        "",
        quote("\n".join(info)),
    ]
    if not clone.settings.get("auto_del"):
        lines += ["", tiny("note: the auto del message buttons are shown only while auto delete is on.")]
    rows = [[btn(("✓ " if setting_info.get_buttons(clone.settings, key) else "") + label, f"st:btn:{key}")] for key, label in BUTTON_KEYS]
    rows.append([btn("back", "st:p2"), btn("close", "close")])
    return "\n".join(lines), kb(*rows)


def button_list_view(clone, key: str):
    buttons = setting_info.get_buttons(clone.settings, key)
    names = [f"{i}. {html.escape(b['text'])}" for i, b in enumerate(buttons, 1)] or [tiny("no button yet.")]
    lines = [
        head(dict(BUTTON_KEYS)[key]), "",
        quote("\n".join([row("buttons", boxes(len(buttons), MAX_BUTTONS))] + names)),
        "",
        tiny("the layout is automatic: 2 buttons in a row."),
    ]
    if key == "autodel" and not clone.settings.get("auto_del"):
        lines.append(tiny("note: these are shown only while auto delete is on."))
    remove = [btn(f"remove {i} {b['text'][:14]}", f"st:btn:{key}:rm:{i - 1}") for i, b in enumerate(buttons, 1)]
    rows = [remove[i:i + 2] for i in range(0, len(remove), 2)]
    if len(buttons) < MAX_BUTTONS:
        rows.append([btn("add button", f"st:btn:{key}:add")])
    rows.append([btn("back", "st:btn"), btn("close", "close")])
    return "\n".join(lines), kb(*rows)


async def a_btn(cb, bot, clone, args):
    labels = dict(BUTTON_KEYS)
    key = args[0] if args else None
    if key in labels:
        action = args[1] if len(args) > 1 else None
        buttons = setting_info.get_buttons(clone.settings, key)
        if action == "add":
            if len(buttons) >= MAX_BUTTONS:
                return await cb.answer(tiny(f"maximum {MAX_BUTTONS} buttons"), show_alert=True)
            caption = "\n".join([
                head(labels[key]), "",
                row("button", boxes(len(buttons) + 1, MAX_BUTTONS)), "",
                tiny("send the button name (max 25 characters)."),
            ])
            return await ask(cb, bot, f"btn:name:{key}", caption, kb([btn("cancel", f"st:btn:{key}")]))
        if action == "rm" and len(args) > 2 and args[2].isdigit() and int(args[2]) < len(buttons):
            del buttons[int(args[2])]
            if not await save_cb(cb, clone, f"buttons.{key}", buttons or None):
                return
        text, markup = button_list_view(clone, key)
        return await swap(cb, IMG, text, markup)
    text, markup = buttons_view(clone)
    await swap(cb, IMG, text, markup)


# ---- add admin (page 2) ----
def admin_view(clone):
    admins = clone.settings.get("admins", [])
    perms = (
        f"{tiny('admins can use')} <code>/genlink</code> <code>/batch</code> <code>/tlink</code> <code>/del_link</code> "
        f"<code>/show_links</code> <code>/records</code> <code>/profile</code>\n"
        f"{tiny('and can edit texts and images, and view db state and bot status.')}\n"
        f"{tiny('everything else stays owner only.')}"
    )
    info = [row("admins", boxes(len(admins), config.MAX_ADMINS))]
    info += [f"{i}. {html.escape(a['name'])} - <code>{a['id']}</code>" for i, a in enumerate(admins, 1)]
    rows = [[btn(f"remove {a['name'][:18]}", f"st:admin:rm:{a['id']}")] for a in admins]
    if len(admins) < config.MAX_ADMINS:
        rows.append([btn("add admin", "st:admin:add")])
    rows.append([btn("back", "st:p2"), btn("close", "close")])
    return "\n".join([head("admins"), "", quote(perms), "", quote("\n".join(info))]), kb(*rows)


async def a_admin(cb, bot, clone, args):
    admins = list(clone.settings.get("admins", []))
    action = args[0] if args else None
    if action == "add":
        if len(admins) >= config.MAX_ADMINS:
            return await cb.answer(tiny(f"maximum {config.MAX_ADMINS} admins"), show_alert=True)
        caption = "\n".join([
            head("add admin"), "",
            tiny("send the user id, or forward any message from the user."),
            tiny("the user must be a normal user of your bot (they must have sent /start) and must not be banned."),
        ])
        return await ask(cb, bot, "admin:add", caption, kb([btn("cancel", "st:admin")]))
    if action == "rm":
        admins = [a for a in admins if a["id"] != int(args[1])]
        if not await save_cb(cb, clone, "admins", admins):
            return
    text, markup = admin_view(clone)
    await swap(cb, IMG, text, markup)


# ---- bot status (page 2) ----
async def status_view(bot: Bot, clone, back: str):
    s = clone.settings
    fsub = s.get("fsub", {})
    storage_channels = s.get("db_channels", [])
    db_ok = await clone.db.ping()
    storage_states, log_state, fsub_ok = await asyncio.gather(
        asyncio.gather(*(channel_state(bot, c) for c in storage_channels)),
        channel_state(bot, s.get("log_channel")),
        asyncio.gather(*(channel_ok(bot, c) for c in fsub.get("channels", []))),
    )
    running = clone.task is not None and not clone.task.done()
    uptime = format_duration(int(time.time() - clone.started_at))
    auto = s.get("auto_del", 0)
    users = await clone.db.count_users() if db_ok else 0

    db_text = tiny("not connected")
    if db_ok:
        db_text = tiny("connected") + f" · <code>{users:,}</code> " + tiny("users")
    bot_block = quote("\n".join([
        row("bot", f"@{clone.username}"),
        row("runtime", f"{dot(running)} {tiny(clone.status)}"),
        row("uptime", f"<code>{uptime}</code>"),
        row("database", f"{dot(db_ok)} {db_text}"),
    ]))
    channel_lines = [row("storage", state) for state in storage_states] or [row("storage", tiny("not set"))]
    channel_lines.append(row("log", log_state))
    channel_block = quote("\n".join(channel_lines))
    fsub_text = tiny(f"on - {sum(fsub_ok)}/{len(fsub_ok)} channels reachable") if fsub.get("enabled") else tiny("off")
    feature_block = quote("\n".join([
        row("force subscribe", fsub_text),
        row("auto delete", tiny(format_duration(auto)) if auto else tiny("off")),
        row("buttons", f"<code>{len(setting_info.get_buttons(s, 'post')) + len(setting_info.get_buttons(s, 'autodel'))}</code>"),
        row("admins", f"<code>{len(s.get('admins', []))}</code>"),
    ]))
    stamp = row("updated", f"<code>{datetime.now(timezone.utc):%H:%M:%S} UTC</code>")
    text = "\n".join([head("bot status"), "", bot_block, "", channel_block, "", feature_block, "", stamp])
    return text, kb([btn("refresh", "st:status:r")], [btn("back", back), btn("close", "close")])


async def a_status(cb, bot, clone, args):
    back = "st:p2" if is_owner(clone, cb.from_user.id) else "st:home"  # admins have no page 2
    text, markup = await status_view(bot, clone, back)
    if args and args[0] == "r":
        await edit_panel(cb, text, markup, toast="refreshed")
    else:
        await swap(cb, IMG, text, markup)


ACTIONS = {
    "home": a_home,
    "p2": a_p2,
    "dbstate": a_dbstate,
    "cfgdb": a_cfgdb,
    "setdb": a_setdb,
    "deldb": a_deldb,
    "showdb": a_showdb,
    "text": a_text,
    "image": a_image,
    "reset": a_reset,
    "fsub": a_fsub,
    "autodel": a_autodel,
    "dbch": a_dbch,
    "logch": a_logch,
    "btn": a_btn,
    "admin": a_admin,
    "status": a_status,
}


# ───────────────────────── typed answers (sessions) ─────────────────────────
async def delete_quietly(message: Message):
    try:
        await message.delete()
    except TelegramAPIError:
        pass


async def handle_db(message: Message, bot: Bot, clone, session):
    url = (message.text or "").strip()
    await delete_quietly(message)  # the link contains a password
    if not URI_RE.fullmatch(url):
        return await message.answer(tiny("invalid link. send a mongodb:// or mongodb+srv:// link."))
    wait = await message.answer(tiny("checking connection..."))
    ok, reason = await runtime.connect_db(clone, url)
    await delete_quietly(wait)
    if not ok:
        return await message.answer(tiny(f"could not connect: {reason}. send another link or press cancel."))
    await bot_info.set_db_url(clone.bot_id, url)  # saved encrypted in the platform database
    await sess.end(bot, message.from_user.id)
    await message.answer(good("database connected and saved"), reply_markup=back_close("st:home"))


async def handle_text(message: Message, bot: Bot, clone, session):
    key = session.kind.split(":")[1]
    if not message.text:
        return await message.answer(tiny("please send text only."))
    if len(message.text) > config.MAX_TEXT_LENGTH:
        return await message.answer(tiny(f"too long. maximum {config.MAX_TEXT_LENGTH} characters."))
    if key == "autodel" and "[time]" not in message.text:
        return await message.answer(tiny("your text must contain [time]. example: files are deleted in [time]"))
    if not await save_msg(message, clone, f"texts.{key}", message.html_text):  # keeps bold, quote, links...
        return
    await sess.end(bot, message.from_user.id)
    await message.answer(good("text updated"), reply_markup=back_close("st:text"))


async def handle_image(message: Message, bot: Bot, clone, session):
    key = session.kind.split(":")[1]
    if message.photo:
        value = message.photo[-1].file_id
    elif message.text and re.fullmatch(r"https?://\S+", message.text.strip()):
        value = message.text.strip()
    else:
        return await message.answer(tiny("please send a photo or an image link."))
    if not await save_msg(message, clone, f"images.{key}", value):
        return
    await sess.end(bot, message.from_user.id)
    await message.answer(good("image updated"), reply_markup=back_close("st:image"))


async def handle_autodel(message: Message, bot: Bot, clone, session):
    seconds = parse_duration(message.text or "")
    if seconds is None:
        return await message.answer(tiny("wrong format. use something like") + " <code>1h30m56s</code> " + tiny("(no spaces)."))
    if not config.AUTO_DEL_MIN <= seconds <= config.AUTO_DEL_MAX:
        return await message.answer(tiny(f"time must be between {format_duration(config.AUTO_DEL_MIN)} and {format_duration(config.AUTO_DEL_MAX)}."))
    if not await save_msg(message, clone, "auto_del", seconds):
        return
    await sess.end(bot, message.from_user.id)
    await message.answer(good(f"auto delete set to {format_duration(seconds)}"), reply_markup=back_close("st:autodel"))


def clean_url(text: str):
    url = text.strip()
    if url.lower().startswith("t.me/"):
        url = "https://" + url
    return url if URL_RE.fullmatch(url) else None


async def handle_btn(message: Message, bot: Bot, clone, session):
    _, step, key = session.kind.split(":")
    if not message.text:
        return await message.answer(tiny("please send text only."))
    if step == "name":
        name = message.text.strip()
        if not 1 <= len(name) <= 25:
            return await message.answer(tiny("the name must be 1-25 characters."))
        caption = "\n".join([
            head(dict(BUTTON_KEYS)[key]), "",
            row("name", html.escape(name)), "",
            tiny("now send the link (https://... or t.me/...)."),
        ])
        return await next_step(message, bot, session, f"btn:url:{key}", caption, kb([btn("cancel", f"st:btn:{key}")]), name=name)
    url = clean_url(message.text)
    if url is None:
        return await message.answer(tiny("invalid link. send a link like https://example.com or t.me/yourchannel."))
    buttons = setting_info.get_buttons(clone.settings, key)
    if len(buttons) >= MAX_BUTTONS:
        return await message.answer(tiny(f"maximum {MAX_BUTTONS} buttons."))
    buttons.append({"text": session.data["name"], "url": url})
    if not await save_msg(message, clone, f"buttons.{key}", buttons):
        return
    await sess.end(bot, message.from_user.id)
    # preview = the real keyboard (2 per row), then the panel buttons
    await message.answer(
        good(f"button saved ({len(buttons)}/{MAX_BUTTONS}) - preview:"),
        reply_markup=kb(
            *setting_info.button_rows(buttons),
            [btn("add another", f"st:btn:{key}:add"), btn("back", f"st:btn:{key}")],
            [btn("close", "close")],
        ),
    )


async def handle_admin(message: Message, bot: Bot, clone, session):
    origin = message.forward_origin
    if origin is not None:
        if origin.type != "user":
            return await message.answer(tiny("that forward hides the sender. send the user id instead."))
        user_id = origin.sender_user.id
    elif message.text and message.text.strip().isdigit():
        user_id = int(message.text.strip())
    else:
        return await message.answer(tiny("send the user id (numbers only) or forward a message from the user."))

    admins = list(clone.settings.get("admins", []))
    if user_id == clone.owner_id:
        return await message.answer(tiny("you are the owner already."))
    if any(a["id"] == user_id for a in admins):
        return await message.answer(tiny("this user is already an admin."))
    if len(admins) >= config.MAX_ADMINS:
        return await message.answer(tiny(f"maximum {config.MAX_ADMINS} admins."))
    if user_id in clone.banned:
        return await message.answer(tiny("this user is banned. unban them first."))
    try:
        doc = await clone.db.db[config.CLONE_USERS_COLLECTION].find_one({"_id": user_id})
    except PyMongoError:
        return await message.answer(tiny(DB_ERROR))
    if doc is None:
        return await message.answer(tiny("this person is not a normal user of your bot yet. ask them to send /start to your bot first."))

    admins.append({"id": user_id, "name": doc["name"], "username": doc.get("username"), "added_at": datetime.now(timezone.utc)})
    if not await save_msg(message, clone, "admins", admins):
        return
    await sess.end(bot, message.from_user.id)
    await message.answer(f"{ARROW} {html.escape(doc['name'])} " + tiny("is now an admin"), reply_markup=back_close("st:admin"))
    try:
        await bot.send_message(user_id, good("you are now an admin of this bot. send /setting to see what you can do."))
    except TelegramAPIError:
        pass


def parse_ref(text: str):
    """channel id / @username / t.me link -> something bot.get_chat accepts."""
    t = text.strip()
    if re.fullmatch(r"-?\d{5,}", t):
        n = int(t)
        return n if n < 0 else int(f"-100{n}")
    m = re.search(r"t\.me/c/(\d+)", t)
    if m:
        return int(f"-100{m.group(1)}")
    m = re.search(r"t\.me/(?!c/|joinchat|\+)([A-Za-z]\w{3,31})", t) or re.fullmatch(r"@([A-Za-z]\w{3,31})", t)
    return f"@{m.group(1)}" if m else None


async def resolve_chat(bot: Bot, message: Message):
    """Forwarded post, id, username or link -> (chat, error)."""
    origin = message.forward_origin
    if origin is not None:
        if origin.type != "channel":
            return None, "that forward is not from a channel."
        ref = origin.chat.id
    else:
        ref = parse_ref(message.text) if message.text else None
        if ref is None:
            return None, "send a forwarded post, the channel id, or its @username / link. private invite links cannot be read - forward a post instead."
    try:
        return await bot.get_chat(ref), None
    except TelegramAPIError:
        return None, "i cannot see that channel. add me as admin there first, then try again."


async def check_access(bot: Bot, chat, kind: str):
    """Verify channel type and my admin rights. Returns (error, invite_link)."""
    if kind in POST_KINDS and chat.type != "channel":
        return "this must be a channel.", None
    if chat.type not in ("channel", "supergroup"):
        return "this must be a channel or supergroup.", None
    try:
        member = await bot.get_chat_member(chat.id, bot.id)
    except TelegramAPIError:
        return "i am not a member there. add me as admin first.", None
    if member.status != "administrator":
        return "i am not an admin there. promote me first.", None
    if kind in POST_KINDS and not getattr(member, "can_post_messages", False):
        return "i need the permission to post messages there.", None
    if kind != "fsub":
        return None, None
    if chat.username:
        return None, f"https://t.me/{chat.username}"
    if not getattr(member, "can_invite_users", False):
        return "i need the permission to invite users there.", None
    try:
        return None, (await bot.create_chat_invite_link(chat.id, name="fsub")).invite_link
    except TelegramAPIError:
        return "i could not create an invite link there.", None


async def handle_channel(message: Message, bot: Bot, clone, session):
    kind = session.kind.split(":")[1]  # fsub / db / log
    chat, error = await resolve_chat(bot, message)
    if error:
        return await message.answer(tiny(error))
    error, link = await check_access(bot, chat, kind)
    if error:
        return await message.answer(tiny(error))
    title = chat.title or str(chat.id)

    if kind in ("fsub", "db"):
        path, limit, back = ("fsub.channels", config.MAX_FSUB, "st:fsub") if kind == "fsub" else ("db_channels", config.MAX_DB_CHANNELS, "st:dbch")
        channels = list(clone.settings.get("fsub", {}).get("channels", []) if kind == "fsub" else clone.settings.get("db_channels", []))
        if any(c["id"] == chat.id for c in channels):
            return await message.answer(tiny("this channel is already added."))
        if len(channels) >= limit:
            return await message.answer(tiny(f"maximum {limit} channels."))
        channels.append({"id": chat.id, "title": title, "link": link} if kind == "fsub" else {"id": chat.id, "title": title})
        if not await save_msg(message, clone, path, channels):
            return
    else:
        if not await save_msg(message, clone, CHANNEL_KINDS[kind][0], {"id": chat.id, "title": title}):
            return
        back = "st:p2"  # the log channel lives on page 2
    await sess.end(bot, message.from_user.id)
    await message.answer(f"{html.escape(title)}\n" + good("connected"), reply_markup=back_close(back))


async def on_session_message(message: Message, bot: Bot, clone, session):
    kind = session.kind
    if not is_owner(clone, message.from_user.id) and not kind.startswith(ADMIN_SESSIONS):
        return  # admins may only answer text / image questions
    if kind == "db_url":
        await handle_db(message, bot, clone, session)
    elif kind.startswith("text:"):
        await handle_text(message, bot, clone, session)
    elif kind.startswith("image:"):
        await handle_image(message, bot, clone, session)
    elif kind == "autodel":
        await handle_autodel(message, bot, clone, session)
    elif kind.startswith("chan:"):
        await handle_channel(message, bot, clone, session)
    elif kind.startswith("btn:"):
        await handle_btn(message, bot, clone, session)
    elif kind == "admin:add":
        await handle_admin(message, bot, clone, session)


def build_router() -> Router:
    """A new router per clone (aiogram routers can only have one parent)."""
    router = Router()
    router.message.filter(F.chat.type == "private")
    staff = StaffOnly()  # owner + admins; owner-only buttons are checked in on_callback
    router.message.middleware(staff)
    router.callback_query.middleware(staff)
    router.message.register(cmd_setting, Command("setting"))
    router.message.register(on_session_message, has_session("db_url", "text:", "image:", "autodel", "chan:", "btn:", "admin:"))
    router.callback_query.register(on_callback, F.data.startswith("st:"))
    return router
