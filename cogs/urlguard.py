"""Input guard for everything that ends up in yt-dlp.

yt-dlp's generic extractor fetches ANY http(s) URL. Left unchecked, that turns
/play, the panel Add box, the picker's /api/play and the unauthenticated
/api/search fallback into an SSRF primitive: the bot can be pointed at the LAN,
the docker network (e.g. the recommender sidecar) or a cloud metadata endpoint.

Two independent layers close it:

1. This module — a link is only accepted when it is a plain http(s) URL on a
   YouTube host; anything else that looks like a URL is refused up front with a
   user-safe message. Plain text is still a search.
2. cogs/youtube.py — yt-dlp itself is restricted to its YouTube extractors, so
   even a string that slipped past this check is never fetched by the generic
   extractor.

Pure stdlib on purpose: the web sidecar and the tests import it without
pulling in discord.py.
"""

from __future__ import annotations

import re
from urllib.parse import urlsplit

# Apex domains; every subdomain of these is accepted too (www., m., music., ...).
ALLOWED_DOMAINS = ("youtube.com", "youtu.be")

USER_MESSAGE = "Only YouTube links are supported — paste a youtube.com or youtu.be link, or type a search."

_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.\-]*://")
_HOST_RE = re.compile(r"^[a-z0-9](?:[a-z0-9.\-]*[a-z0-9])?$")


class UnsupportedSource(ValueError):
    """A link that is not an allowed YouTube URL. str(e) is safe to show users."""


def looks_like_url(query: str) -> bool:
    """True when the text is meant as a link rather than a search.

    Mirrors the bot's historical ``_is_url`` (starts with "http", or mentions a
    YouTube host) and additionally treats any ``scheme://`` string — file://,
    ftp://, gopher:// ... — as a link, so those are refused instead of searched.
    """
    s = (query or "").strip().lower()
    return bool(
        _SCHEME_RE.match(s)
        or s.startswith("http")
        or "youtube.com/" in s
        or "youtu.be/" in s
    )


def _host_allowed(host: str) -> bool:
    host = host.lower().rstrip(".")
    if not _HOST_RE.match(host):  # rejects non-ASCII (homograph) and odd characters
        return False
    return any(host == d or host.endswith("." + d) for d in ALLOWED_DOMAINS)


def is_allowed_url(url: str) -> bool:
    """True only for an http(s) URL whose host is YouTube.

    Rejects credentials in the authority (``https://youtube.com@evil.com``),
    non-default ports, control characters and look-alike hosts such as
    ``youtube.com.evil.com``. A scheme-less ``youtube.com/watch?v=...`` is
    judged as if it were https://.
    """
    s = (url or "").strip()
    if not s or any(ord(c) < 0x20 or ord(c) == 0x7F for c in s):
        return False
    if not _SCHEME_RE.match(s):
        s = "https://" + s.lstrip("/")
    try:
        parts = urlsplit(s)
        host = parts.hostname
        port = parts.port
    except ValueError:
        return False
    if parts.scheme.lower() not in ("http", "https"):
        return False
    if parts.username is not None or parts.password is not None:
        return False
    if port not in (None, 80, 443):
        return False
    return bool(host) and _host_allowed(host)


def require_allowed(query: str) -> str:
    """Return the stripped query if it is safe to hand to yt-dlp.

    Plain text (a search) passes through; a link must be an allowed YouTube
    URL, otherwise UnsupportedSource is raised.
    """
    q = (query or "").strip()
    if looks_like_url(q) and not is_allowed_url(q):
        raise UnsupportedSource(USER_MESSAGE)
    return q
