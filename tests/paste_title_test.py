#!/usr/bin/env python3
"""Unit checks for pasted-link metadata resolution (no network).

Covers the server-side half of the fix: the placeholder detector, the
Piped/Invidious/oEmbed normalizers, and the metadata race.

Run:

    python3 tests/paste_title_test.py

Exit code 0 = all checks green.
"""
import asyncio
import sys
from pathlib import Path

REPO = str(Path(__file__).resolve().parents[1])
sys.path.insert(0, REPO)

import web.search as search  # noqa: E402
from web.server import _placeholder_title  # noqa: E402

CHECKS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    CHECKS.append((name, ok, detail))
    tail = f" — {detail}" if detail and not ok else ""
    print(f"  {'ok ' if ok else 'FAIL'}  {name}{tail}", flush=True)


class FakeResponse:
    def __init__(self, body, status=200):
        self.body = body
        self.status = status

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False

    async def json(self):
        return self.body


class FakeSession:
    """Minimal aiohttp.ClientSession stand-in: routes by URL."""

    def __init__(self, routes: dict[str, dict]):
        self.routes = routes
        self.calls: list[str] = []

    def get(self, url, params=None, timeout=None):  # noqa: ARG002
        self.calls.append(url)
        body = self.routes.get(url)
        return FakeResponse(body if body is not None else {}, 200 if body is not None else 404)


VID = "qcnd4-vqaQ8"


async def main() -> int:
    check("placeholder 'YouTube video <id>' is detected",
          _placeholder_title(f"YouTube video {VID}", VID))
    check("placeholder 'Unknown title' / empty is detected",
          _placeholder_title("Unknown title", VID) and _placeholder_title("", VID))
    check("a real title is not a placeholder",
          not _placeholder_title("VÌ SAO TÔI LÀ GAY - ĐỖ TÚ TÀI", VID))

    meta = await search._meta_one(
        search.OEMBED_BACKEND, VID,
        FakeSession({"https://www.youtube.com/oembed": {
            "title": "OEmbed Title", "author_name": "OEmbed Channel",
        }}),
    )
    _base, items, note = meta
    check("oEmbed normalizes title + uploader",
          items and items[0]["title"] == "OEmbed Title"
          and items[0]["uploader"] == "OEmbed Channel" and note == "",
          f"items={items} note={note}")

    piped_url = f"https://piped.example/streams/{VID}"
    _base, items, note = await search._meta_one(
        {"url": "https://piped.example", "kind": "piped"}, VID,
        FakeSession({piped_url: {"title": "Piped Title", "uploader": "Piped Channel", "duration": 213}}),
    )
    check("Piped /streams normalizes title, uploader, duration",
          items and items[0]["title"] == "Piped Title"
          and items[0]["uploader"] == "Piped Channel"
          and items[0]["duration"] == 213 and note == "",
          f"items={items} note={note}")

    inv_url = f"https://inv.example/api/v1/videos/{VID}"
    _base, items, note = await search._meta_one(
        {"url": "https://inv.example", "kind": "invidious"}, VID,
        FakeSession({inv_url: {"title": "Invidious Title", "author": "Inv Channel", "lengthSeconds": 240}}),
    )
    check("Invidious /videos normalizes title, author, duration",
          items and items[0]["title"] == "Invidious Title"
          and items[0]["uploader"] == "Inv Channel"
          and items[0]["duration"] == 240 and note == "",
          f"items={items} note={note}")

    old = search.backends
    search.backends = lambda: [{"url": "https://piped.example", "kind": "piped"}]
    try:
        race_session = FakeSession({
            piped_url: {"title": "Piped Title", "uploader": "Piped Channel", "duration": 213},
            "https://www.youtube.com/oembed": {"title": "OEmbed Title", "author_name": "OEmbed Channel"},
        })
        vid_meta = await search.server_video(VID, race_session)
        check("server_video races instances + oEmbed and returns a resolved title",
              bool(vid_meta) and vid_meta["videoId"] == VID
              and vid_meta["title"] in ("Piped Title", "OEmbed Title"),
              f"video={vid_meta}")
        check("server_video rejects a malformed id before any fetch",
              await search.server_video("short", FakeSession({})) is None)
    finally:
        search.backends = old

    failed = [c for c in CHECKS if not c[1]]
    print(f"\n{len(CHECKS) - len(failed)}/{len(CHECKS)} checks green", flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
