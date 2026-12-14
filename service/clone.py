"""service/clone.py - one job: create a clone bot from a BotFather token."""
import logging
import re

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import CommandStart
from aiogram.types import CallbackQuery, Message
from pymongo.errors import PyMongoError

import config
from database import bot_info
from handler.start import CB_CREATE, remember
from service import clonemgr, runtime
from service import session as sess
from service.session import has_session
from service.ui import btn, kb, send_panel, tiny

log = logging.getLogger("clone")

router = Router()
router.message.filter(F.chat.type == "private")

TOKEN_RE = clonemgr.TOKEN_RE
MAX_TRIES = 3


async def begin(bot: Bot, user_id: int, chat_id: int):
    """"Create my own clone": a user who already has clones sees them as buttons (+ to add one more),
    a new user goes straight to the token question."""
    try:
        clones = await bot_info.list_by_owner(user_id)
    except PyMongoError:
        await bot.send_message(chat_id, tiny("database error. please try again later."))
        return
    if clones:
        await clonemgr.show_list(bot, user_id, chat_id, clones)
        return
    await ask_token(bot, user_id, chat_id)


async def ask_token(bot: Bot, user_id: int, chat_id: int):
    """Check limits, open a secure session and ask for the token."""
    try:
        mine = await bot_info.count_by_owner(user_id)
        total = await bot_info.count()
    except PyMongoError:
        await bot.send_message(chat_id, tiny("database error. please try again later."))
        return
    if not clonemgr.can_add(user_id, mine):
        await bot.send_message(chat_id, tiny(f"you can create up to {config.MAX_CLONES_PER_USER} bots."))
        return
    if total >= config.MAX_CLONES:
        await bot.send_message(chat_id, tiny("the clone limit is reached. please try again later."))
        return
    await sess.end(bot, user_id)
    session = sess.start(bot.id, user_id, "clone_token")
    text = "\n".join(
        [
            f"🤖 <b>{tiny('create your clone')}</b>",
            "",
            tiny("1. open @BotFather"),
            f"{tiny('2. send')} <code>/newbot</code> {tiny('and follow the steps')}",
            tiny("3. copy the api token and send it here"),
            "",
            tiny("your message is deleted right after reading. this session ends in 5 minutes."),
        ]
    )
    msg = await send_panel(bot, chat_id, None, text, kb([btn("cancel", "clone:cancel")]))
    sess.set_prompt(session, msg)


async def _validate(main_bot: Bot, token: str):
    """Returns (bot_info_from_telegram, error_text)."""
    if not TOKEN_RE.fullmatch(token):
        return None, "that does not look like a bot token"
    temp = Bot(token)
    try:
        me = await temp.get_me()  # Telegram's getMe confirms the token
    except TelegramAPIError:
        return None, "telegram rejected this token"
    finally:
        await temp.session.close()
    if me.id == main_bot.id:
        return None, "this is the main bot token"
    if await bot_info.get_bot(me.id):
        return None, "this bot is already registered"
    return me, None


@router.callback_query(F.data == CB_CREATE)
async def on_create(cb: CallbackQuery, bot: Bot):
    await cb.answer()
    try:
        await cb.message.delete()
    except TelegramAPIError:
        pass
    await begin(bot, cb.from_user.id, cb.message.chat.id)


@router.callback_query(F.data == "cl:new")  # the "+" button
async def on_new(cb: CallbackQuery, bot: Bot):
    try:
        allowed = clonemgr.can_add(cb.from_user.id, await bot_info.count_by_owner(cb.from_user.id))
    except PyMongoError:
        return await cb.answer(tiny("database error. please try again later."), show_alert=True)
    if not allowed:
        return await cb.answer(tiny(f"you can create up to {config.MAX_CLONES_PER_USER} bots."), show_alert=True)
    await cb.answer()
    try:
        await cb.message.delete()
    except TelegramAPIError:
        pass
    await ask_token(bot, cb.from_user.id, cb.message.chat.id)


# clone bots send users here: t.me/<main_bot>?start=clone
@router.message(CommandStart(magic=F.args == config.CLONE_PAYLOAD))
async def on_deeplink(message: Message, bot: Bot):
    await remember(bot, message.from_user)  # this user never pressed /start of the main bot
    await begin(bot, message.from_user.id, message.chat.id)


@router.callback_query(F.data == "clone:cancel")
async def on_cancel(cb: CallbackQuery, bot: Bot):
    await sess.end(bot, cb.from_user.id)
    await cb.answer(tiny("cancelled"))


@router.message(has_session("clone_token"))
async def on_token(message: Message, bot: Bot, session):
    user_id = message.from_user.id
    token = (message.text or "").strip()
    try:
        await message.delete()  # never leave a token in the chat
    except TelegramAPIError:
        pass

    me, error = await _validate(bot, token)
    if error:
        session.data["tries"] = session.data.get("tries", 0) + 1
        if session.data["tries"] >= MAX_TRIES:
            await sess.end(bot, user_id)
            error += " - session closed, tap create my own clone to try again"
        await bot.send_message(message.chat.id, tiny(error))
        return

    try:
        await bot_info.save_bot(me.id, user_id, token, me.username)
        await runtime.start_clone(await bot_info.get_bot(me.id))
    except Exception:
        log.exception("clone creation failed")
        await sess.end(bot, user_id)
        await bot.send_message(message.chat.id, tiny("something went wrong. please try again later."))
        return

    await sess.end(bot, user_id)  # session wiped
    text = "\n".join(
        [
            f"✅ <b>{tiny('clone created')}</b>",
            "",
            f"{tiny('your bot')} @{me.username} {tiny('is running.')}",
            "",
            f"{tiny('1. open your bot and send')} <code>/setting</code>",
            tiny("2. connect your own mongodb database first"),
            tiny("3. set your channels and customize the bot"),
        ]
    )
    await send_panel(
        bot,
        message.chat.id,
        None,
        text,
        kb([btn("open my bot", url=f"https://t.me/{me.username}")], [btn("close", "close")]),
    )
