"""plugin/custom_link.py - /link: customize one link and see its stats (owner + admins).

/link -> send a link of THIS bot -> the bot checks it is a normal link of this bot
(not a shortener link, not a time link) and finds it in the database -> panel:

    [share link]  [copy link]
    [pass protected link]
    [stats]       [set limit]
    [custom link] [add file]
    [close]

Everything you change is saved in the special_link page (database/special_links.py):
the first change moves the link there, later changes edit only the one field.
"""
import asyncio
import logging
import re
import secrets
import string
import time
from urllib.parse import quote as urlquote

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.filters import Command, CommandObject
from aiogram.types import CallbackQuery, Message
from pymongo.errors import PyMongoError

import config
from database import link_stats, special_links
from plugin.genlink import link_url
from plugin.setting import DB_ERROR, NEED_DB, channel_ok
from plugin.show_links import NO_PREVIEW
from service import filesize, linkgate
from service import session as sess
from service.access import StaffOnly
from service.session import has_session
from service.ui import btn, human_size, kb, mono, quote, tiny

log = logging.getLogger("clone.link")

URL_RE = re.compile(r"(?:https?://)?t\.me/([A-Za-z0-9_]+)\?start=([A-Za-z0-9_-]+)", re.I)
CODE_RE = re.compile(r"[A-Za-z0-9_-]{3,64}")
NAME_RE = re.compile(r"[A-Za-z]{3,29}")      # custom link name: letters only, 3 to 29
PASS_RE = re.compile(r"\S{4,15}")            # own password: 4 to 15 characters, no spaces
LIMITS = (10, 30, 50, 70, 100)
UNLOCK_SECONDS = 600                         # after the right password, it may be changed for 10 minutes
SYMBOLS = "!@#$%&*?-_+="

_UNLOCK: dict = {}   # (bot id, user id, link id) -> time until the current password is "unlocked"
_GEN: dict = {}      # (bot id, user id, link id) -> (generated password, level, expires)
_CALC: set = set()   # link ids whose size is being measured right now
_TASKS: set = set()  # keeps background tasks alive


def head(title: str) -> str:
    return f"🔗 <b>{tiny(title)}</b>"


def line(icon: str, label: str, value: str) -> str:
    return f"{icon} {tiny(label)} : {value}"


# ───────────────────────── small helpers ─────────────────────────
def parse_link(clone, text: str):
    """text -> (code, error). Accepts the full link of THIS bot or a bare code."""
    text = (text or "").strip()
    match = URL_RE.fullmatch(text)
    if match:
        if match.group(1).lower() != clone.username.lower():
            return None, "this link was not created by this bot."
        code = match.group(2)
    elif CODE_RE.fullmatch(text):
        code = text
    else:
        return None, "send a link like https://t.me/" + clone.username + "?start=..."
    if code.startswith(("mon_", "ok_")):
        return None, "this is a shortener link. only normal links can be customized."
    if code.startswith("tl_"):
        return None, "this is a time link. only normal links can be customized."
    return code, None


async def find(clone, text: str):
    """(document, error) for a link text. Checks: made by this bot, normal, exists."""
    code, error = parse_link(clone, text)
    if error:
        return None, error
    doc, _ = await special_links.resolve(clone, code)
    if doc is None:
        return None, "this link was not found in the database. it may be deleted."
    if doc.get("type") == "tlink":
        return None, "this is a time link. only normal links can be customized."
    return doc, None


def file_info(doc: dict) -> dict:
    extra = doc.get("extra", [])
    return {
        "range": doc["last_id"] - doc["first_id"] + 1,
        "base_files": doc.get("files"),   # None = not measured yet
        "base_size": doc.get("size"),
        "extra_files": len(extra),
        "extra_size": sum(item.get("s") or 0 for item in extra),
    }


def files_label(info: dict, more: int = 0) -> str:
    total = info["extra_files"] + more
    if info["base_files"] is None:
        return f"<code>{tiny('up to')} {info['range'] + total}</code>"
    return f"<code>{info['base_files'] + total}</code>"


def size_label(info: dict, more: int = 0) -> str:
    if info["base_size"] is None:
        return f"<code>{tiny('unknown')}</code>"
    return f"<code>{human_size(info['base_size'] + info['extra_size'] + more)}</code>"


async def show(cb: CallbackQuery, text: str, markup):
    """Edit the clicked message; if it is gone (a session closed it) send a new one."""
    try:
        await cb.message.edit_text(text, reply_markup=markup, link_preview_options=NO_PREVIEW)
        return
    except TelegramBadRequest as error:
        if "not modified" in str(error).lower():
            return
    except TelegramAPIError:
        pass
    await cb.message.answer(text, reply_markup=markup, link_preview_options=NO_PREVIEW)


async def ask(target: Message, bot: Bot, user_id: int, kind: str, text: str, markup, **data):
    """Open a private session and send the question."""
    await sess.end(bot, user_id)
    session = sess.start(bot.id, user_id, kind, **data)
    prompt = await target.answer(text, reply_markup=markup, link_preview_options=NO_PREVIEW)
    sess.set_prompt(session, prompt)
    return session


def back_markup(lid: str, *rows):
    return kb(*rows, [btn("back", f"lk:home:{lid}"), btn("close", "close")])


def unlocked(bot_id: int, user_id: int, doc: dict) -> bool:
    """A protected link may only be changed by someone who typed its current password."""
    if not special_links.is_protected(doc):
        return True
    return _UNLOCK.get((bot_id, user_id, doc["_id"]), 0) > time.time()


def unlock(bot_id: int, user_id: int, lid: str):
    if len(_UNLOCK) > 2000:
        _UNLOCK.clear()
    _UNLOCK[(bot_id, user_id, lid)] = time.time() + UNLOCK_SECONDS


# ───────────────────────── views ─────────────────────────
def home_view(clone, doc: dict):
    lid, code = doc["_id"], special_links.public_code(doc)
    url = link_url(clone, code)
    share = "https://t.me/share/url?url=" + urlquote(url, safe="") + "&text=" + urlquote("here are your files", safe="")
    info = file_info(doc)
    limit = doc.get("limit")
    rows = [
        line("🧩", "type", tiny("batch" if doc.get("type") == "batch" else "single file")),
        line("📁", "files", files_label(info)),
        line("🔒", "password", tiny("on") if special_links.is_protected(doc) else tiny("off")),
        line("👥", "user limit", f"<code>{limit}</code>" if limit else tiny("off")),
        line("✏️", "custom name", tiny("yes") if code != lid else tiny("no")),
    ]
    text = "\n".join([head("customize link"), "", mono(url), "", quote("\n".join(rows)), "", tiny("choose what you want to change.")])
    markup = kb(
        [btn("share link", url=share), btn("copy link", copy=url)],
        [btn("pass protected link", f"lk:pw:{lid}")],
        [btn("stats", f"lk:stats:{lid}"), btn("set limit", f"lk:lim:{lid}")],
        [btn("custom link", f"lk:name:{lid}"), btn("add file", f"lk:add:{lid}")],
        [btn("close", "close")],
    )
    return text, markup


async def stats_view(clone, doc: dict):
    lid = doc["_id"]
    stats = await link_stats.summary(clone, lid)
    info = file_info(doc)
    limit = doc.get("limit")
    rows = [
        line("📅", "created", f"<code>{doc['created_at']:%Y-%m-%d %H:%M} UTC</code>"),
        line("👥", "users who used it", f"<code>{stats['users']}</code>"),
        line("🔁", "total opens", f"<code>{stats['uses']}</code>"),
        line("🆕", "new users from it", f"<code>{stats['new']}</code>"),
        line("📁", "files", files_label(info)),
        line("💾", "total size", size_label(info)),
        line("🎯", "user limit", f"<code>{stats['users']}/{limit}</code>" if limit else tiny("off")),
        line("🔒", "password", tiny("on") if special_links.is_protected(doc) else tiny("off")),
    ]
    text = "\n".join([head("link stats"), "", mono(link_url(clone, special_links.public_code(doc))), "", quote("\n".join(rows))])
    top = []
    if info["base_size"] is None:  # a batch (or an old link): measure once, then it is saved
        text += "\n\n" + tiny("tap calculate to count the files and their size exactly.")
        top.append([btn("calculate size", f"lk:calc:{lid}")])
    top.append([btn("refresh", f"lk:stats:{lid}")])
    return text, back_markup(lid, *top)


async def limit_view(clone, doc: dict):
    lid, limit = doc["_id"], doc.get("limit")
    used = await link_stats.users_of(clone, lid)
    info = quote("\n".join([
        line("🎯", "user limit", f"<code>{limit}</code>" if limit else tiny("off")),
        line("👥", "users so far", f"<code>{used}</code>"),
    ]))
    note = tiny("when the limit is reached the next new user is refused. people who already got the files can open it again. premium users cannot skip the limit.")
    mark = lambda n: ("✓ " if limit == n else "") + f"{n} users"  # noqa: E731
    rows = [
        [btn(mark(10), f"lk:lim:{lid}:10"), btn(mark(30), f"lk:lim:{lid}:30")],
        [btn(mark(50), f"lk:lim:{lid}:50"), btn(mark(70), f"lk:lim:{lid}:70")],
        [btn(mark(100), f"lk:lim:{lid}:100"), btn(("✓ " if limit and limit not in LIMITS else "") + "custom", f"lk:lim:{lid}:custom")],
    ]
    if limit:
        rows.append([btn("remove limit", f"lk:lim:{lid}:0")])
    return "\n".join([head("set limit"), "", info, "", note]), back_markup(lid, *rows)


def saved_password_view(lid: str, password: str):
    text = "\n".join([
        f"🔒 <b>{tiny('password saved')}</b>",
        "",
        quote(line("🔑", "password", mono(password))),
        "",
        tiny("save this password anywhere you can remember."),
        "",
        f"⚠️ {tiny('if you forget it, nobody can remove it and')} <code>/del_link</code> {tiny('cannot delete this link. the bot cannot show it again.')}",
        tiny("premium users must give the password too."),
    ])
    return text, back_markup(lid)


def generate(level: str) -> str:
    """e = easy (4 digits), i = intermediate (8 letters + digits), h = hard (12 letters, digits, symbols)."""
    letters, digits = string.ascii_letters, string.digits
    if level == "e":
        return "".join(secrets.choice(digits) for _ in range(4))
    pools = [letters, digits] + ([SYMBOLS] if level == "h" else [])
    size = 12 if level == "h" else 8
    chars = [secrets.choice(pool) for pool in pools]  # at least one of every kind
    chars += [secrets.choice("".join(pools)) for _ in range(size - len(chars))]
    secrets.SystemRandom().shuffle(chars)
    return "".join(chars)


# ───────────────────────── /link ─────────────────────────
async def present(message: Message, bot: Bot, clone, doc: dict):
    await sess.end(bot, message.from_user.id)
    text, markup = home_view(clone, doc)
    await message.answer(text, reply_markup=markup, link_preview_options=NO_PREVIEW)


async def cmd_link(message: Message, bot: Bot, clone, command: CommandObject):
    await sess.end(bot, message.from_user.id)
    if not clone.db.connected:
        return await message.answer(tiny(NEED_DB))
    if command.args:  # /link <link>
        return await on_link(message, bot, clone, None, command.args)
    text = "\n".join([head("customize link"), "", tiny("send the link you want to customize."), tiny("it must be a normal link made by this bot.")])
    await ask(message, bot, message.from_user.id, "link:ask", text, kb([btn("cancel", "lk:cancel")]))


async def on_link(message: Message, bot: Bot, clone, session, text: str | None = None):
    try:
        doc, error = await find(clone, text if text is not None else (message.text or ""))
    except PyMongoError:
        return await message.answer(tiny(DB_ERROR))
    if error:
        return await message.answer(tiny(error))
    await present(message, bot, clone, doc)


# ───────────────────────── buttons ─────────────────────────
async def get_doc(cb: CallbackQuery, clone, lid: str):
    doc, _ = await special_links.get_by_id(clone, lid)
    if doc is None or doc.get("type") == "tlink":
        await cb.answer(tiny("this link no longer exists."), show_alert=True)
        return None
    return doc


async def a_home(cb, bot, clone, lid, args):
    doc = await get_doc(cb, clone, lid)
    if doc:
        await show(cb, *home_view(clone, doc))
        await cb.answer()


async def a_stats(cb, bot, clone, lid, args):
    doc = await get_doc(cb, clone, lid)
    if doc:
        await show(cb, *await stats_view(clone, doc))
        await cb.answer()


async def _run_calc(bot: Bot, clone, message: Message, doc: dict):
    lid = doc["_id"]
    try:
        async def progress(done, total):
            try:
                await message.edit_text(tiny(f"counting files... {done}/{total}"))
            except TelegramAPIError:
                pass

        ids = list(range(doc["first_id"], doc["last_id"] + 1))
        result = await filesize.measure(bot, message.chat.id, doc["channel_id"], ids, progress)
        if result is None:
            text, markup = await stats_view(clone, doc)
            text += "\n\n" + tiny("could not measure. the db channel may not allow forwarding, or the files were deleted.")
        else:
            await special_links.cache_size(clone, lid, *result)
            fresh, _ = await special_links.get_by_id(clone, lid)
            text, markup = await stats_view(clone, fresh or doc)
        await message.edit_text(text, reply_markup=markup, link_preview_options=NO_PREVIEW)
    except (TelegramAPIError, PyMongoError):
        log.exception("clone %s: size calculation failed", clone.bot_id)
    finally:
        _CALC.discard(lid)


async def a_calc(cb, bot, clone, lid, args):
    doc = await get_doc(cb, clone, lid)
    if not doc:
        return
    if lid in _CALC:
        return await cb.answer(tiny("already counting. please wait."), show_alert=True)
    _CALC.add(lid)
    await cb.answer(tiny("counting... this can take a while."))
    task = asyncio.create_task(_run_calc(bot, clone, cb.message, doc))
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)


# ---- custom link ----
async def a_name(cb, bot, clone, lid, args):
    doc = await get_doc(cb, clone, lid)
    if not doc:
        return
    text = "\n".join([
        head("custom link"), "",
        quote(tiny("send the new name. only english letters a-z, from 3 to 29 characters. no numbers, spaces or symbols.")),
        "",
        tiny("the old link stops working. the files, stats and settings stay the same."),
    ])
    await ask(cb.message, bot, cb.from_user.id, "link:name", text, back_markup(lid), lid=lid)
    await cb.answer()


async def handle_name(message: Message, bot: Bot, clone, session):
    name = (message.text or "").strip()
    if not NAME_RE.fullmatch(name):
        return await message.answer(tiny("use only english letters (a-z), from 3 to 29 characters."))
    lid = session.data["lid"]
    result = await special_links.rename(clone, lid, name)
    if result == "taken":
        return await message.answer(tiny("this name is already used. send another name."))
    if result == "same":
        return await message.answer(tiny("the link already has this name. send another name."))
    if result == "missing":
        await sess.end(bot, message.from_user.id)
        return await message.answer(tiny("this link no longer exists."))
    await sess.end(bot, message.from_user.id)
    url = link_url(clone, name)
    text = "\n".join([f"✅ <b>{tiny('custom link saved')}</b>", "", mono(url), "", tiny("the old link does not work anymore. share this one.")])
    await message.answer(text, reply_markup=back_markup(lid, [btn("copy link", copy=url), btn("open link", url=url)]), link_preview_options=NO_PREVIEW)


# ---- set limit ----
async def a_limit(cb, bot, clone, lid, args):
    doc = await get_doc(cb, clone, lid)
    if not doc:
        return
    if args and args[0] == "custom":
        text = "\n".join([head("custom limit"), "", tiny(f"send how many users can use this link (1 to {config.MAX_LINK_LIMIT}).")])
        await ask(cb.message, bot, cb.from_user.id, "link:limit", text, back_markup(lid), lid=lid)
        return await cb.answer()
    if args and args[0].isascii() and args[0].isdigit():
        amount = int(args[0])
        if amount > config.MAX_LINK_LIMIT:
            return await cb.answer()
        doc = await special_links.set_fields(clone, lid, {"limit": amount} if amount else None, unset=() if amount else ("limit",))
        await cb.answer(tiny(f"limit: {amount} users" if amount else "limit removed"))
    await show(cb, *await limit_view(clone, doc))
    if not args:
        await cb.answer()


async def handle_limit(message: Message, bot: Bot, clone, session):
    text = (message.text or "").strip()
    if not (text.isascii() and text.isdigit() and 1 <= int(text) <= config.MAX_LINK_LIMIT):
        return await message.answer(tiny(f"send a number from 1 to {config.MAX_LINK_LIMIT}."))
    lid = session.data["lid"]
    doc = await special_links.set_fields(clone, lid, {"limit": int(text)})
    await sess.end(bot, message.from_user.id)
    if doc is None:
        return await message.answer(tiny("this link no longer exists."))
    view, markup = await limit_view(clone, doc)
    await message.answer(view, reply_markup=markup)


# ---- pass protected link ----
async def pw_prompt(target: Message, bot: Bot, user_id: int, doc: dict):
    lid = doc["_id"]
    rows = [[btn("auto generate", f"lk:gen:{lid}")]]
    if special_links.is_protected(doc):
        rows.append([btn("remove password", f"lk:rmpw:{lid}")])
    text = "\n".join([
        head("pass protected link"), "",
        quote(tiny("send a password of 4 to 15 characters (no spaces), or tap auto generate.")),
        "",
        tiny("users must give this password to get the files. premium users too."),
    ])
    await ask(target, bot, user_id, "link:pass", text, back_markup(lid, *rows), lid=lid)


async def a_pw(cb, bot, clone, lid, args):
    doc = await get_doc(cb, clone, lid)
    if not doc:
        return
    if not unlocked(bot.id, cb.from_user.id, doc):  # an existing password must be typed first
        text = "\n".join([head("pass protected link"), "", quote(tiny("this link has a password. send the current password to change or remove it.")), "", f"⚠️ {tiny('if you forgot it, it cannot be recovered.')}"])
        await ask(cb.message, bot, cb.from_user.id, "link:pwcheck", text, back_markup(lid), lid=lid)
    else:
        await pw_prompt(cb.message, bot, cb.from_user.id, doc)
    await cb.answer()


async def handle_pwcheck(message: Message, bot: Bot, clone, session):
    lid = session.data["lid"]
    try:
        await message.delete()
    except TelegramAPIError:
        pass
    doc, _ = await special_links.get_by_id(clone, lid)
    if doc is None:
        await sess.end(bot, message.from_user.id)
        return await message.answer(tiny("this link no longer exists."))
    state, info = await linkgate.check(bot.id, message.from_user.id, doc, (message.text or "").strip())
    if state != "ok":
        return await message.answer(linkgate.answer_text(state, info))
    unlock(bot.id, message.from_user.id, lid)
    await pw_prompt(message, bot, message.from_user.id, doc)


async def handle_pass(message: Message, bot: Bot, clone, session):
    lid, user_id = session.data["lid"], message.from_user.id
    password = (message.text or "").strip()
    try:
        await message.delete()
    except TelegramAPIError:
        pass
    if not PASS_RE.fullmatch(password):
        return await message.answer(tiny("the password must be 4 to 15 characters, without spaces."))
    doc, _ = await special_links.get_by_id(clone, lid)
    if doc is None:
        await sess.end(bot, user_id)
        return await message.answer(tiny("this link no longer exists."))
    if not unlocked(bot.id, user_id, doc):
        await sess.end(bot, user_id)
        return await message.answer(tiny("send the current password first. open pass protected link again."))
    await special_links.set_password(clone, lid, password)
    unlock(bot.id, user_id, lid)
    await sess.end(bot, user_id)
    text, markup = saved_password_view(lid, password)
    await message.answer(text, reply_markup=markup)


async def a_gen(cb, bot, clone, lid, args):
    """auto generate -> choose easy / intermediate / hard."""
    doc = await get_doc(cb, clone, lid)
    if not doc:
        return
    if not unlocked(bot.id, cb.from_user.id, doc):
        return await cb.answer(tiny("send the current password first."), show_alert=True)
    text = "\n".join([
        head("auto generate"), "",
        quote("\n".join([
            line("🟢", "easy", tiny("4 numbers")),
            line("🟡", "intermediate", tiny("8 letters and numbers")),
            line("🔴", "hard", tiny("12 letters, numbers and symbols")),
        ])),
        "",
        tiny("choose how strong the password should be."),
    ])
    markup = kb(
        [btn("easy", f"lk:lv:{lid}:e"), btn("intermediate", f"lk:lv:{lid}:i"), btn("hard", f"lk:lv:{lid}:h")],
        [btn("back", f"lk:pw:{lid}"), btn("close", "close")],
    )
    await show(cb, text, markup)
    await cb.answer()


async def a_level(cb, bot, clone, lid, args):
    """A level was chosen (or "change"): show a generated password."""
    doc = await get_doc(cb, clone, lid)
    if not doc or not args or args[0] not in ("e", "i", "h"):
        return
    if not unlocked(bot.id, cb.from_user.id, doc):
        return await cb.answer(tiny("send the current password first."), show_alert=True)
    level = args[0]
    password = generate(level)
    if len(_GEN) > 500:
        _GEN.clear()
    _GEN[(bot.id, cb.from_user.id, lid)] = (password, level, time.time() + 300)
    text = "\n".join([
        head("your password"), "",
        quote(line("🔑", "password", mono(password))),
        "",
        tiny("tap use it to save it, or change to get another one."),
    ])
    markup = kb(
        [btn("use it", f"lk:use:{lid}"), btn("change", f"lk:lv:{lid}:{level}")],
        [btn("back", f"lk:gen:{lid}"), btn("close", "close")],
    )
    await show(cb, text, markup)
    await cb.answer()


async def a_use(cb, bot, clone, lid, args):
    doc = await get_doc(cb, clone, lid)
    if not doc:
        return
    entry = _GEN.pop((bot.id, cb.from_user.id, lid), None)
    if entry is None or entry[2] < time.time() or not unlocked(bot.id, cb.from_user.id, doc):
        return await cb.answer(tiny("this password expired. generate a new one."), show_alert=True)
    await special_links.set_password(clone, lid, entry[0])
    unlock(bot.id, cb.from_user.id, lid)
    await show(cb, *saved_password_view(lid, entry[0]))
    await cb.answer(tiny("saved"))


async def a_rmpw(cb, bot, clone, lid, args):
    doc = await get_doc(cb, clone, lid)
    if not doc:
        return
    if not unlocked(bot.id, cb.from_user.id, doc):
        return await cb.answer(tiny("send the current password first."), show_alert=True)
    doc = await special_links.clear_password(clone, lid)
    await show(cb, *home_view(clone, doc))
    await cb.answer(tiny("password removed"))


# ---- add file ----
def files_text(data: dict) -> str:
    info = data["info"]
    given, size = len(data["items"]), data["added_size"]
    rows = [
        line("📥", "files given", f"<code>{given}</code>"),
        line("📦", "total after done", files_label(info, given)),
        line("💾", "size given", f"<code>{human_size(size)}</code>"),
        line("💽", "total size after done", size_label(info, size)),
    ]
    if data["skipped"]:
        rows.append(line("⏭", "skipped duplicates", f"<code>{data['skipped']}</code>"))
    return "\n".join([
        head("add file"), "",
        tiny("forward the files from your db channel here. you can send many at once."),
        tiny("tap done when you finish."),
        "", quote("\n".join(rows)),
    ])


def files_markup(lid: str):
    return kb([btn("done", f"lk:done:{lid}")], [btn("back", f"lk:home:{lid}"), btn("cancel", "lk:cancel")])


async def a_add(cb, bot, clone, lid, args):
    doc = await get_doc(cb, clone, lid)
    if not doc:
        return
    info = file_info(doc)
    if info["extra_files"] >= config.MAX_EXTRA_FILES:
        return await cb.answer(tiny(f"a link can get at most {config.MAX_EXTRA_FILES} extra files."), show_alert=True)
    data = {
        "lid": lid, "items": [], "keys": set(), "added_size": 0, "skipped": 0, "ok": set(), "hint_at": 0.0,
        "edit_at": 0.0, "edit_task": None, "info": info,
        "base": (doc["channel_id"], doc["first_id"], doc["last_id"]),
        "extra_keys": {(i["c"], i["m"]) for i in doc.get("extra", [])},
    }
    session = await ask(cb.message, bot, cb.from_user.id, "link:files", files_text(data), files_markup(lid), **data)
    session.data["edit_at"] = time.monotonic()
    await cb.answer()


async def render_files(bot: Bot, session):
    if not session.prompt:
        return
    try:
        await bot.edit_message_text(
            files_text(session.data), chat_id=session.prompt[0], message_id=session.prompt[1],
            reply_markup=files_markup(session.data["lid"]),
        )
    except TelegramAPIError:
        pass  # nothing changed, or the message is gone


async def touch_panel(bot: Bot, session):
    """Live counters, refreshed at most once a second (many forwards arrive at the same moment)."""
    data = session.data
    wait = data["edit_at"] + 1.0 - time.monotonic()
    if wait <= 0:
        data["edit_at"] = time.monotonic()
        await render_files(bot, session)
    elif data["edit_task"] is None:
        async def later():
            await asyncio.sleep(wait)
            data["edit_task"] = None
            data["edit_at"] = time.monotonic()
            await render_files(bot, session)
        data["edit_task"] = asyncio.create_task(later())


async def hint(message: Message, session, text: str):
    now = time.monotonic()
    if now - session.data["hint_at"] > 5:  # one hint is enough, even when 50 files arrive together
        session.data["hint_at"] = now
        await message.answer(tiny(text))


async def handle_files(message: Message, bot: Bot, clone, session):
    data = session.data
    origin = message.forward_origin
    if origin is None or origin.type != "channel":
        return await hint(message, session, "forward the files from your db channel (keep the forward tag).")
    channel = next((c for c in clone.settings.get("db_channels", []) if c["id"] == origin.chat.id), None)
    if channel is None:
        return await hint(message, session, "this file is not from one of your saved db channels.")
    size = filesize.of(message)
    if size is None:
        return await hint(message, session, "this message has no file. forward files only.")
    key = (origin.chat.id, origin.message_id)
    channel_id, first, last = data["base"]
    if key in data["keys"] or key in data["extra_keys"] or (key[0] == channel_id and first <= key[1] <= last):
        data["skipped"] += 1  # this file is already in the link
        session.expires = time.time() + config.SESSION_TTL
        return await touch_panel(bot, session)
    if data["info"]["extra_files"] + len(data["items"]) >= config.MAX_EXTRA_FILES:
        return await hint(message, session, f"a link can get at most {config.MAX_EXTRA_FILES} extra files. tap done.")
    if origin.chat.id not in data["ok"]:  # is the bot still admin there? asked once per channel
        if not await channel_ok(bot, channel):
            return await hint(message, session, "i am not an admin in that db channel anymore. promote me again.")
        data["ok"].add(origin.chat.id)
    if key in data["keys"]:  # the same file arrived twice while we were checking
        return
    data["keys"].add(key)
    data["items"].append({"c": key[0], "m": key[1], "s": size})
    data["added_size"] += size
    session.expires = time.time() + config.SESSION_TTL
    await touch_panel(bot, session)


async def a_done(cb, bot, clone, lid, args):
    session = sess.get(bot.id, cb.from_user.id)
    if session is None or session.kind != "link:files" or session.data["lid"] != lid:
        return await cb.answer(tiny("this session expired. open add file again."), show_alert=True)
    items = session.data["items"]
    if not items:
        return await cb.answer(tiny("send at least one file first."), show_alert=True)
    task = session.data.get("edit_task")
    if task:
        task.cancel()
    doc = await special_links.add_files(clone, lid, list(items))
    await sess.end(bot, cb.from_user.id)
    if doc is None:
        return await cb.answer(tiny("this link no longer exists."), show_alert=True)
    info = file_info(doc)
    text = "\n".join([
        f"✅ <b>{tiny('files added')}</b>", "",
        quote("\n".join([
            line("📥", "added", f"<code>{len(items)}</code>"),
            line("📁", "files in the link", files_label(info)),
            line("💾", "total size", size_label(info)),
        ])),
        "",
        tiny("people who open the link now get these files too."),
    ])
    await cb.message.answer(text, reply_markup=back_markup(lid))
    await cb.answer()


async def a_cancel(cb: CallbackQuery, bot: Bot, clone):
    task = (sess.get(bot.id, cb.from_user.id) or sess.Session("")).data.get("edit_task")
    if task:
        task.cancel()
    await sess.end(bot, cb.from_user.id)
    await cb.answer(tiny("cancelled"))


# ───────────────────────── routing ─────────────────────────
ACTIONS = {
    "home": a_home, "stats": a_stats, "calc": a_calc, "name": a_name, "lim": a_limit,
    "pw": a_pw, "gen": a_gen, "lv": a_level, "use": a_use, "rmpw": a_rmpw,
    "add": a_add, "done": a_done,
}


async def on_callback(cb: CallbackQuery, bot: Bot, clone):
    if not clone.db.connected:
        return await cb.answer(tiny(NEED_DB), show_alert=True)
    parts = cb.data.split(":")
    action = parts[1]
    if action == "cancel":
        return await a_cancel(cb, bot, clone)
    handler = ACTIONS.get(action)
    if handler is None or len(parts) < 3:
        return await cb.answer()
    if action != "done":  # any other button closes an open question (and drops unsent files)
        task = (sess.get(bot.id, cb.from_user.id) or sess.Session("")).data.get("edit_task")
        if task:
            task.cancel()
        await sess.end(bot, cb.from_user.id)
    try:
        await handler(cb, bot, clone, parts[2], parts[3:])
    except PyMongoError:
        await cb.answer(tiny(DB_ERROR), show_alert=True)


async def on_session_message(message: Message, bot: Bot, clone, session):
    handlers = {
        "link:ask": on_link, "link:name": handle_name, "link:limit": handle_limit,
        "link:pwcheck": handle_pwcheck, "link:pass": handle_pass, "link:files": handle_files,
    }
    handler = handlers.get(session.kind)
    if handler is None:
        return
    try:
        await handler(message, bot, clone, session)
    except PyMongoError:
        await message.answer(tiny(DB_ERROR))


def build_router() -> Router:
    router = Router()
    router.message.filter(F.chat.type == "private")
    staff = StaffOnly()  # owner + admins
    router.message.middleware(staff)
    router.callback_query.middleware(staff)
    router.message.register(cmd_link, Command("link"))
    router.message.register(on_session_message, has_session("link:"))
    router.callback_query.register(on_callback, F.data.startswith("lk:"))
    return router
