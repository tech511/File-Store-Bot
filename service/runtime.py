"""service/runtime.py - starts, stops and restores clone bots inside this process.

Every clone gets: its own Bot, its own Dispatcher, its own database
connection and its own polling task. A crash in one task never touches
the others.
"""
import asyncio
import logging
import time
from dataclasses import dataclass, field

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramUnauthorizedError

from database import bot_info, setting_info
from database.db import CloneDB

log = logging.getLogger("runtime")


@dataclass(eq=False)
class CloneContext:
    """Everything one clone needs. Handlers receive it as the `clone` argument."""

    bot: Bot
    bot_id: int
    username: str
    owner_id: int
    db: CloneDB = field(default_factory=CloneDB)
    settings: dict = field(default_factory=dict)
    dp: Dispatcher | None = None
    task: asyncio.Task | None = None
    status: str = "starting"
    started_at: float = field(default_factory=time.time)


RUNNING: dict[int, CloneContext] = {}


async def connect_db(ctx: CloneContext, url: str):
    """Connect a clone to its owner's database. Returns (ok, reason)."""
    new = CloneDB()
    ok, reason = await new.connect(url)
    if not ok:
        return False, reason
    try:
        settings = await setting_info.load(new, ctx.owner_id, ctx.bot_id)
    except Exception:
        await new.disconnect()
        return False, "database error"
    if settings is None:
        await new.disconnect()
        return False, "this database belongs to another owner"
    old = ctx.db
    ctx.db, ctx.settings = new, settings
    await old.disconnect()
    return True, "connected"


async def disconnect_db(ctx: CloneContext):
    old = ctx.db
    ctx.db, ctx.settings = CloneDB(), {}
    await old.disconnect()


async def _run(ctx: CloneContext, db_url: str | None):
    try:
        if db_url:
            ok, reason = await connect_db(ctx, db_url)
            if not ok:
                log.warning("clone %s: saved database not connected (%s)", ctx.bot_id, reason)
        delay = 5
        while True:
            try:
                ctx.status = "running"
                await ctx.dp.start_polling(ctx.bot, handle_signals=False, close_bot_session=False)
                break  # stopped on purpose
            except asyncio.CancelledError:
                raise
            except TelegramUnauthorizedError:
                ctx.status = "token revoked"
                await bot_info.set_active(ctx.bot_id, False)
                log.warning("clone %s: token revoked, disabled", ctx.bot_id)
                break
            except Exception:
                ctx.status = "retrying"
                log.exception("clone %s crashed, retry in %ss", ctx.bot_id, delay)
                await asyncio.sleep(delay)
                delay = min(delay * 2, 60)
    finally:
        await ctx.db.disconnect()


async def start_clone(info: dict) -> CloneContext:
    """info = decrypted document from bot_info."""
    if info["bot_id"] in RUNNING:
        return RUNNING[info["bot_id"]]
    from plugin import setting as clone_setting  # imported here to avoid a circular import
    from plugin import start as clone_start

    bot = Bot(info["token"], default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    ctx = CloneContext(bot=bot, bot_id=info["bot_id"], username=info["username"], owner_id=info["user_id"])
    dp = Dispatcher(disable_fsm=True, clone=ctx)  # `clone=ctx` is passed to every handler
    dp.include_router(clone_setting.build_router())
    dp.include_router(clone_start.build_router())
    ctx.dp = dp
    RUNNING[ctx.bot_id] = ctx
    ctx.task = asyncio.create_task(_run(ctx, info.get("db_url")), name=f"clone-{ctx.bot_id}")
    return ctx


async def stop_clone(bot_id: int):
    ctx = RUNNING.pop(bot_id, None)
    if ctx is None:
        return
    try:
        await ctx.dp.stop_polling()
    except Exception:
        pass
    if ctx.task:
        ctx.task.cancel()
        try:
            await ctx.task
        except (asyncio.CancelledError, Exception):
            pass
    await ctx.bot.session.close()


async def restore_all():
    """Called on startup: bring every saved clone back."""
    for info in await bot_info.all_active():
        try:
            await start_clone(info)
        except Exception:
            log.exception("could not start clone %s", info.get("bot_id"))


async def stop_all():
    for bot_id in list(RUNNING):
        await stop_clone(bot_id)
