"""Aiohttp client the bot uses to talk to the recommender service.

Deliberately dependency-free (no fastapi/pydantic imports): the bot process
posts plain dicts shaped like recommender/models.py — keep the shapes in
sync. The contract is graceful degradation everywhere:

- record_bg() is fire-and-forget and thread-safe (the voice after()
  callback runs in a worker thread). Telemetry must never break playback.
- rank()/pick_seed() return None when the service is unreachable or slow;
  the caller falls back to exactly today's autoplay behavior.
- After a failure the client backs off for DOWN_BACKOFF seconds, so a dead
  service costs ~nothing per fill. RECOMMENDER_URL="" disables it all.
"""

from __future__ import annotations

import asyncio
import time

import aiohttp

REQUEST_TIMEOUT = 1.5  # a fill must never hang on a slow recommender
DOWN_BACKOFF = 60.0    # skip calls for this long after a failure


class RecommenderClient:
    def __init__(self, loop: asyncio.AbstractEventLoop | None, base_url: str = ""):
        self.loop = loop
        self.base_url = (base_url or "").rstrip("/")
        self.enabled = bool(self.base_url)
        self._session: aiohttp.ClientSession | None = None
        self._down_until = 0.0
        self._pending: set = set()  # in-flight fire-and-forget futures

    # ------------------------------------------------------------ plumbing --

    def _healthy(self) -> bool:
        return self.enabled and time.time() >= self._down_until

    def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=REQUEST_TIMEOUT))
        return self._session

    async def _post(self, path: str, payload: dict) -> dict | None:
        """POST JSON. None on any failure — callers fall back, never crash."""
        if not self._healthy():
            return None
        try:
            sess = self._get_session()
            async with sess.post(f"{self.base_url}{path}", json=payload) as r:
                if r.status != 200:
                    # the service answered but rejected us: contract bug,
                    # stay loud (no backoff — it's our payload, not their uptime)
                    print(f"[recommender] {path} -> {r.status}", flush=True)
                    return None
                return await r.json()
        except Exception:
            if time.time() >= self._down_until:
                self._down_until = time.time() + DOWN_BACKOFF
                print(f"[recommender] {self.base_url} unreachable — "
                      f"autoplay falls back for {DOWN_BACKOFF:.0f}s", flush=True)
            return None

    async def aclose(self) -> None:
        if self._session is not None and not self._session.closed:
            await self._session.close()
        self._session = None

    # -------------------------------------------------------------- events --

    async def record(self, guild_id: int, ev_type: str, *, video_id: str,
                     title: str = "", uploader: str = "", duration: int = 0) -> None:
        """Record one listening-history event (play | skip | pick)."""
        await self._post("/v1/events", {
            "guild_id": guild_id, "type": ev_type, "video_id": video_id,
            "title": title[:200], "uploader": uploader[:200], "duration": duration,
        })

    def record_bg(self, guild_id: int, ev_type: str, *, video_id: str,
                  title: str = "", uploader: str = "", duration: int = 0) -> None:
        """Fire-and-forget record(): safe from the event loop thread AND
        from worker threads. Swallows everything."""
        if not self.enabled or not video_id or not uploader:
            return
        loop = self.loop
        if loop is None or loop.is_closed():
            return
        try:
            fut = asyncio.run_coroutine_threadsafe(
                self.record(guild_id, ev_type, video_id=video_id, title=title,
                            uploader=uploader, duration=duration), loop)
            self._pending.add(fut)
            fut.add_done_callback(self._pending.discard)
        except RuntimeError:
            pass

    async def wait_pending(self, timeout: float = 5.0) -> None:
        """Drain in-flight fire-and-forget events — used by the test harness
        and graceful shutdown so landed telemetry is observable."""
        for fut in list(self._pending):
            if fut.done():
                continue
            try:
                await asyncio.wait_for(asyncio.wrap_future(fut), timeout)
            except Exception:  # noqa: BLE001 — waiting is best-effort
                pass

    # ------------------------------------------------------- rank + choose --

    async def rank(self, guild_id: int, candidates: list[dict],
                   exclude_ids: list[str] | None = None) -> dict | None:
        """P4+P6: rank candidates (dicts shaped like models.Candidate).
        Returns the response dict, or None → caller keeps its own order."""
        if not candidates:
            return None
        return await self._post("/v1/rank", {
            "guild_id": guild_id, "candidates": candidates,
            "exclude_ids": exclude_ids or [],
        })

    async def pick_seed(self, guild_id: int, default_vid: str, default_title: str,
                        fill_count: int,
                        exclude_ids: list[str] | None = None) -> tuple[str, str, bool] | None:
        """P5: explore/exploit seed choice → (video_id, title, explored),
        or None → use the default seed."""
        out = await self._post("/v1/seed", {
            "guild_id": guild_id, "fill_count": fill_count,
            "default": {"video_id": default_vid, "title": default_title},
            "exclude_ids": exclude_ids or [],
        })
        if not out or not out.get("video_id"):
            return None
        return str(out["video_id"]), str(out.get("title") or ""), bool(out.get("explored"))
