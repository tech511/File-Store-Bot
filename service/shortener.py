"""service/shortener.py - talks to URL shortener websites (arolinks, inshorturl, shrinkme, gplinks ...).

They share one simple API:   GET https://<site>/api?api=<KEY>&url=<LONG URL>
and answer with JSON like    {"status": "success", "shortenedUrl": "https://..."}

Safety: the website address comes from a clone owner, so requests only go to
PUBLIC https addresses (never to localhost / private networks), redirects are
checked the same way, and answers are size-limited.
"""
import asyncio
import ipaddress
import json
import re
import socket
from urllib.parse import quote, urljoin, urlparse

import aiohttp

DOMAIN_RE = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,24}")
TIMEOUT = aiohttp.ClientTimeout(total=10)
MAX_BODY = 65536
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; FileStoreBot)"}


class ShortenerError(Exception):
    """Message is safe to show to the owner (it never contains the api key)."""


def clean_domain(text: str):
    """'https://arolinks.com/x' -> 'arolinks.com' (None if it is not a normal domain name)."""
    host = re.sub(r"^https?://", "", text.strip().lower()).split("/")[0].split("?")[0]
    return host if DOMAIN_RE.fullmatch(host) else None


async def _is_public(host: str) -> bool:
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except OSError:
        return False
    try:
        return bool(infos) and all(ipaddress.ip_address(i[4][0]).is_global for i in infos)
    except ValueError:
        return False


async def _get(url: str):
    """GET with manual, checked redirects. Returns (status, text)."""
    try:
        async with aiohttp.ClientSession(timeout=TIMEOUT, headers=HEADERS) as session:
            for _ in range(4):
                parsed = urlparse(url)
                if parsed.scheme != "https" or not parsed.hostname or not await _is_public(parsed.hostname):
                    raise ShortenerError("the website address cannot be reached")
                async with session.get(url, allow_redirects=False) as response:
                    location = response.headers.get("Location")
                    if response.status in (301, 302, 303, 307, 308) and location:
                        url = urljoin(url, location)
                        continue
                    body = await response.content.read(MAX_BODY)
                    return response.status, body.decode("utf-8", "replace")
    except (aiohttp.ClientError, asyncio.TimeoutError):
        raise ShortenerError("the website did not answer in time")
    raise ShortenerError("the website redirects too many times")


def _json(body: str):
    try:
        data = json.loads(body)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


async def check_domain(domain: str) -> bool:
    """True when the site answers like a shortener API (JSON). Raises ShortenerError if unreachable."""
    _, body = await _get(f"https://{domain}/api")
    data = _json(body)
    return bool(data) and any(k in data for k in ("status", "message", "error", "shortenedUrl"))


async def shorten(domain: str, api_key: str, url: str) -> str:
    """Returns the short (ads) link for `url`."""
    api = f"https://{domain}/api?api={quote(api_key, safe='')}&url={quote(url, safe='')}"
    _, body = await _get(api)
    data = _json(body)
    if data is not None:
        short = data.get("shortenedUrl") or data.get("shortened_url") or data.get("short_url")
        if not short:
            message = str(data.get("message") or data.get("error") or "the website rejected the request")
            raise ShortenerError(message[:120].replace(api_key, "***"))
    else:
        short = body.strip()  # some sites answer with the plain link
    if not re.fullmatch(r"https?://\S{4,500}", short or ""):
        raise ShortenerError("the website sent an unexpected answer")
    return short
