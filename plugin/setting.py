"""plugin/setting.py - /setting for clone bots.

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
    dot,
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

IMG = config.CLONE_SETTING_IMAGE
LINE = "▬▬▬▬▬▬▬▬▬▬▬▬▬▬"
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

OPEN_WITHOUT_DB = {"home", "dbstate", "cfgdb", "setdb", "status"}  # owner, no database needed
NEEDS_SAVED_LINK = {"showdb", "deldb"}
ADMIN_ACTIONS = {"home", "dbstate", "status", "text", "image", "reset"}  # what admins may press
ADMIN_SESSIONS = ("text:", "image:")


# ───────────────────────── small helpers ─────────────────────────
def header(emoji: str, title: str) -> str:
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
    """Text/image menu - a ✅ marks every section the owner already customized."""
    done = clone.settings.get("texts" if prefix == "text" else "images", {})
    buttons = [btn(("✅ " if key in done else "") + label, f"st:{prefix}:{key}") for key, label in keys]
    grid = [buttons[i:i + 2] for i in range(0, len(buttons), 2)]
    grid.append([btn("back", "st:home"), btn("close", "close")])
    return kb(*grid)


# ───────────────────────── main panel ─────────────────────────
def main_markup(owner: bool):
    if not owner:  # admins see a smaller panel
        return kb(
            [btn("db state", "st:dbstate"), btn("bot status", "st:status")],
            [btn("set text", "st:text"), btn("set image", "st:image")],
            [btn("close", "close")],
        )
    return kb(
        [btn("db state", "st:dbstate"), btn("configure db", "st:cfgdb")],
        [btn("set text", "st:text"), btn("set image", "st:image")],
        [btn("add fsub", "st:fsub"), btn("auto del", "st:autodel")],
        [btn("db channel", "st:dbch"), btn("log channel", "st:logch")],
        [btn("add button", "st:btn"), btn("add admin", "st:admin")],
        [btn("bot status", "st:status")],
        [btn("close", "close")],
    )


def main_caption(clone, owner: bool = True) -> str:
    s = clone.settings
    fsub = s.get("fsub", {})
    auto = s.get("auto_del", 0)
    connected = clone.db.connected
    core = quote("\n".join([
        row("🗄 database", f"{dot(connected)} " + tiny("connected" if connected else "not connected")),
        row("📦 storage channels", f"<code>{len(s.get('db_channels', []))}/{config.MAX_DB_CHANNELS}</code>"),
        row("📝 log channel", channel_name(s.get("log_channel"))),
    ]))
    extras = quote("\n".join([
        row("📢 force subscribe", tiny(f"on - {len(fsub.get('channels', []))} channels") if fsub.get("enabled") else tiny("off")),
        row("⏳ auto delete", tiny(format_duration(auto)) if auto else tiny("off")),
        row("🎨 customized", f"<code>{len(s.get('texts', {})) + len(s.get('images', {}))}/{len(TEXT_KEYS) + len(IMAGE_KEYS)}</code>"),
        row("🔘 buttons", f"<code>{len(s.get('buttons', {}))}/{len(BUTTON_KEYS)}</code>"),
        row("👮 admins", f"<code>{len(s.get('admins', []))}/{config.MAX_ADMINS}</code>"),
    ]))
    if not owner:
        hint = tiny("admin access: you can edit texts and images and view db state and bot status.")
    elif connected:
        hint = tiny("tap a button to configure your bot.")
    else:
        hint = tiny("⚠ connect your own database first. other settings stay locked until then.")
    title = "clone settings" if owner else "settings - admin"
    return "\n".join([header("⚙️", title), "", core, "", extras, "", hint])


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
    owner = is_owner(clone, cb.from_user.id)
    await swap(cb, IMG, main_caption(clone, owner), main_markup(owner))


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
    head = header("🗄", "database state")
    stamp = row("updated", f"<code>{datetime.now(timezone.utc):%H:%M:%S} UTC</code>")

    began = time.perf_counter()
    ok = await clone.db.ping()
    ms = int((time.perf_counter() - began) * 1000)
    if not ok:
        body = quote(row("status", f"🔴 {tiny('not connected')}")) + "\n\n" + tiny("use configure db to connect your database.")
        return f"{head}\n\n{body}\n\n{stamp}", markup

    try:
        stats = await clone.db.db.command("dbStats")
    except Exception:
        stats = {}
    users, banned, links = await asyncio.gather(
        _safe(clone.db.count_users()), _safe(clone_ban_user.count(clone.db)), _safe(link_info.count(clone))
    )

    connection = quote("\n".join([
        row("status", f"🟢 {tiny('connected')} · <code>{ms} ms</code>"),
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
        head, "", connection, "",
        f"💾 <b>{tiny('storage')}</b>", storage, "",
        f"📊 <b>{tiny('contents')}</b>", contents, "",
        stamp,
    ])
    return text, markup


async def a_dbstate(cb, bot, clone, args):
    text, markup = await dbstate_view(clone)
    if args and args[0] == "r":
        await edit_panel(cb, text, markup, toast="refreshed ✅")
    else:
        await swap(cb, IMG, text, markup)


# ---- configure db ----
async def a_cfgdb(cb, bot, clone, args):
    caption = "\n".join([
        header("🛠", "configure database"),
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
        header("🔗", "set database"),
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
    caption = f"{header('🔗', 'your database link')}\n\n{mono(info['db_url'])}\n\n{tiny('tap the link to copy. keep it private.')}"
    await swap(cb, None, caption, back_close("st:cfgdb"))


# ---- set text / set image ----
async def a_text(cb, bot, clone, args):
    if not args:
        done = len(clone.settings.get("texts", {}))
        caption = "\n".join([
            header("📝", "set text"), "",
            tiny("pick a text to change. without a custom text the default is used. tiny text, bold, italic and quote formatting are kept."),
            "",
            row("customized", f"<code>{done}/{len(TEXT_KEYS)}</code>") + "  ·  ✅ = " + tiny("changed"),
        ])
        return await swap(cb, IMG, caption, pick_markup("text", TEXT_KEYS, clone))
    key = args[0]
    label = dict(TEXT_KEYS).get(key)
    if not label:
        return
    custom = clone.settings.get("texts", {}).get(key)
    lines = [header("📝", label), "", tiny("send the new text now.")]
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
            header("🖼", "set image"), "",
            tiny("pick an image to change. without a custom image the default is used."),
            "",
            row("customized", f"<code>{done}/{len(IMAGE_KEYS)}</code>") + "  ·  ✅ = " + tiny("changed"),
        ])
        return await swap(cb, IMG, caption, pick_markup("image", IMAGE_KEYS, clone))
    key = args[0]
    label = dict(IMAGE_KEYS).get(key)
    if not label:
        return
    custom = clone.settings.get("images", {}).get(key)
    lines = [
        header("🖼", label), "",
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
        row("channels", f"<code>{len(channels)}/{config.MAX_FSUB}</code>"),
    ]
    info += [f"{i}. {html.escape(ch['title'])}" for i, ch in enumerate(channels, 1)]
    rows = [[btn(f"remove {ch['title'][:18]}", f"st:fsub:rm:{ch['id']}")] for ch in channels]
    if len(channels) < config.MAX_FSUB:
        rows.append([btn("add channel", "st:fsub:add")])
    rows.append([btn("disable" if enabled else "enable", "st:fsub:toggle")])
    rows.append([btn("back", "st:home"), btn("close", "close")])
    return "\n".join([header("📢", "force subscribe"), "", quote("\n".join(info))]), kb(*rows)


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
    info = [row("channels", f"<code>{len(channels)}/{config.MAX_DB_CHANNELS}</code>")]
    info += [f"{i}. {html.escape(ch['title'])}" for i, ch in enumerate(channels, 1)] or [tiny("no storage channel yet.")]
    rows = [[btn(f"remove {ch['title'][:18]}", f"st:dbch:rm:{ch['id']}")] for ch in channels]
    if len(channels) < config.MAX_DB_CHANNELS:
        rows.append([btn("add channel", "st:dbch:add")])
    rows.append([btn("back", "st:home"), btn("close", "close")])
    note = tiny("files for /genlink and /batch come from these channels.")
    return "\n".join([header("📦", "storage channels"), "", quote("\n".join(info)), "", note]), kb(*rows)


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


# ---- log channel ----
def channel_prompt(label: str, current, kind: str) -> str:
    lines = [header("📡", "set " + label)]
    if kind == "log":
        lines += ["", row("current", channel_name(current))]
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
            await swap(cb, IMG, main_caption(clone), main_markup(True))
        return
    current = clone.settings.get(key)
    rows = [[btn("remove channel", "st:logch:rm")]] if current else []
    rows.append([btn("cancel", "st:home")])
    await ask(cb, bot, "chan:log", channel_prompt(label, current, "log"), kb(*rows))


# ---- auto delete ----
PRESETS = [[30, 60, 300], [600, 1800, 3600], [21600, 43200, 86400]]


async def a_autodel(cb, bot, clone, args):
    current = clone.settings.get("auto_del", 0)
    if args and args[0] == "custom":
        caption = "\n".join([
            header("⏳", "custom time"), "",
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
    rows.append([btn("back", "st:home"), btn("close", "close")])
    caption = "\n".join([
        header("⏳", "auto delete"), "",
        tiny("choose when the bot deletes the files it sends."),
        "",
        quote(row("current", tiny(format_duration(current)) if current else tiny("off"))),
    ])
    await swap(cb, IMG, caption, kb(*rows))


# ---- add button ----
def buttons_view(clone):
    buttons = clone.settings.get("buttons", {})
    info = []
    for key, label in BUTTON_KEYS:
        button = buttons.get(key)
        info.append(row(label, f"✅ {html.escape(button['text'])}" if button else tiny("not set")))
    lines = [
        header("🔘", "add button"), "",
        tiny("add a link button that is shown under your files or under the auto delete notice."),
        "",
        quote("\n".join(info)),
    ]
    if not clone.settings.get("auto_del"):
        lines += ["", tiny("note: the auto del message button is shown only while auto delete is on.")]
    rows = [[btn(("✅ " if key in buttons else "") + label, f"st:btn:{key}")] for key, label in BUTTON_KEYS]
    rows.append([btn("back", "st:home"), btn("close", "close")])
    return "\n".join(lines), kb(*rows)


async def a_btn(cb, bot, clone, args):
    labels = dict(BUTTON_KEYS)
    if args and args[0] == "rm" and len(args) > 1 and args[1] in labels:
        if not await save_cb(cb, clone, f"buttons.{args[1]}", None):
            return
    elif args and args[0] in labels:
        key = args[0]
        current = clone.settings.get("buttons", {}).get(key)
        lines = [header("🔘", labels[key]), "", tiny("send the button name (max 25 characters).")]
        if current:
            lines.append(tiny("a button is set: ") + html.escape(current["text"]))
        rows = [[btn("remove button", f"st:btn:rm:{key}")]] if current else []
        rows.append([btn("cancel", "st:btn")])
        return await ask(cb, bot, f"btn:name:{key}", "\n".join(lines), kb(*rows))
    text, markup = buttons_view(clone)
    await swap(cb, IMG, text, markup)


# ---- add admin ----
def admin_view(clone):
    admins = clone.settings.get("admins", [])
    perms = (
        f"{tiny('admins can use')} <code>/genlink</code> <code>/batch</code> <code>/tlink</code> <code>/del_link</code> "
        f"<code>/show_links</code> <code>/records</code> <code>/profile</code>\n"
        f"{tiny('and can edit texts and images, and view db state and bot status.')}\n"
        f"{tiny('everything else stays owner only.')}"
    )
    info = [row("admins", f"<code>{len(admins)}/{config.MAX_ADMINS}</code>")]
    info += [f"{i}. {html.escape(a['name'])} - <code>{a['id']}</code>" for i, a in enumerate(admins, 1)]
    rows = [[btn(f"remove {a['name'][:18]}", f"st:admin:rm:{a['id']}")] for a in admins]
    if len(admins) < config.MAX_ADMINS:
        rows.append([btn("add admin", "st:admin:add")])
    rows.append([btn("back", "st:home"), btn("close", "close")])
    return "\n".join([header("👮", "admins"), "", quote(perms), "", quote("\n".join(info))]), kb(*rows)


async def a_admin(cb, bot, clone, args):
    admins = list(clone.settings.get("admins", []))
    action = args[0] if args else None
    if action == "add":
        if len(admins) >= config.MAX_ADMINS:
            return await cb.answer(tiny(f"maximum {config.MAX_ADMINS} admins"), show_alert=True)
        caption = "\n".join([
            header("👮", "add admin"), "",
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


# ---- bot status ----
async def status_view(bot: Bot, clone):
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

    bot_block = quote("\n".join([
        row("bot", f"@{clone.username}"),
        row("runtime", f"{dot(running)} {tiny(clone.status)}"),
        row("uptime", f"<code>{uptime}</code>"),
        row("database", f"{dot(db_ok)} " + (tiny("connected") + f" · <code>{users:,}</code> " + tiny("users") if db_ok else tiny("not connected"))),
    ]))
    channel_lines = [f"📦 {line}" for line in storage_states] or [row("📦 storage channels", tiny("not set"))]
    channel_lines.append(f"📝 {log_state}")
    channel_block = quote("\n".join(channel_lines))
    fsub_text = tiny(f"on - {sum(fsub_ok)}/{len(fsub_ok)} channels reachable") if fsub.get("enabled") else tiny("off")
    feature_block = quote("\n".join([
        row("📢 force subscribe", fsub_text),
        row("⏳ auto delete", tiny(format_duration(auto)) if auto else tiny("off")),
        row("🔘 buttons", f"<code>{len(s.get('buttons', {}))}</code>"),
        row("👮 admins", f"<code>{len(s.get('admins', []))}</code>"),
    ]))
    stamp = row("updated", f"<code>{datetime.now(timezone.utc):%H:%M:%S} UTC</code>")
    text = "\n".join([header("📊", "bot status"), "", bot_block, "", channel_block, "", feature_block, "", stamp])
    return text, kb([btn("refresh", "st:status:r")], [btn("back", "st:home"), btn("close", "close")])


async def a_status(cb, bot, clone, args):
    text, markup = await status_view(bot, clone)
    if args and args[0] == "r":
        await edit_panel(cb, text, markup, toast="refreshed ✅")
    else:
        await swap(cb, IMG, text, markup)


ACTIONS = {
    "home": a_home,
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
    await message.answer(tiny("database connected and saved ✅"), reply_markup=back_close("st:home"))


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
    await message.answer(tiny("text updated ✅"), reply_markup=back_close("st:text"))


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
    await message.answer(tiny("image updated ✅"), reply_markup=back_close("st:image"))


async def handle_autodel(message: Message, bot: Bot, clone, session):
    seconds = parse_duration(message.text or "")
    if seconds is None:
        return await message.answer(tiny("wrong format. use something like") + " <code>1h30m56s</code> " + tiny("(no spaces)."))
    if not config.AUTO_DEL_MIN <= seconds <= config.AUTO_DEL_MAX:
        return await message.answer(tiny(f"time must be between {format_duration(config.AUTO_DEL_MIN)} and {format_duration(config.AUTO_DEL_MAX)}."))
    if not await save_msg(message, clone, "auto_del", seconds):
        return
    await sess.end(bot, message.from_user.id)
    await message.answer(tiny(f"auto delete set to {format_duration(seconds)} ✅"), reply_markup=back_close("st:autodel"))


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
            header("🔘", dict(BUTTON_KEYS)[key]), "",
            row("name", html.escape(name)), "",
            tiny("now send the link (https://... or t.me/...)."),
        ])
        return await next_step(message, bot, session, f"btn:url:{key}", caption, kb([btn("cancel", "st:btn")]), name=name)
    url = clean_url(message.text)
    if url is None:
        return await message.answer(tiny("invalid link. send a link like https://example.com or t.me/yourchannel."))
    name = session.data["name"]
    if not await save_msg(message, clone, f"buttons.{key}", {"text": name, "url": url}):
        return
    await sess.end(bot, message.from_user.id)
    await message.answer(
        tiny("button saved ✅ preview:"),
        reply_markup=kb([link_btn(name, url)], [btn("back", "st:btn"), btn("close", "close")]),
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
    await message.answer(f"{html.escape(doc['name'])} " + tiny("is now an admin ✅"), reply_markup=back_close("st:admin"))
    try:
        await bot.send_message(user_id, "👮 " + tiny("you are now an admin of this bot. send /setting to see what you can do."))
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
        back = "st:home"
    await sess.end(bot, message.from_user.id)
    await message.answer(f"{html.escape(title)}\n" + tiny("connected ✅"), reply_markup=back_close(back))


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
