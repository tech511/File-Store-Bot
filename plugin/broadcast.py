"""plugin/broadcast.py - /broadcast: send a post to every user (OWNER ONLY).

Reply to the post with /broadcast. The post is COPIED (no forward tag) and
keeps its link buttons. Banned users receive it too. A progress bar updates
every few seconds and a final report is shown at the end.
"""
import asyncio
import html
import logging
import time
from dataclasses import dataclass, field

from aiogram import Bot, F, Router
from aiogram.exceptions import (
    TelegramAPIError,
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramRetryAfter,
)
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from pymongo.errors import PyMongoError

import config
from database import clone_ban_user
from plugin.setting import DB_ERROR, NEED_DB, header, row
from service import session as sess
from service.access import OwnerOnly
from service.ui import bar, btn, format_duration, kb, quote, tiny

log = logging.getLogger("broadcast")

RUNNING: dict[int, "Stats"] = {}  # bot id -> live numbers (one broadcast per clone)


@dataclass
class Stats:
    total: int
    done: int = 0
    ok: int = 0
    blocked: int = 0
    failed: int = 0
    stop: bool = False
    error: bool = False
    started: float = field(default_factory=time.monotonic)


def safe_markup(markup):
    """Keep ONLY url buttons. Buttons from other bots (callbacks) could trigger our own handlers."""
    if markup is None:
        return None
    rows = []
    for buttons in markup.inline_keyboard:
        kept = [InlineKeyboardButton(text=b.text, url=b.url) for b in buttons if b.url]
        if kept:
            rows.append(kept)
    return InlineKeyboardMarkup(inline_keyboard=rows) if rows else None


async def count_recipients(clone) -> int:
    premium = await clone.db.db[config.PREMIUM_USERS_COLLECTION].count_documents({})  # ended ones are users too
    return await clone.db.count_users() + premium + await clone_ban_user.count(clone.db)


async def recipient_ids(clone):
    """Users + premium users + banned users, streamed from the database (never all in memory)."""
    for name in (config.CLONE_USERS_COLLECTION, config.PREMIUM_USERS_COLLECTION, config.BAN_USERS_COLLECTION):
        async for doc in clone.db.db[name].find({}, {"_id": 1}):
            yield doc["_id"]


async def copy_to(bot: Bot, user_id: int, from_chat: int, message_id: int, markup) -> str:
    """Returns "ok", "blocked" or "failed". Never raises."""
    for _ in range(3):
        try:
            await bot.copy_message(chat_id=user_id, from_chat_id=from_chat, message_id=message_id, reply_markup=markup)
            return "ok"
        except TelegramRetryAfter as error:
            await asyncio.sleep(error.retry_after + 1)
        except TelegramForbiddenError:
            return "blocked"  # blocked the bot / deactivated
        except TelegramBadRequest:
            return "failed"  # chat not found, message can't be copied...
        except TelegramAPIError:
            await asyncio.sleep(1)  # network hiccup: try again
        except Exception:
            log.exception("unexpected error while broadcasting")
            return "failed"
    return "failed"


async def send_all(bot: Bot, clone, stats: Stats, from_chat: int, message_id: int, markup):
    async def flush(batch):
        started = time.monotonic()
        results = await asyncio.gather(*(copy_to(bot, uid, from_chat, message_id, markup) for uid in batch))
        for result in results:
            stats.done += 1
            if result == "ok":
                stats.ok += 1
            elif result == "blocked":
                stats.blocked += 1
            else:
                stats.failed += 1
        await asyncio.sleep(max(0.0, 1.0 - (time.monotonic() - started)))  # stay under Telegram's limit

    batch = []
    async for user_id in recipient_ids(clone):
        if stats.stop:
            return
        batch.append(user_id)
        if len(batch) >= config.BROADCAST_PER_SECOND:
            await flush(batch)
            batch = []
    if batch and not stats.stop:
        await flush(batch)


def report(stats: Stats, final: bool) -> str:
    percent = stats.done * 100 / stats.total if stats.total else 100
    if not final:
        title = "broadcasting..."
    elif stats.error:
        title = "broadcast stopped (error)"
    elif stats.stop:
        title = "broadcast stopped"
    else:
        title = "broadcast complete"
    lines = [
        f"<code>{bar(percent)}</code> <b>{percent:.0f}%</b>",
        row("👥 users", f"<code>{stats.done}/{stats.total}</code>"),
        row("✅ received", f"<code>{stats.ok}</code>"),
        row("❌ not received", f"<code>{stats.blocked + stats.failed}</code>"),
        f"      {tiny('blocked / left')} : <code>{stats.blocked}</code>",
        f"      {tiny('failed')} : <code>{stats.failed}</code>",
        row("⏱ time", f"<code>{format_duration(int(time.monotonic() - stats.started))}</code>"),
    ]
    return "\n".join([header("📣", title), "", quote("\n".join(lines))])


async def show(message: Message, stats: Stats, final: bool):
    markup = kb([btn("close", "close")]) if final else kb([btn("stop broadcast", "bc:stop")])
    try:
        await message.edit_text(report(stats, final), reply_markup=markup)
    except TelegramAPIError:
        pass  # unchanged text / flood limit: the next refresh will catch up


async def cmd_broadcast(message: Message, bot: Bot, clone):
    await sess.end(bot, message.from_user.id)
    if not clone.db.connected:
        return await message.answer(tiny(NEED_DB))
    source = message.reply_to_message
    if source is None:
        return await message.answer(tiny("reply to the post you want to send with") + " <code>/broadcast</code>")
    if clone.bot_id in RUNNING:
        return await message.answer(tiny("a broadcast is already running. wait for it or stop it first."))
    try:
        total = await count_recipients(clone)
    except PyMongoError:
        return await message.answer(tiny(DB_ERROR))
    if total == 0:
        return await message.answer(tiny("there are no users yet."))

    session = sess.start(
        bot.id, message.from_user.id, "bc:confirm",
        chat=message.chat.id, mid=source.message_id, markup=safe_markup(source.reply_markup), total=total,
    )
    text = "\n".join([
        header("📣", "broadcast"), "",
        quote(row("recipients", f"<code>{total}</code>") + "\n" + tiny("all users, including premium and banned users.")),
        "",
        tiny("the replied post is copied without a forward tag. link buttons are kept."),
        tiny("send it now?"),
    ])
    prompt = await message.answer(text, reply_markup=kb([btn("start broadcast", "bc:go"), btn("cancel", "bc:no")]))
    sess.set_prompt(session, prompt)


async def on_go(cb: CallbackQuery, bot: Bot, clone):
    session = sess.get(bot.id, cb.from_user.id)
    if session is None or session.kind != "bc:confirm":
        return await cb.answer(tiny("this request expired. send /broadcast again."), show_alert=True)
    if clone.bot_id in RUNNING:
        return await cb.answer(tiny("a broadcast is already running."), show_alert=True)
    data = session.data
    stats = Stats(total=data["total"])
    RUNNING[clone.bot_id] = stats
    session.prompt = None  # keep this message: it becomes the progress panel
    await sess.end(bot, cb.from_user.id)
    await cb.answer()
    await show(cb.message, stats, final=False)

    sender = asyncio.create_task(send_all(bot, clone, stats, data["chat"], data["mid"], data["markup"]))
    try:
        while not sender.done():
            await asyncio.wait({sender}, timeout=config.BROADCAST_REFRESH)
            if not sender.done():
                await show(cb.message, stats, final=False)
        await sender
    except asyncio.CancelledError:  # the bot is shutting down
        sender.cancel()
        raise
    except Exception:
        log.exception("clone %s: broadcast failed", clone.bot_id)
        stats.error = True
    finally:
        RUNNING.pop(clone.bot_id, None)
    await show(cb.message, stats, final=True)


async def on_stop(cb: CallbackQuery, clone):
    stats = RUNNING.get(clone.bot_id)
    if stats is None:
        return await cb.answer(tiny("nothing is running."), show_alert=True)
    stats.stop = True
    await cb.answer(tiny("stopping..."))


async def on_no(cb: CallbackQuery, bot: Bot):
    await sess.end(bot, cb.from_user.id)
    await cb.answer(tiny("cancelled"))


def build_router() -> Router:
    router = Router()
    router.message.filter(F.chat.type == "private")
    owner = OwnerOnly()  # admins get an error message
    owner.text = "only the bot owner can use /broadcast"
    router.message.middleware(owner)
    router.callback_query.middleware(owner)
    router.message.register(cmd_broadcast, Command("broadcast"))
    router.callback_query.register(on_go, F.data == "bc:go")
    router.callback_query.register(on_stop, F.data == "bc:stop")
    router.callback_query.register(on_no, F.data == "bc:no")
    return router
