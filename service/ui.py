"""service/ui.py - tiny text style + small helpers for buttons and panels."""
import html
import re

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.types import (
    CallbackQuery,
    CopyTextButton,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    LinkPreviewOptions,
    Message,
)

_TINY = str.maketrans("abcdefghijklmnopqrstuvwxyz", "ᴀʙᴄᴅᴇꜰɢʜɪᴊᴋʟᴍɴᴏᴘǫʀꜱᴛᴜᴠᴡxʏᴢ")
# parts that must never be converted: html tags, <code>, entities, [time], links, @mentions
_KEEP = re.compile(
    r"(<code>.*?</code>|<pre>.*?</pre>|<[^>]+>|&#?\w+;|\[time\]|https?://\S+|@\w+)",
    re.S | re.I,
)
_NO_PREVIEW = LinkPreviewOptions(is_disabled=True)


def tiny(text: str) -> str:
    """'hello world' -> 'ʜᴇʟʟᴏ ᴡᴏʀʟᴅ' (keeps html, links, @mentions and [time])."""
    parts = _KEEP.split(text)
    return "".join(p if i % 2 else p.lower().translate(_TINY) for i, p in enumerate(parts))


def mono(text: str) -> str:
    """Tap-to-copy text."""
    return f"<code>{html.escape(text)}</code>"


def dot(ok: bool) -> str:
    return "🟢" if ok else "🔴"


# ───────────── buttons ─────────────
def btn(text: str, cb: str | None = None, url: str | None = None, copy: str | None = None) -> InlineKeyboardButton:
    """copy="..." makes a one-tap copy button."""
    return InlineKeyboardButton(
        text=tiny(text),
        callback_data=cb,
        url=url,
        copy_text=CopyTextButton(text=copy) if copy else None,
    )


def kb(*rows) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[list(r) for r in rows])


def back_close(back_cb: str) -> InlineKeyboardMarkup:
    return kb([btn("back", back_cb), btn("close", "close")])


# ───────────── panels ─────────────
async def send_panel(bot: Bot, chat_id: int, image, caption: str, markup=None) -> Message:
    """Photo + caption when an image is set (and valid), otherwise plain text."""
    if image:
        try:
            return await bot.send_photo(chat_id, image, caption=caption, reply_markup=markup)
        except TelegramBadRequest:
            pass  # bad image / caption too long -> fall back to text
    return await bot.send_message(chat_id, caption, reply_markup=markup, link_preview_options=_NO_PREVIEW)


async def swap(cb: CallbackQuery, image, caption: str, markup=None) -> Message:
    """Delete the clicked message and send a fresh panel."""
    try:
        await cb.answer()
    except TelegramAPIError:
        pass
    chat_id = cb.message.chat.id
    try:
        await cb.message.delete()
    except TelegramAPIError:
        pass
    return await send_panel(cb.bot, chat_id, image, caption, markup)


async def close_message(cb: CallbackQuery):
    try:
        await cb.answer()
        await cb.message.delete()
    except TelegramAPIError:
        pass


# ───────────── time ─────────────
_DURATION = re.compile(r"(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?")


def parse_duration(text: str) -> int | None:
    """'1h30m56s' -> seconds. No spaces allowed. None if invalid."""
    text = text.strip().lower()
    match = _DURATION.fullmatch(text)
    if not text or not match:
        return None
    h, m, s = (int(x or 0) for x in match.groups())
    return h * 3600 + m * 60 + s


def format_duration(seconds: int) -> str:
    h, rest = divmod(int(seconds), 3600)
    m, s = divmod(rest, 60)
    parts = [f"{h}h" if h else "", f"{m}m" if m else "", f"{s}s" if s else ""]
    return " ".join(p for p in parts if p) or "0s"


# ───────────── logs ─────────────
def user_log_text(doc: dict, title: str = "new user") -> str:
    username = f"@{doc['username']}" if doc.get("username") else tiny("none")
    bio = html.escape(doc["bio"]) if doc.get("bio") else tiny("none")
    joined = doc["joined"].strftime("%Y-%m-%d %H:%M UTC")
    return "\n".join(
        [
            f"🆕 <b>{tiny(title)}</b>",
            "",
            f"{tiny('name')} : {html.escape(doc['name'])}",
            f"{tiny('username')} : {username}",
            f"{tiny('id')} : <code>{doc['_id']}</code>",
            f"{tiny('bio')} : {bio}",
            f"{tiny('joined')} : <code>{joined}</code>",
        ]
    )


async def send_log(bot: Bot, chat_id, text: str):
    """Never raises - a broken log channel must not break the bot."""
    if not chat_id:
        return
    try:
        await bot.send_message(chat_id, text, link_preview_options=_NO_PREVIEW)
    except TelegramAPIError:
        pass


# ───────────── decoration helpers ─────────────
def link_btn(text: str, url: str) -> InlineKeyboardButton:
    """URL button with the text exactly as the owner typed it (no tiny style)."""
    return InlineKeyboardButton(text=text, url=url)


def quote(text: str) -> str:
    return f"<blockquote>{text}</blockquote>"


def bar(percent: float, width: int = 10) -> str:
    """Progress bar: bar(30) -> ▰▰▰▱▱▱▱▱▱▱"""
    filled = round(width * max(0.0, min(100.0, percent)) / 100)
    return "▰" * filled + "▱" * (width - filled)


def human_size(size: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024


async def edit_panel(cb: CallbackQuery, caption: str, markup=None, toast: str | None = None):
    """Edit the clicked panel in place (used by refresh buttons)."""
    try:
        if cb.message.photo:
            await cb.message.edit_caption(caption=caption, reply_markup=markup)
        else:
            await cb.message.edit_text(caption, reply_markup=markup, link_preview_options=_NO_PREVIEW)
    except TelegramBadRequest:
        pass  # nothing changed
    try:
        await cb.answer(tiny(toast) if toast else None)
    except TelegramAPIError:
        pass
