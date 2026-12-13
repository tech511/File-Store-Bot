"""service/delivery.py - what happens when a user opens a shared link.

1. force-subscribe check (premium users may skip it, if the owner wants)
2. copy the files from the db channel (+ post button, + protect content)
3. auto delete (saved in the database, so a restart cannot skip it)
"""
import asyncio
import logging
from datetime import datetime, timedelta, timezone

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramRetryAfter
from pymongo.errors import PyMongoError

import config
from database import link_stats, premium_user, setting_info, special_links
from service import linkgate
from service.access import is_staff
from service.ui import btn, format_duration, kb, send_panel, tiny

log = logging.getLogger("delivery")


def _custom_markup(clone, key: str):
    """The owner's "post" / "autodel" link buttons (2 per row), or None."""
    return setting_info.button_markup(clone.settings, key)


# ───────────────────────── force subscribe ─────────────────────────
async def _is_member(bot: Bot, channel: dict, user_id: int) -> bool:
    try:
        member = await bot.get_chat_member(channel["id"], user_id)
    except TelegramAPIError:
        log.warning("fsub: cannot check channel %s (bot removed?) - skipping it", channel["id"])
        return True  # fail open: a broken channel must not lock every user out
    return member.status in ("creator", "administrator", "member") or (
        member.status == "restricted" and member.is_member
    )


async def _skips_fsub(clone, user_id: int) -> bool:
    """Premium users skip force subscribe when the owner turned "premium bypass" on."""
    if not clone.settings.get("fsub", {}).get("premium_bypass"):
        return False
    try:
        return await premium_user.get(clone.db, user_id) is not None
    except PyMongoError:
        return False


async def missing_channels(bot: Bot, clone, user_id: int) -> list:
    fsub = clone.settings.get("fsub", {})
    channels = fsub.get("channels", []) if fsub.get("enabled") else []
    if channels and await _skips_fsub(clone, user_id):
        return []
    results = await asyncio.gather(*(_is_member(bot, ch, user_id) for ch in channels))
    return [ch for ch, ok in zip(channels, results) if not ok]


async def _send_join_panel(bot: Bot, clone, chat_id: int, missing: list, code: str):
    rows = [[btn(f"join {ch['title'][:25]}", url=ch["link"])] for ch in missing if ch.get("link")]
    rows.append([btn("try again", url=f"https://t.me/{clone.username}?start={code}")])
    await send_panel(
        bot,
        chat_id,
        setting_info.get_image(clone.settings, "fsub"),
        setting_info.get_text(clone.settings, "fsub"),
        kb(*rows),
    )


# ───────────────────────── copy files ─────────────────────────
async def _copy_bulk(bot: Bot, chat_id: int, from_chat: int, ids: list, protect: bool) -> list:
    """Copy up to 100 messages at once (no download/upload). Missing ones are skipped."""
    for _ in range(2):
        try:
            result = await bot.copy_messages(
                chat_id=chat_id, from_chat_id=from_chat, message_ids=ids, protect_content=protect
            )
            return [m.message_id for m in result]
        except TelegramRetryAfter as error:
            await asyncio.sleep(error.retry_after)
    return []


async def _copy_one(bot: Bot, chat_id: int, from_chat: int, message_id: int, markup, protect: bool):
    """One message with the post button (copy_messages cannot attach buttons)."""
    for _ in range(2):
        try:
            result = await bot.copy_message(
                chat_id=chat_id, from_chat_id=from_chat, message_id=message_id,
                reply_markup=markup, protect_content=protect,
            )
            return result.message_id
        except TelegramRetryAfter as error:
            await asyncio.sleep(error.retry_after)
        except TelegramBadRequest:
            return None  # deleted / not copyable: skip it
    return None


async def _say(bot: Bot, chat_id: int, text: str) -> bool:
    await bot.send_message(chat_id, tiny(text))
    return False


def _batches(link: dict) -> list:
    """[(channel id, [message ids])]: the original files first, then the ones added with "add file"."""
    batches = [(link["channel_id"], list(range(link["first_id"], link["last_id"] + 1)))]
    for item in link.get("extra", []):
        if batches[-1][0] == item["c"]:
            batches[-1][1].append(item["m"])
        else:
            batches.append((item["c"], [item["m"]]))
    return batches


async def deliver(bot: Bot, clone, chat_id: int, user_id: int, code: str, retry: str | None = None, authorized: bool = False) -> bool:
    """Send the files of link `code` to the user. Returns True only when files were sent.

    `retry` = the /start payload behind the "try again" button of the join panel
    (shortener links pass their own payload, so the real link code is never shown).
    `authorized` = the person already typed the right password of a protected link.
    """
    if not clone.db.connected:
        return await _say(bot, chat_id, "this bot is not ready yet. please try again later.")
    try:
        link, _special = await special_links.resolve(clone, code)  # normal or special (custom) link
    except PyMongoError:
        return await _say(bot, chat_id, "something went wrong. please try again later.")
    if link is None:
        return await _say(bot, chat_id, "this link is invalid or expired.")
    expires = link.get("expires_at")  # only /tlink links have one
    if expires is not None:
        if expires.tzinfo is None:  # MongoDB returns naive UTC
            expires = expires.replace(tzinfo=timezone.utc)
        if expires <= datetime.now(timezone.utc):
            try:
                await special_links.delete(clone, link["_id"])  # do not wait for the database cleaner
            except PyMongoError:
                pass
            return await _say(bot, chat_id, "this link has expired.")

    missing = await missing_channels(bot, clone, user_id)
    if missing:
        await _send_join_panel(bot, clone, chat_id, missing, retry or code)
        return False

    staff = is_staff(clone, user_id)  # owner + admins: no password, no limit, not counted
    if special_links.is_protected(link) and not staff and not authorized:
        await linkgate.ask_password(bot, clone, chat_id, user_id, code, retry)  # premium users too
        return False

    lid, claim = link["_id"], None
    if not staff:
        limit = link.get("limit")
        try:
            claim = await link_stats.claim(clone, lid, user_id, limit)
        except PyMongoError:
            if limit:  # a limit cannot be checked without the database
                return await _say(bot, chat_id, "something went wrong. please try again later.")
        if claim == "full":
            return await _say(bot, chat_id, "this link reached its user limit.")

    post_markup = _custom_markup(clone, "post")
    protect = bool(clone.settings.get("protect")) and not staff  # owner + admins can always forward
    sent: list = []
    try:
        for channel_id, ids in _batches(link):
            if post_markup is None:
                for i in range(0, len(ids), 100):
                    sent += await _copy_bulk(bot, chat_id, channel_id, ids[i:i + 100], protect)
            else:  # one by one so every file carries the owner's button
                for message_id in ids:
                    new_id = await _copy_one(bot, chat_id, channel_id, message_id, post_markup, protect)
                    if new_id:
                        sent.append(new_id)
    except TelegramAPIError:
        log.exception("clone %s: copy failed", clone.bot_id)
    if not sent:
        if claim == "new":  # nothing was sent: give the user slot back
            try:
                await link_stats.release(clone, lid, user_id)
            except PyMongoError:
                pass
        return await _say(bot, chat_id, "these files are not available right now.")

    seconds = clone.settings.get("auto_del", 0)
    if seconds:
        text = setting_info.get_text(clone.settings, "autodel").replace("[time]", format_duration(seconds))
        notice = await send_panel(
            bot, chat_id, setting_info.get_image(clone.settings, "autodel"), text, _custom_markup(clone, "autodel")
        )
        sent.append(notice.message_id)
        await schedule_delete(clone, chat_id, sent, seconds)
    return True


# ───────────────────────── auto delete ─────────────────────────
def _col(clone):
    return clone.db.db[config.DELETE_QUEUE_COLLECTION]


async def schedule_delete(clone, chat_id: int, ids: list, seconds: int):
    doc_id = None
    if clone.db.connected:
        try:
            res = await _col(clone).insert_one(
                {
                    "chat_id": chat_id,
                    "message_ids": ids,
                    "delete_at": datetime.now(timezone.utc) + timedelta(seconds=seconds),
                }
            )
            doc_id = res.inserted_id
        except PyMongoError:
            log.warning("clone %s: could not save delete job", clone.bot_id)
    _spawn(clone, chat_id, ids, seconds, doc_id)


def _spawn(clone, chat_id: int, ids: list, delay: float, doc_id):
    if doc_id is not None:
        clone.queued_ids.add(doc_id)
    task = asyncio.create_task(_delete_later(clone, chat_id, ids, delay, doc_id))
    clone.bg_tasks.add(task)
    task.add_done_callback(clone.bg_tasks.discard)


async def _delete_later(clone, chat_id: int, ids: list, delay: float, doc_id):
    try:
        await asyncio.sleep(max(0, delay))
        for i in range(0, len(ids), 100):
            try:
                await clone.bot.delete_messages(chat_id, ids[i:i + 100])
            except TelegramAPIError:
                pass  # already deleted by the user / too old
        if doc_id is not None and clone.db.connected:
            try:
                await _col(clone).delete_one({"_id": doc_id})
            except PyMongoError:
                pass
    finally:
        clone.queued_ids.discard(doc_id)


async def restore_pending(clone):
    """After a restart (or a new database connection) re-arm every unfinished delete."""
    now = datetime.now(timezone.utc)
    try:
        async for doc in _col(clone).find({}):
            if doc["_id"] in clone.queued_ids:
                continue
            delete_at = doc["delete_at"]
            if delete_at.tzinfo is None:  # MongoDB returns naive UTC
                delete_at = delete_at.replace(tzinfo=timezone.utc)
            _spawn(clone, doc["chat_id"], doc["message_ids"], (delete_at - now).total_seconds(), doc["_id"])
    except PyMongoError:
        log.warning("clone %s: could not restore delete jobs", clone.bot_id)


def spawn_restore(clone):
    task = asyncio.create_task(restore_pending(clone))
    clone.bg_tasks.add(task)
    task.add_done_callback(clone.bg_tasks.discard)
