"""plugin/genlink.py - /genlink: make a shareable link for ONE file (owner + admins)."""
from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message
from pymongo.errors import PyMongoError

from database import link_info
from plugin.setting import NEED_DB, channel_ok
from service import filesize
from service import session as sess
from service.access import StaffOnly
from service.session import has_session
from service.ui import btn, kb, mono, tiny


def link_url(clone, code: str) -> str:
    return f"https://t.me/{clone.username}?start={code}"


def link_markup(url: str, code: str | None = None):
    """copy + open in one row; with `code` a "customize this link" button (opens /link) and then close."""
    rows = [[btn("copy link", copy=url), btn("open link", url=url)]]
    if code:
        rows.append([btn("customize this link", f"lk:home:{code}")])
    rows.append([btn("close", "close")])
    return kb(*rows)


def link_text(title: str, url: str, extra: str = "") -> str:
    lines = [f"🔗 <b>{tiny(title)}</b>", "", mono(url), ""]
    if extra:
        lines += [tiny(extra), ""]
    lines.append(tiny("tap the link to copy it."))
    return "\n".join(lines)


def ready_error(clone):
    """A database and at least one db channel are needed before any link can be made."""
    if not clone.db.connected:
        return NEED_DB
    if not clone.settings.get("db_channels"):
        return "add a db channel in /setting first"
    return None


async def verify_source(bot: Bot, clone, message: Message):
    """Is this message forwarded from one of the saved db channels, and am I admin there?
    Returns (channel_id, message_id_in_channel, error)."""
    origin = message.forward_origin
    if origin is None or origin.type != "channel":
        return None, None, "please forward the message from your db channel (keep the forward tag)."
    channel = next((c for c in clone.settings.get("db_channels", []) if c["id"] == origin.chat.id), None)
    if channel is None:
        return None, None, "this message is not from one of your saved db channels."
    if not await channel_ok(bot, channel):
        return None, None, "i am not an admin in that db channel anymore. promote me again."
    return channel["id"], origin.message_id, None


async def cmd_genlink(message: Message, bot: Bot, clone):
    await sess.end(bot, message.from_user.id)
    error = ready_error(clone)
    if error:
        return await message.answer(tiny(error))
    session = sess.start(bot.id, message.from_user.id, "genlink")
    prompt = await message.answer(
        tiny("forward the file from your db channel now."),
        reply_markup=kb([btn("cancel", "gl:cancel")]),
    )
    sess.set_prompt(session, prompt)


async def on_file(message: Message, bot: Bot, clone, session):
    if message.text:
        return await message.answer(tiny("please forward a file, not a text message."))
    channel_id, message_id, error = await verify_source(bot, clone, message)
    if error:
        return await message.answer(tiny(error))
    try:
        code = await link_info.create(clone, "single", channel_id, message_id, size=filesize.of(message))
    except PyMongoError:
        return await message.answer(tiny("database error - check your database and try again."))
    await sess.end(bot, message.from_user.id)
    url = link_url(clone, code)
    await message.answer(link_text("your link is ready", url), reply_markup=link_markup(url, code))


async def on_cancel(cb: CallbackQuery, bot: Bot):
    await sess.end(bot, cb.from_user.id)
    await cb.answer(tiny("cancelled"))


def build_router() -> Router:
    router = Router()
    router.message.filter(F.chat.type == "private")
    staff = StaffOnly()  # owner + admins
    router.message.middleware(staff)
    router.callback_query.middleware(staff)
    router.message.register(cmd_genlink, Command("genlink"))
    router.message.register(on_file, has_session("genlink"))
    router.callback_query.register(on_cancel, F.data == "gl:cancel")
    return router
