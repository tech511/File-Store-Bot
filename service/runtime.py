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

from database import bot_info, clone_ban_user, setting_info
from service import delivery, linkgate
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
    banned: dict = field(default_factory=dict)    # user id -> reason (kept in memory for speed)
    bg_tasks: set = field(default_factory=set)   # auto-delete timers
    queued_ids: set = field(default_factory=set)  # delete_queue ids already scheduled
    started_at: float = field(default_factory=time.time)
    last_active: float = field(default_factory=time.time)  # last time a person used this clone
    saved_at: float = 0.0                                  # last time last_active was written to the registry

    def touch(self):
        """A person used the clone. Kept in memory, written to the registry at most once an hour."""
        now = time.time()
        self.last_active = now
        if now - self.saved_at > 3600:
            self.saved_at = now
            task = asyncio.create_task(self._save_touch())
            self.bg_tasks.add(task)
            task.add_done_callback(self.bg_tasks.discard)

    async def _save_touch(self):
        try:
            await bot_info.touch(self.bot_id)
        except Exception:
            log.warning("clone %s: could not save last_active", self.bot_id)


RUNNING: dict[int, CloneContext] = {}


async def connect_db(ctx: CloneContext, url: str):
    """Connect a clone to its owner's database. Returns (ok, reason)."""
    new = CloneDB()
    ok, reason = await new.connect(url)
    if not ok:
        return False, reason
    try:
        settings = await setting_info.load(new, ctx.owner_id, ctx.bot_id)
        banned = await clone_ban_user.load_banned(new) if settings is not None else {}
    except Exception:
        await new.disconnect()
        return False, "database error"
    if settings is None:
        await new.disconnect()
        return False, "this database belongs to another owner"
    old = ctx.db
    ctx.db, ctx.settings, ctx.banned = new, settings, banned
    await old.disconnect()
    delivery.spawn_restore(ctx)  # re-arm auto-deletes that were pending before a restart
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
                log.warning("clone %s: token revoked", ctx.bot_id)
                from service import lifecycle  # imported here to avoid a circular import
                lifecycle.spawn(lifecycle.revoked(ctx.bot_id))  # the owner gets "fix it / delete"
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
    from plugin import add_premium as clone_add_premium  # imported here to avoid a circular import
    from plugin import ban as clone_ban
    from plugin import custom_link as clone_custom_link
    from plugin import batch as clone_batch
    from plugin import broadcast as clone_broadcast
    from plugin import del_link as clone_del_link
    from plugin import del_premium as clone_del_premium
    from plugin import genlink as clone_genlink
    from plugin import setting as clone_setting
    from plugin import shorter as clone_shorter
    from plugin import show_links as clone_show_links
    from plugin import profile as clone_profile
    from plugin import records as clone_records
    from plugin import start as clone_start
    from plugin import tlink as clone_tlink
    from plugin import unban as clone_unban
    from service.seen import SeenTracker

    bot = Bot(info["token"], default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    ctx = CloneContext(bot=bot, bot_id=info["bot_id"], username=info["username"], owner_id=info["user_id"])
    if info.get("last_active"):  # the idle clock survives restarts
        ctx.last_active = info["last_active"].timestamp()
    ctx.saved_at = time.time()
    dp = Dispatcher(disable_fsm=True, clone=ctx)  # `clone=ctx` is passed to every handler
    guard = clone_ban.BanGuard()  # banned users are stopped before any handler runs
    dp.message.outer_middleware(guard)
    dp.callback_query.outer_middleware(guard)
    seen = SeenTracker()  # keeps last seen / premium / names fresh
    dp.message.outer_middleware(seen)
    dp.callback_query.outer_middleware(seen)
    dp.include_router(clone_setting.build_router())
    dp.include_router(clone_genlink.build_router())
    dp.include_router(clone_batch.build_router())
    dp.include_router(clone_show_links.build_router())
    dp.include_router(clone_del_link.build_router())
    dp.include_router(clone_ban.build_router())
    dp.include_router(clone_unban.build_router())
    dp.include_router(clone_shorter.build_router())
    dp.include_router(clone_custom_link.build_router())
    dp.include_router(linkgate.build_router())
    dp.include_router(clone_add_premium.build_router())
    dp.include_router(clone_del_premium.build_router())
    dp.include_router(clone_records.build_router())
    dp.include_router(clone_tlink.build_router())
    dp.include_router(clone_profile.build_router())
    dp.include_router(clone_broadcast.build_router())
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
    for task in list(ctx.bg_tasks):
        task.cancel()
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
