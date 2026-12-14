"""service/clonemgr.py - "create my own clone" for people who already have clones.

list   every clone of the user as a button + a "+" button (create another one)
clone  tap one: pause / resume, delete  (or "fix it" when its token was changed)
fix    asks for the NEW token, encrypts + saves it and starts the clone again
"""
import logging
import re

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.types import CallbackQuery, Message
from pymongo.errors import PyMongoError

import config
from database import bot_info
from service import lifecycle, runtime
from service import session as sess
from service.session import has_session
from service.ui import btn, kb, quote, send_panel, tiny

log = logging.getLogger("clonemgr")

TOKEN_RE = re.compile(r"\d{6,12}:[\w-]{30,}")
MAX_TRIES = 3
ICONS = {"running": "🟢", "paused": "⏸", "revoked": "⚠️", "suspended": "🚫"}
STATE_NOTE = {
    "running": "running",
    "paused": "paused",
    "revoked": "needs a fix (token changed)",
    "suspended": "suspended",
}


def can_add(user_id: int, count: int) -> bool:
    return user_id == config.OWNER_ID or count < config.MAX_CLONES_PER_USER


def list_view(user_id: int, clones: list):
    rows = [btn(f"{ICONS.get(c['state'], '•')} @{c['username']}", f"cl:v:{c['bot_id']}") for c in clones]
    markup = kb(*[rows[i:i + 2] for i in range(0, len(rows), 2)], [btn("+", "cl:new")], [btn("close", "close")])
    limit = "" if user_id == config.OWNER_ID else tiny(f" you can create up to {config.MAX_CLONES_PER_USER} bots.")
    text = "\n".join([
        f"🤖 <b>{tiny('your clone bots')}</b>",
        "",
        tiny("tap a bot to pause, resume or delete it. tap + to create another one.") + limit,
    ])
    return text, markup


def detail_view(info: dict):
    state = info["state"]
    created = info["created_at"].strftime("%Y-%m-%d %H:%M UTC") if info.get("created_at") else "-"
    note = ""
    if state == "paused":
        note = tiny("nobody used it for a while, so it was paused. tap resume to start it." if info.get("paused_by") == "idle"
                    else "it is paused. tap resume to start it.")
    elif state == "revoked":
        note = tiny("its token was changed or revoked. tap fix it and send the new token.")
    elif state == "suspended":
        note = tiny("it is suspended. contact the platform owner.")
    text = "\n".join([
        f"🤖 <b>@{info['username']}</b>",
        "",
        quote("\n".join([
            f"{ICONS[state]} {tiny('state')} : {tiny(STATE_NOTE[state])}",
            f"📅 {tiny('created')} : <code>{created}</code>",
        ])),
        *(["", note] if note else []),
    ])
    bot_id = info["bot_id"]
    rows = []
    if state == "running":
        rows.append([btn("pause", f"cl:pause:{bot_id}"), btn("delete", f"cl:del:{bot_id}")])
        rows.append([btn("open bot", url=f"https://t.me/{info['username']}")])
    elif state == "paused":
        rows.append([btn("resume", f"cl:resume:{bot_id}"), btn("delete", f"cl:del:{bot_id}")])
    elif state == "revoked":
        rows.append([btn("fix it", f"cl:fix:{bot_id}"), btn("delete", f"cl:del:{bot_id}")])
    else:
        rows.append([btn("delete", f"cl:del:{bot_id}")])
    rows.append([btn("back", "cl:list"), btn("close", "close")])
    return text, kb(*rows)


async def show_list(bot: Bot, user_id: int, chat_id: int, clones: list):
    text, markup = list_view(user_id, clones)
    await send_panel(bot, chat_id, None, text, markup)


async def edit(cb: CallbackQuery, text: str, markup):
    """Edit the clicked message (a message that is gone is replaced by a new one)."""
    try:
        await cb.message.edit_text(text, reply_markup=markup)
        return
    except TelegramBadRequest as error:
        if "not modified" in str(error).lower():
            return
    except TelegramAPIError:
        pass
    await cb.message.answer(text, reply_markup=markup)


async def mine(cb: CallbackQuery, bot_id: int):
    """The clone, if it exists and belongs to the person who pressed the button."""
    try:
        info = await bot_info.get_bot(bot_id)
    except PyMongoError:
        await cb.answer(tiny("database error. please try again."), show_alert=True)
        return None
    if info is None:
        await cb.answer(tiny("this bot no longer exists."), show_alert=True)
        return None
    if info["user_id"] != cb.from_user.id:
        await cb.answer(tiny("this is not your bot."), show_alert=True)
        return None
    return info


# ───────────────────────── buttons ─────────────────────────
router = Router()
router.message.filter(F.chat.type == "private")


@router.callback_query(F.data == "cl:list")
async def on_list(cb: CallbackQuery, bot: Bot):
    await sess.end(bot, cb.from_user.id)
    try:
        clones = await bot_info.list_by_owner(cb.from_user.id)
    except PyMongoError:
        return await cb.answer(tiny("database error. please try again."), show_alert=True)
    await cb.answer()
    if not clones:
        return await edit(cb, tiny("you have no clone bots yet."), kb([btn("close", "close")]))
    await edit(cb, *list_view(cb.from_user.id, clones))


@router.callback_query(F.data.regexp(r"^cl:(v|pause|resume|del|delyes|fix):\d+$"))
async def on_clone(cb: CallbackQuery, bot: Bot):
    _, action, raw = cb.data.split(":")
    await sess.end(bot, cb.from_user.id)  # any button closes an open token question
    info = await mine(cb, int(raw))
    if info is None:
        return
    bot_id = info["bot_id"]
    try:
        if action == "v":
            await cb.answer()

        elif action == "pause":
            if info["state"] == "running":
                await lifecycle.pause(bot_id, by="user")
            await cb.answer(tiny("paused"))

        elif action == "resume":  # one tap starts the clone (a second tap does nothing)
            ok, error = await lifecycle.resume(bot_id)
            if not ok:
                return await cb.answer(tiny(error), show_alert=True)
            await cb.answer(tiny("started"))

        elif action == "del":  # ask first: this cannot be undone
            text = "\n".join([
                f"⚠ <b>{tiny('delete this bot?')}</b>",
                "",
                f"🤖 @{info['username']}",
                "",
                tiny("the bot stops and is removed from the platform. your own database is not touched."),
            ])
            await cb.answer()
            return await edit(cb, text, kb([btn("yes, delete", f"cl:delyes:{bot_id}"), btn("no", f"cl:v:{bot_id}")]))

        elif action == "delyes":
            await lifecycle.delete(bot_id)
            await cb.answer(tiny("deleted"))
            return await edit(cb, f"✅ {tiny('bot deleted')}\n\n🤖 @{info['username']}", kb([btn("my clones", "cl:list"), btn("close", "close")]))

        elif action == "fix":
            if info["state"] != "revoked":
                await cb.answer(tiny("this bot works fine. nothing to fix."), show_alert=True)
            else:
                session = sess.start(bot.id, cb.from_user.id, "clone_fix", clone_id=bot_id)
                text = "\n".join([
                    f"🔧 <b>{tiny('fix your bot')}</b>",
                    "",
                    f"🤖 @{info['username']}",
                    "",
                    tiny("1. open @BotFather and choose your bot"),
                    tiny("2. open api token and copy the new token"),
                    tiny("3. send it here"),
                    "",
                    tiny("your message is deleted right after reading. this session ends in 5 minutes."),
                ])
                await cb.answer()
                await edit(cb, text, kb([btn("cancel", "clone:cancel")]))
                session.prompt = (cb.message.chat.id, cb.message.message_id)
                return
    except PyMongoError:
        return await cb.answer(tiny("database error. please try again."), show_alert=True)
    # pause / resume / back to the clone: show it again with its new state
    fresh = await bot_info.get_bot(bot_id)
    if fresh:
        await edit(cb, *detail_view(fresh))


@router.message(has_session("clone_fix"))
async def on_fix_token(message: Message, bot: Bot, session):
    user_id, bot_id = message.from_user.id, session.data["clone_id"]
    token = (message.text or "").strip()
    try:
        await message.delete()  # never leave a token in the chat
    except TelegramAPIError:
        pass

    async def fail(text: str):
        session.data["tries"] = session.data.get("tries", 0) + 1
        if session.data["tries"] >= MAX_TRIES:
            await sess.end(bot, user_id)
            text += " - session closed, open create my own clone to try again"
        await bot.send_message(message.chat.id, tiny(text))

    info = await bot_info.get_bot(bot_id)
    if info is None or info["user_id"] != user_id:
        await sess.end(bot, user_id)
        return await bot.send_message(message.chat.id, tiny("this bot no longer exists."))
    if not TOKEN_RE.fullmatch(token):
        return await fail("that does not look like a bot token")
    temp = Bot(token)
    try:
        me = await temp.get_me()  # Telegram confirms the token
    except TelegramAPIError:
        me = None
    finally:
        await temp.session.close()
    if me is None:
        return await fail("telegram rejected this token")
    if me.id != bot_id:
        return await fail(f"this token belongs to another bot. send the new token of @{info['username']}")

    try:
        await runtime.stop_clone(bot_id)
        await bot_info.replace_token(bot_id, token, me.username)  # encrypted before it is saved
        await runtime.start_clone(await bot_info.get_bot(bot_id))
    except Exception:
        log.exception("clone %s: could not apply the new token", bot_id)
        await sess.end(bot, user_id)
        return await bot.send_message(message.chat.id, tiny("something went wrong. please try again later."))
    await sess.end(bot, user_id)  # session wiped
    text = f"✅ <b>{tiny('bot fixed')}</b>\n\n{tiny('your bot')} @{me.username} {tiny('is running again.')}"
    await send_panel(bot, message.chat.id, None, text, kb([btn("open my bot", url=f"https://t.me/{me.username}")], [btn("close", "close")]))
