"""SSRF guard tests: cogs/urlguard.py + the yt-dlp extractor restriction.

Covers the three layers of the fix:
  * pure host allowlist (cogs/urlguard.py)
  * yt-dlp restricted to YouTube extractors (cogs/youtube.py) — verified against
    a REAL local HTTP server, with a positive control proving the server would
    otherwise be fetched
  * the unauthenticated GET /api/search route (web/server.py) refuses
    non-YouTube URLs before any backend / yt-dlp call

No external network access is needed.

Run:  python -m pytest tests/urlguard_test.py -q
"""
import asyncio
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = str(Path(__file__).resolve().parents[1])
if REPO not in sys.path:
    sys.path.insert(0, REPO)

from cogs.urlguard import (  # noqa: E402
    UnsupportedSource,
    is_allowed_url,
    looks_like_url,
    require_allowed,
)

ALLOWED = [
    "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
    "http://youtube.com/watch?v=dQw4w9WgXcQ",
    "https://m.youtube.com/watch?v=dQw4w9WgXcQ",
    "https://music.youtube.com/watch?v=dQw4w9WgXcQ&list=RDdQw4w9WgXcQ",
    "https://youtu.be/dQw4w9WgXcQ",
    "https://www.youtube.com/playlist?list=PLabc123",
    "https://WWW.YOUTUBE.COM/watch?v=dQw4w9WgXcQ",
    "https://www.youtube.com./watch?v=dQw4w9WgXcQ",  # trailing-dot FQDN
    "https://www.youtube.com:443/watch?v=dQw4w9WgXcQ",
    "youtube.com/watch?v=dQw4w9WgXcQ",  # scheme-less paste
    "  https://youtu.be/dQw4w9WgXcQ  ",
]

BLOCKED = [
    # internal targets
    "http://127.0.0.1:8770/v1/guilds/1",
    "http://localhost/admin",
    "http://169.254.169.254/latest/meta-data/",
    "http://[::1]/",
    "http://recommender:8770/v1/guilds/1",
    "http://10.0.0.5/",
    "http://192.168.1.1/",
    # other schemes
    "file:///etc/passwd",
    "ftp://example.com/x",
    "gopher://127.0.0.1:6379/_INFO",
    # look-alike hosts / parser tricks
    "https://youtube.com.evil.com/watch?v=dQw4w9WgXcQ",
    "https://evilyoutube.com/watch?v=dQw4w9WgXcQ",
    "https://youtube.com@evil.com/",
    "https://evil.com\\@youtube.com/",
    "https://youtube.com\\.evil.com/",
    "https://evil.com/?u=https://www.youtube.com/watch?v=dQw4w9WgXcQ",
    "https://evil.com/#youtube.com/",
    "https://youtube.com:8080/",
    "https://www.youtube.com:22/",
    "https://xn--youtub-3ra.com/",
    "https://yоutube.com/",  # Cyrillic о
    "https://www.youtube.com\t.evil.com/",
    "https://www.youtube.com\r\nHost: evil.com/",
    # text that is a link in disguise (no scheme) but not YouTube
    "evil.com/?x=youtube.com/",
    "evil.com/?x=youtu.be/abc",
    # bare "http..." text is treated as a (bad) link, not silently searched
    "https are cool",
]

SEARCH_TEXT = [
    "daft punk - one more time",
    "Artist: Title",
    "lofi hip hop radio",
    "ytsearch5:daft punk",
    "evil.com something",  # no scheme, no YouTube hint -> plain search
    "",
]


@pytest.mark.parametrize("url", ALLOWED)
def test_allowed_urls(url):
    assert is_allowed_url(url), url
    assert require_allowed(url) == url.strip()


@pytest.mark.parametrize("url", BLOCKED)
def test_blocked_urls(url):
    assert looks_like_url(url) or url.startswith("evil.com"), url
    assert not is_allowed_url(url), url
    if looks_like_url(url):
        with pytest.raises(UnsupportedSource):
            require_allowed(url)


@pytest.mark.parametrize("text", SEARCH_TEXT)
def test_plain_text_is_a_search(text):
    assert not looks_like_url(text)
    assert require_allowed(text) == text.strip()


def test_user_message_leaks_nothing():
    with pytest.raises(UnsupportedSource) as ei:
        require_allowed("http://169.254.169.254/latest/meta-data/")
    assert "169.254" not in str(ei.value)
    assert "YouTube" in str(ei.value)


# ---------------------------------------------------------------- yt-dlp layer


class _Counter(BaseHTTPRequestHandler):
    hits: list[str] = []

    def do_GET(self):  # noqa: N802
        type(self).hits.append(self.path)
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(b"<html><title>internal</title></html>")

    def log_message(self, *_a):
        pass


@pytest.fixture()
def local_server():
    _Counter.hits = []
    srv = HTTPServer(("127.0.0.1", 0), _Counter)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{srv.server_address[1]}/secret", _Counter.hits
    finally:
        srv.shutdown()
        srv.server_close()


def _extract(url: str, opts: dict):
    """Run yt-dlp; return None when it fails quietly (ignoreerrors=True, which
    the playlist/search option sets use) or let its DownloadError propagate."""
    import yt_dlp

    with yt_dlp.YoutubeDL(opts) as ydl:
        return ydl.extract_info(url, download=False)


def test_ytdlp_options_never_fetch_non_youtube(local_server):
    pytest.importorskip("yt_dlp")
    from cogs.youtube import get_ydl_opts

    url, hits = local_server
    for kwargs in ({}, {"flat": True}, {"playlist": True, "flat": True}, {"search_n": 3, "flat": True}):
        opts = get_ydl_opts(**kwargs)
        opts["socket_timeout"] = 3
        try:
            info = _extract(url, opts)
        except Exception:  # noqa: BLE001 — DownloadError: no suitable extractor
            info = None
        assert info is None, (kwargs, info)
    assert hits == [], f"yt-dlp contacted a non-YouTube host: {hits}"


def test_positive_control_generic_extractor_would_fetch(local_server):
    """Same server, restriction removed: it IS fetched. Guards the test above
    against passing vacuously (e.g. server unreachable)."""
    pytest.importorskip("yt_dlp")
    from cogs.youtube import get_ydl_opts

    url, hits = local_server
    opts = get_ydl_opts(flat=True)
    opts.pop("allowed_extractors")
    opts["socket_timeout"] = 3
    with pytest.raises(Exception):
        _extract(url, opts)  # "Unsupported URL" — but only after fetching it
    assert hits, "control failed: unrestricted yt-dlp did not reach the local server"


def test_ytdlp_options_keep_youtube_extractors():
    yt_dlp = pytest.importorskip("yt_dlp")
    from cogs.youtube import get_ydl_opts

    with yt_dlp.YoutubeDL(get_ydl_opts(flat=True)) as ydl:
        for url, key in [
            ("https://www.youtube.com/watch?v=dQw4w9WgXcQ", "Youtube"),
            ("https://youtu.be/dQw4w9WgXcQ", "Youtube"),
            ("https://www.youtube.com/playlist?list=PLabc123", "YoutubeTab"),
            ("https://music.youtube.com/watch?v=dQw4w9WgXcQ", "Youtube"),
            ("ytsearch3:daft punk", "YoutubeSearch"),
        ]:
            matched = [k for k, ie in ydl._ies.items() if ie.suitable(url)]
            assert key in matched, (url, matched)
        assert "Generic" not in ydl._ies


# ------------------------------------------------------------- HTTP route layer


def _run_search_route(query: str):
    """Hit the REAL web/server.py /api/search handler with a stub cog."""
    from aiohttp.test_utils import TestClient, TestServer

    import web.search as web_search
    from web.server import build_app

    calls = {"backend": 0, "resolve": 0}

    async def boom_backend(*_a, **_k):
        calls["backend"] += 1
        return [], ""

    async def boom_resolve(*_a, **_k):
        calls["resolve"] += 1
        raise AssertionError("yt-dlp resolver must not run")

    cog = SimpleNamespace(
        web_sessions={},
        bot=SimpleNamespace(user=object()),
        _resolve_input=boom_resolve,
    )

    async def go():
        orig = web_search.server_search
        web_search.server_search = boom_backend
        try:
            async with TestClient(TestServer(build_app(cog))) as client:
                resp = await client.get("/api/search", params={"q": query})
                return resp.status, await resp.json()
        finally:
            web_search.server_search = orig

    status, body = asyncio.run(go())
    return status, body, calls


@pytest.mark.parametrize(
    "q",
    [
        "http://127.0.0.1:8770/v1/guilds/1",
        "http://169.254.169.254/latest/meta-data/",
        "file:///etc/passwd",
        "https://youtube.com.evil.com/x",
    ],
)
def test_api_search_refuses_non_youtube_urls_before_any_outbound_call(q):
    pytest.importorskip("aiohttp")
    status, body, calls = _run_search_route(q)
    assert status == 400 and body["ok"] is False
    assert calls == {"backend": 0, "resolve": 0}


def test_api_search_still_allows_text_and_youtube_links():
    pytest.importorskip("aiohttp")
    for q in ("daft punk", "https://www.youtube.com/watch?v=dQw4w9WgXcQ"):
        status, _body, calls = _run_search_route(q)
        assert status != 400, q
        assert calls["backend"] == 1, q  # reached the normal search path
