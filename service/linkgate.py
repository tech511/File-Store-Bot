"""service/linkgate.py - the password door of protected links (also used by /link and /del_link).

A user who opens a protected link is asked for the password in a private session.
Too many wrong tries lock that person out of that link for a while.
"""
import logging
import time

from aiogram import Bot, F, Router
from aiogram.types import CallbackQuery, Message
from pymongo.errors import PyMongoError

from database import special_links
from service import session as sess
from service.session import has_session
from service.ui import btn, kb, quote, tiny

log = logging.getLogger("linkgate")

MAX_TRIES = 5
LOCK_SECONDS = 600
_FAILS: dict = {}  # (bot id, user id, link id) -> [wrong tries, locked until]


def locked_for(bot_id: int, user_id: int, lid: str) -> int:
    """Seconds this person must still wait (0 = may try)."""
    entry = _FAILS.get((bot_id, user_id, lid))
    if not entry:
        return 0
    wait = int(entry[1] - time.time())
    if wait <= 0 and entry[1]:
        _FAILS.pop((bot_id, user_id, lid), None)
        return 0
    return max(0, wait)


async def check(bot_id: int, user_id: int, doc: dict, text: str):
    """Returns ("ok", 0) / ("wrong", tries left) / ("locked", seconds to wait)."""
    lid = doc["_id"]
    wait = locked_for(bot_id, user_id, lid)
    if wait:
        return "locked", wait
    if await special_links.verify_password(doc, text):
        _FAILS.pop((bot_id, user_id, lid), None)
        return "ok", 0
    if len(_FAILS) > 5000:
        _FAILS.clear()
    entry = _FAILS.setdefault((bot_id, user_id, lid), [0, 0.0])
    entry[0] += 1
    if entry[0] >= MAX_TRIES:
        entry[0], entry[1] = 0, time.time() + LOCK_SECONDS
        return "locked", LOCK_SECONDS
    return "wrong", MAX_TRIES - entry[0]


def answer_text(state: str, info: int) -> str:
    if state == "locked":
        return tiny(f"too many wrong tries. try again in {max(1, info // 60)} minutes.")
    return tiny(f"wrong password. {info} tries left.")


async def ask_password(bot: Bot, clone, chat_id: int, user_id: int, code: str, retry: str | None):
    """Opens the private password session for a protected link."""
    doc, _ = await special_links.resolve(clone, code)
    if doc is not None:
        wait = locked_for(bot.id, user_id, doc["_id"])
        if wait:
            await bot.send_message(chat_id, tiny(f"too many wrong tries. try again in {max(1, wait // 60)} minutes."))
            return
    await sess.end(bot, user_id)
    session = sess.start(bot.id, user_id, "linkpw", code=code, retry=retry)
    text = f"🔒 <b>{tiny('password protected')}</b>\n\n" + quote(tiny("send the password to get the files."))
    prompt = await bot.send_message(chat_id, text, reply_markup=kb([btn("cancel", "lp:cancel")]))
    sess.set_prompt(session, prompt)


async def on_password(message: Message, bot: Bot, clone, session):
    from service import delivery  # imported here: delivery imports this module too

    user_id = message.from_user.id
    try:
        await message.delete()  # the password must not stay in the chat
    except Exception:
        pass
    try:
        doc, _ = await special_links.resolve(clone, session.data["code"])
    except PyMongoError:
        return await bot.send_message(message.chat.id, tiny("something went wrong. please try again."))
    if doc is None or not special_links.is_protected(doc):
        await sess.end(bot, user_id)  # the link changed while the person was typing: open it again
        return await delivery.deliver(bot, clone, message.chat.id, user_id, session.data["code"], retry=session.data.get("retry"))
    state, info = await check(bot.id, user_id, doc, (message.text or "").strip())
    if state != "ok":
        return await bot.send_message(message.chat.id, answer_text(state, info))
    code, retry = session.data["code"], session.data.get("retry")
    await sess.end(bot, user_id)
    await delivery.deliver(bot, clone, message.chat.id, user_id, code, retry=retry, authorized=True)


async def on_cancel(cb: CallbackQuery, bot: Bot):
    await sess.end(bot, cb.from_user.id)
    await cb.answer(tiny("cancelled"))


def build_router() -> Router:
    router = Router()
    router.message.filter(F.chat.type == "private")
    router.message.register(on_password, has_session("linkpw"))
    router.callback_query.register(on_cancel, F.data == "lp:cancel")
    return router
