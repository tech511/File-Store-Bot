"""plugin/setting.py - /setting for clone bots. OWNER ONLY.

Flow: /setting -> panel -> button (callback "st:<action>:<args>") -> on_callback
-> ACTIONS[action]. Buttons that need typed answers open a secure session
(service/session.py); the answer arrives in on_session_message.
"""
import asyncio
import html
import re
import time

from aiogram import BaseMiddleware, Bot, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message

import config
from database import bot_info, setting_info
from service import runtime
from service import session as sess
from service.session import has_session
from service.ui import (
    back_close,
    btn,
    dot,
    format_duration,
    kb,
    mono,
    parse_duration,
    send_panel,
    swap,
    tiny,
)

IMG = config.CLONE_SETTING_IMAGE
NEED_DB = "setup your own database first"
DB_ERROR = "database error - check your database and try again"
URI_RE = re.compile(r"mongodb(\+srv)?://\S+")

TEXT_KEYS = [("start", "start text"), ("help", "help text"), ("about", "about text"),
             ("fsub", "fsub text"), ("autodel", "auto del text")]
IMAGE_KEYS = [("start", "start image"), ("help", "help image"), ("about", "about image"),
              ("fsub", "fsub image"), ("autodel", "auto del image")]
CHANNEL_KINDS = {"db": ("db_channel", "storage channel"), "log": ("log_channel", "log channel")}

# these work without a database - everything else is locked until one is connected
OPEN_WITHOUT_DB = {"home", "dbstate", "cfgdb", "setdb", "status"}
NEEDS_SAVED_LINK = {"showdb", "deldb"}


# ───────────────────────── owner check ─────────────────────────
class OwnerOnly(BaseMiddleware):
    """Rejects everybody except the clone's owner (id comes from the registry)."""

    async def __call__(self, handler, event, data):
        if data["event_from_user"].id == data["clone"].owner_id:
            return await handler(event, data)
        text = tiny("only the bot owner can use settings")
        if isinstance(event, CallbackQuery):
            await event.answer(text, show_alert=True)
        else:
            await event.answer(text)


# ───────────────────────── small helpers ─────────────────────────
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


def pick_markup(prefix: str, keys):
    buttons = [btn(label, f"st:{prefix}:{key}") for key, label in keys]
    grid = [buttons[i:i + 2] for i in range(0, len(buttons), 2)]
    grid.append([btn("back", "st:home"), btn("close", "close")])
    return kb(*grid)


# ───────────────────────── main panel ─────────────────────────
def main_markup():
    return kb(
        [btn("db state", "st:dbstate"), btn("configure db", "st:cfgdb")],
        [btn("set text", "st:text"), btn("set image", "st:image")],
        [btn("add fsub", "st:fsub"), btn("auto del", "st:autodel")],
        [btn("db channel", "st:dbch"), btn("log channel", "st:logch")],
        [btn("bot status", "st:status")],
        [btn("close", "close")],
    )


def main_caption(clone) -> str:
    s = clone.settings
    fsub = s.get("fsub", {})
    fsub_text = tiny(f"on - {len(fsub.get('channels', []))} channels") if fsub.get("enabled") else tiny("off")
    auto = s.get("auto_del", 0)
    db_text = f"{dot(clone.db.connected)} " + tiny("connected" if clone.db.connected else "not connected")
    lines = [
        f"⚙️ <b>{tiny('clone settings')}</b>",
        "",
        row("database", db_text),
        row("storage channel", channel_name(s.get("db_channel"))),
        row("log channel", channel_name(s.get("log_channel"))),
        row("force subscribe", fsub_text),
        row("auto delete", tiny(format_duration(auto)) if auto else tiny("off")),
        "",
    ]
    if clone.db.connected:
        lines.append(tiny("tap a button to configure your bot."))
    else:
        lines.append(tiny("⚠ connect your own database first. other settings stay locked until then."))
    return "\n".join(lines)


async def cmd_setting(message: Message, bot: Bot, clone):
    await sess.end(bot, message.from_user.id)
    try:
        await message.delete()
    except TelegramAPIError:
        pass
    await send_panel(bot, message.chat.id, IMG, main_caption(clone), main_markup())


# ───────────────────────── callback router ─────────────────────────
async def on_callback(cb: CallbackQuery, bot: Bot, clone):
    parts = cb.data.split(":")
    action, args = parts[1], parts[2:]
    handler = ACTIONS.get(action)
    if handler is None:
        return await cb.answer()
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
    await swap(cb, IMG, main_caption(clone), main_markup())


async def a_dbstate(cb, bot, clone, args):
    ok = await clone.db.ping()
    lines = [f"🗄 <b>{tiny('database state')}</b>", ""]
    if ok:
        lines += [
            row("status", f"🟢 {tiny('connected')}"),
            row("database", mono(clone.db.db.name)),
            row("users", f"<code>{await clone.db.count_users()}</code>"),
        ]
    else:
        lines += [row("status", f"🔴 {tiny('not connected')}"), "", tiny("use configure db to connect your database.")]
    await swap(cb, IMG, "\n".join(lines), back_close("st:home"))


async def a_cfgdb(cb, bot, clone, args):
    caption = "\n".join(
        [
            f"🛠 <b>{tiny('configure database')}</b>",
            "",
            f"<b>{tiny('set database')}</b> - {tiny('connect your own mongodb link')}",
            f"<b>{tiny('del database')}</b> - {tiny('remove the saved link')}",
            f"<b>{tiny('show database')}</b> - {tiny('view the saved link')}",
        ]
    )
    markup = kb(
        [btn("set database", "st:setdb")],
        [btn("del database", "st:deldb"), btn("show database", "st:showdb")],
        [btn("back", "st:home"), btn("close", "close")],
    )
    await swap(cb, IMG, caption, markup)


async def a_setdb(cb, bot, clone, args):
    caption = "\n".join(
        [
            f"🔗 <b>{tiny('set database')}</b>",
            "",
            tiny("send your mongodb link (mongodb:// or mongodb+srv://)."),
            tiny("your message is deleted right after reading. this session ends in 5 minutes."),
        ]
    )
    await ask(cb, bot, "db_url", caption, kb([btn("cancel", "st:cfgdb")]))


async def a_deldb(cb, bot, clone, args):
    await runtime.disconnect_db(clone)
    await bot_info.clear_db_url(clone.bot_id)
    await swap(cb, IMG, tiny("database removed. settings are locked until you connect a database again."), back_close("st:cfgdb"))


async def a_showdb(cb, bot, clone, args):
    info = await bot_info.get_bot(clone.bot_id)
    caption = f"🔗 <b>{tiny('your database link')}</b>\n\n{mono(info['db_url'])}\n\n{tiny('tap the link to copy. keep it private.')}"
    await swap(cb, None, caption, back_close("st:cfgdb"))


async def a_text(cb, bot, clone, args):
    if not args:
        caption = f"📝 <b>{tiny('set text')}</b>\n\n" + tiny(
            "pick a text to change. without a custom text the default is used. "
            "tiny text, bold, italic and quote formatting are kept."
        )
        return await swap(cb, IMG, caption, pick_markup("text", TEXT_KEYS))
    key = args[0]
    label = dict(TEXT_KEYS).get(key)
    if not label:
        return
    custom = clone.settings.get("texts", {}).get(key)
    lines = [f"📝 <b>{tiny(label)}</b>", "", tiny("send the new text now.")]
    if key == "autodel":
        lines.append(tiny("your text must contain [time]. it is replaced by the delete time. example: files are deleted in [time]"))
    lines.append(tiny(f"max {config.MAX_TEXT_LENGTH} characters. " + ("a custom text is set." if custom else "using the default text.")))
    rows = [[btn("reset to default", f"st:reset:text:{key}")]] if custom else []
    rows.append([btn("cancel", "st:text")])
    await ask(cb, bot, f"text:{key}", "\n".join(lines), kb(*rows))


async def a_image(cb, bot, clone, args):
    if not args:
        caption = f"🖼 <b>{tiny('set image')}</b>\n\n" + tiny("pick an image to change. without a custom image the default is used.")
        return await swap(cb, IMG, caption, pick_markup("image", IMAGE_KEYS))
    key = args[0]
    label = dict(IMAGE_KEYS).get(key)
    if not label:
        return
    custom = clone.settings.get("images", {}).get(key)
    lines = [
        f"🖼 <b>{tiny(label)}</b>",
        "",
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


def fsub_view(clone):
    fsub = clone.settings.get("fsub", {})
    channels, enabled = fsub.get("channels", []), fsub.get("enabled", False)
    lines = [
        f"📢 <b>{tiny('force subscribe')}</b>",
        "",
        row("status", f"{dot(enabled)} " + tiny("enabled" if enabled else "disabled")),
        row("channels", f"<code>{len(channels)}/{config.MAX_FSUB}</code>"),
    ]
    lines += [f"{i}. {html.escape(ch['title'])}" for i, ch in enumerate(channels, 1)]
    rows = [[btn(f"remove {ch['title'][:18]}", f"st:fsub:rm:{ch['id']}")] for ch in channels]
    if len(channels) < config.MAX_FSUB:
        rows.append([btn("add channel", "st:fsub:add")])
    rows.append([btn("disable" if enabled else "enable", "st:fsub:toggle")])
    rows.append([btn("back", "st:home"), btn("close", "close")])
    return "\n".join(lines), kb(*rows)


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
    caption, markup = fsub_view(clone)
    await swap(cb, IMG, caption, markup)


PRESETS = [[30, 60, 300], [600, 1800, 3600], [21600, 43200, 86400]]


async def a_autodel(cb, bot, clone, args):
    current = clone.settings.get("auto_del", 0)
    if args and args[0] == "custom":
        caption = "\n".join(
            [
                f"⏳ <b>{tiny('custom time')}</b>",
                "",
                tiny("send the time in this format, no spaces:"),
                "<code>1h30m56s</code>",
                tiny(f"minimum {format_duration(config.AUTO_DEL_MIN)}, maximum {format_duration(config.AUTO_DEL_MAX)}."),
            ]
        )
        return await ask(cb, bot, "autodel", caption, kb([btn("cancel", "st:autodel")]))
    if args:
        current = int(args[0])
        if not await save_cb(cb, clone, "auto_del", current):
            return
    rows = [[btn(("✓ " if current == s else "") + format_duration(s), f"st:autodel:{s}") for s in line] for line in PRESETS]
    rows.append([btn("custom time", "st:autodel:custom"), btn(("✓ " if not current else "") + "off", "st:autodel:0")])
    rows.append([btn("back", "st:home"), btn("close", "close")])
    caption = "\n".join(
        [
            f"⏳ <b>{tiny('auto delete')}</b>",
            "",
            tiny("choose when the bot deletes the files it sends."),
            row("current", tiny(format_duration(current)) if current else tiny("off")),
        ]
    )
    await swap(cb, IMG, caption, kb(*rows))


def channel_prompt(label: str, current, kind: str) -> str:
    lines = [f"📡 <b>{tiny('set ' + label)}</b>"]
    if kind != "fsub":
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


async def a_channel(cb, bot, clone, args, kind):
    key, label = CHANNEL_KINDS[kind]
    if args and args[0] == "rm":
        if await save_cb(cb, clone, key, None):
            await swap(cb, IMG, main_caption(clone), main_markup())
        return
    current = clone.settings.get(key)
    rows = [[btn("remove channel", f"st:{kind}ch:rm")]] if current else []
    rows.append([btn("cancel", "st:home")])
    await ask(cb, bot, f"chan:{kind}", channel_prompt(label, current, kind), kb(*rows))


async def a_status(cb, bot, clone, args):
    s = clone.settings
    db_ok = await clone.db.ping()
    fsub = s.get("fsub", {})
    storage, log_ch, fsub_ok = await asyncio.gather(
        channel_state(bot, s.get("db_channel")),
        channel_state(bot, s.get("log_channel")),
        asyncio.gather(*(channel_ok(bot, c) for c in fsub.get("channels", []))),
    )
    running = clone.task is not None and not clone.task.done()
    uptime = format_duration(int(time.time() - clone.started_at))
    if fsub.get("enabled"):
        fsub_text = tiny(f"on - {sum(fsub_ok)}/{len(fsub_ok)} channels reachable")
    else:
        fsub_text = tiny("off")
    auto = s.get("auto_del", 0)
    lines = [
        f"📊 <b>{tiny('bot status')}</b>",
        "",
        row("bot", f"@{clone.username}"),
        row("runtime", f"{dot(running)} {tiny(clone.status)} - {tiny('up ' + uptime)}"),
        row("database", f"{dot(db_ok)} " + (tiny("connected") + f" - <code>{await clone.db.count_users()}</code> " + tiny("users") if db_ok else tiny("not connected"))),
        row("storage channel", storage),
        row("log channel", log_ch),
        row("force subscribe", fsub_text),
        row("auto delete", tiny(format_duration(auto)) if auto else tiny("off")),
    ]
    await swap(cb, IMG, "\n".join(lines), back_close("st:home"))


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
    "dbch": lambda cb, bot, clone, args: a_channel(cb, bot, clone, args, "db"),
    "logch": lambda cb, bot, clone, args: a_channel(cb, bot, clone, args, "log"),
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
    if kind in CHANNEL_KINDS and chat.type != "channel":
        return "this must be a channel.", None
    if chat.type not in ("channel", "supergroup"):
        return "this must be a channel or supergroup.", None
    try:
        member = await bot.get_chat_member(chat.id, bot.id)
    except TelegramAPIError:
        return "i am not a member there. add me as admin first.", None
    if member.status != "administrator":
        return "i am not an admin there. promote me first.", None
    if kind in CHANNEL_KINDS and not getattr(member, "can_post_messages", False):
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
    title = html.escape(chat.title or str(chat.id))

    if kind == "fsub":
        channels = list(clone.settings.get("fsub", {}).get("channels", []))
        if any(c["id"] == chat.id for c in channels):
            return await message.answer(tiny("this channel is already added."))
        if len(channels) >= config.MAX_FSUB:
            return await message.answer(tiny(f"maximum {config.MAX_FSUB} channels."))
        channels.append({"id": chat.id, "title": chat.title or str(chat.id), "link": link})
        if not await save_msg(message, clone, "fsub.channels", channels):
            return
        back = "st:fsub"
    else:
        key, label = CHANNEL_KINDS[kind]
        if not await save_msg(message, clone, key, {"id": chat.id, "title": chat.title or str(chat.id)}):
            return
        back = "st:home"
    await sess.end(bot, message.from_user.id)
    await message.answer(f"{title}\n" + tiny("connected ✅"), reply_markup=back_close(back))


async def on_session_message(message: Message, bot: Bot, clone, session):
    kind = session.kind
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


def build_router() -> Router:
    """A new router per clone (aiogram routers can only have one parent)."""
    router = Router()
    router.message.filter(F.chat.type == "private")
    owner = OwnerOnly()
    router.message.middleware(owner)
    router.callback_query.middleware(owner)
    router.message.register(cmd_setting, Command("setting"))
    router.message.register(on_session_message, has_session(""))
    router.callback_query.register(on_callback, F.data.startswith("st:"))
    return router
