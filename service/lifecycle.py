"""service/lifecycle.py - what happens to a clone during its life (MAIN bot side).

  token revoked/changed -> the owner gets a message with "fix it" / "delete"
  nobody used it for IDLE_DAYS -> paused automatically, the owner gets a "resume" button
  pause / resume / delete   -> buttons in "create my own clone"
  owner banned / unbanned   -> all his clones are suspended / started again

Background jobs (started by main.py):
  maintenance_loop  every 5 minutes: heartbeat + pause clones nobody uses
  watchdog_loop     every 2 minutes: asks Telegram if each running clone's token still works
"""
import asyncio
import logging
import time
from datetime import datetime, timezone

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramUnauthorizedError
from pymongo.errors import PyMongoError

import config
from database import bot_info
from service import runtime
from service.ui import btn, kb, quote, tiny

log = logging.getLogger("lifecycle")

main_bot: Bot | None = None
MAINTENANCE_EVERY = 300
WATCHDOG_EVERY = 120
OFFLINE_GAP = 600       # the platform was offline longer than this: that time is not "unused" time
_HANDLING: set = set()  # clones whose revoked token is being handled right now
_TASKS: set = set()


def bind(bot: Bot):
    """main.py gives us the main bot (the one that talks to clone owners)."""
    global main_bot
    main_bot = bot


def spawn(coro):
    """Run a job in the background and keep a reference so it is not garbage collected."""
    task = asyncio.create_task(coro)
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)
    return task


async def dm(user_id: int, text: str, markup=None):
    """A message from the main bot. A user who blocked the bot simply cannot be reached."""
    if main_bot is None:
        return False
    try:
        await main_bot.send_message(user_id, text, reply_markup=markup)
        return True
    except TelegramAPIError:
        return False


# ───────────────────────── token revoked ─────────────────────────
def revoked_text(username: str) -> str:
    return "\n".join([
        f"⚠️ <b>{tiny('your bot needs a fix')}</b>",
        "",
        quote(f"🤖 @{username}\n{tiny('its token was changed or revoked, so the bot stopped working.')}"),
        "",
        tiny("tap fix it and send the new token, or delete the bot."),
    ])


def revoked_markup(bot_id: int):
    return kb([btn("fix it", f"cl:fix:{bot_id}"), btn("delete", f"cl:del:{bot_id}")])


async def revoked(bot_id: int):
    """The token of a clone does not work anymore: stop it and tell its owner (once)."""
    if bot_id in _HANDLING:
        return
    _HANDLING.add(bot_id)
    try:
        info = await bot_info.get_bot(bot_id)
        if info is None or info["state"] == "revoked":
            return
        await runtime.stop_clone(bot_id)
        await bot_info.set_state(bot_id, "revoked")
        await dm(info["user_id"], revoked_text(info["username"]), revoked_markup(bot_id))
    except PyMongoError:
        log.exception("clone %s: could not save the revoked state", bot_id)
    finally:
        _HANDLING.discard(bot_id)


# ───────────────────────── pause / resume / delete ─────────────────────────
async def pause(bot_id: int, by: str = "user"):
    """by = "user" (button) or "idle" (nobody used it). The polling stops, the data stays."""
    await runtime.stop_clone(bot_id)
    await bot_info.set_state(bot_id, "paused", paused_by=by)


async def resume(bot_id: int):
    """Starts a paused clone again. Returns (ok, error text)."""
    info = await bot_info.get_bot(bot_id)
    if info is None:
        return False, "this bot no longer exists."
    if info["state"] == "revoked":
        return False, "its token was changed. tap fix it first."
    if info["state"] == "suspended":
        return False, "this bot is suspended."
    if bot_id in runtime.RUNNING:  # a second tap does nothing
        return True, ""
    await bot_info.set_state(bot_id, "running")
    await runtime.start_clone(await bot_info.get_bot(bot_id))
    return True, ""


async def delete(bot_id: int):
    """Stops the clone and removes it from the platform. The owner's own database is never touched."""
    await runtime.stop_clone(bot_id)
    return await bot_info.delete_bot(bot_id)


# ───────────────────────── owner banned / unbanned ─────────────────────────
async def suspend_owner(user_id: int) -> list:
    """The user was banned: stop every running clone of his. Returns the usernames."""
    names = {c["bot_id"]: c["username"] for c in await bot_info.list_by_owner(user_id)}
    ids = await bot_info.suspend_owner(user_id)
    for bot_id in ids:
        await runtime.stop_clone(bot_id)
    return [names.get(i, str(i)) for i in ids]


async def unsuspend_owner(user_id: int) -> list:
    """The user was unbanned: start his suspended clones again. Returns the usernames."""
    started = []
    for info in await bot_info.unsuspend_owner(user_id):
        try:
            await runtime.start_clone(info)
            started.append(info["username"])
        except Exception:
            log.exception("clone %s: could not start after unban", info["bot_id"])
    return started


# ───────────────────────── background jobs ─────────────────────────
async def compensate_downtime():
    """Called before the clones are restored: time the platform was offline is not counted as "unused"."""
    try:
        beat = await bot_info.get_heartbeat()
        if beat is not None:
            gap = (datetime.now(timezone.utc) - beat).total_seconds()
            if gap > OFFLINE_GAP:
                await bot_info.shift_last_active(gap)
                log.info("platform was offline for %.0f s: idle clocks moved forward", gap)
        await bot_info.set_heartbeat()
    except PyMongoError:
        log.warning("could not read / write the heartbeat")


async def pause_idle():
    """Pauses every running clone nobody has used for IDLE_DAYS and tells the owner."""
    limit = config.IDLE_DAYS * 86400
    now = time.time()
    for ctx in list(runtime.RUNNING.values()):
        if now - ctx.last_active <= limit:
            continue
        try:
            await pause(ctx.bot_id, by="idle")
        except PyMongoError:
            log.exception("clone %s: could not pause", ctx.bot_id)
            continue
        text = "\n".join([
            f"⏸ <b>{tiny('your bot was paused')}</b>",
            "",
            quote(f"🤖 @{ctx.username}\n{tiny(f'nobody used it for {config.IDLE_DAYS} days, so i stopped it to save resources.')}"),
            "",
            tiny("tap resume to start it again."),
        ])
        await dm(ctx.owner_id, text, kb([btn("resume", f"cl:resume:{ctx.bot_id}")]))


async def maintenance_loop():
    while True:
        await asyncio.sleep(MAINTENANCE_EVERY)
        try:
            await bot_info.set_heartbeat()
            await pause_idle()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("maintenance failed")


async def watchdog_pass():
    """One round: every running clone must still be able to call getMe."""
    for ctx in list(runtime.RUNNING.values()):
        if ctx.status == "token revoked":
            continue
        try:
            await ctx.bot.get_me()
        except TelegramUnauthorizedError:
            spawn(revoked(ctx.bot_id))
        except Exception:
            pass  # network trouble is not a revoked token
        await asyncio.sleep(0.2)  # spread the calls out


async def watchdog_loop():
    while True:
        await asyncio.sleep(WATCHDOG_EVERY)
        try:
            await watchdog_pass()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("watchdog failed")


def start_background() -> list:
    return [asyncio.create_task(maintenance_loop()), asyncio.create_task(watchdog_loop())]
