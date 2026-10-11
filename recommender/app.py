"""FastAPI application factory.

The engine is stateful (per-guild taste stats folded from the sqlite event
log at startup), so apps are built via create_app(db_path) instead of a
module-level singleton — tests and the Docker service each pass their own
database file.

Endpoints (contract in docs/RECOMMENDER.md):
  POST   /v1/events           record a play / skip / pick
  POST   /v1/rank             order + filter autoplay candidates (P4 + P6)
  POST   /v1/seed             explore/exploit seed choice (P5)
  GET    /v1/guilds/{id}      stats snapshot (observability)
  DELETE /v1/guilds/{id}      privacy wipe
"""

from __future__ import annotations

import asyncio
import os
import time
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Annotated

from fastapi import FastAPI, Path as PathParam

from .engine import Engine, Event
from .models import (Candidate, EventIn, EventOut, GuildStatsOut, RankIn,
                     RankOut, SeedIn, SeedOut, WipeOut)
from .store import Store

DEFAULT_RETENTION_DAYS = 90.0


def _retention_days(explicit: float | None) -> float:
    if explicit is not None:
        return explicit
    try:
        return float(os.getenv("RECOMMENDER_RETENTION_DAYS", DEFAULT_RETENTION_DAYS))
    except ValueError:
        return DEFAULT_RETENTION_DAYS


def create_app(db_path: str | Path = "data/recommender.db",
               retention_days: float | None = None) -> FastAPI:
    engine = Engine()
    retention = _retention_days(retention_days)
    state = SimpleNamespace(store=None)  # set in lifespan

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        store = await asyncio.to_thread(Store, db_path)
        pruned = await asyncio.to_thread(store.prune, retention)
        events = await asyncio.to_thread(store.load_events)
        for ev in events:
            engine.apply_event(ev)
        state.store = store
        print(f"[recommender] replayed {len(events)} events from {db_path}"
              + (f" (pruned {pruned} expired)" if pruned else ""), flush=True)
        try:
            yield
        finally:
            state.store = None
            await asyncio.to_thread(store.close)

    app = FastAPI(title="music-bot recommender", version="1.0.0", lifespan=lifespan)

    @app.get("/healthz")
    async def healthz() -> dict[str, bool]:
        return {"ok": True}

    @app.post("/v1/events", response_model=EventOut)
    async def record_event(ev_in: EventIn) -> EventOut:
        ev = Event(guild_id=ev_in.guild_id, type=ev_in.type, video_id=ev_in.video_id,
                   title=ev_in.title, uploader=ev_in.uploader,
                   duration=ev_in.duration, ts=time.time())
        plays, skips = engine.apply_event(ev)
        if state.store is not None:
            await asyncio.to_thread(state.store.append, ev)
        n = plays + skips
        return EventOut(ok=True, plays=plays, skips=skips, score=skips / n if n else 0.0)

    @app.post("/v1/rank", response_model=RankOut)
    async def rank_candidates(req: RankIn) -> RankOut:
        out = engine.rank(req.guild_id, [c.model_dump() for c in req.candidates],
                          req.exclude_ids)
        return RankOut(
            ranked=[Candidate.model_validate(d) for d in out.ranked],
            demoted=out.demoted,
            dropped=out.dropped,
        )

    @app.post("/v1/seed", response_model=SeedOut)
    async def choose_seed(req: SeedIn) -> SeedOut:
        choice = engine.choose_seed(req.guild_id, req.fill_count,
                                    req.default.video_id, req.default.title,
                                    req.exclude_ids)
        return SeedOut(video_id=choice.video_id, title=choice.title,
                       explored=choice.explored, history_size=choice.history_size)

    @app.get("/v1/guilds/{guild_id}", response_model=GuildStatsOut)
    async def guild_stats(guild_id: Annotated[int, PathParam(ge=0)]) -> GuildStatsOut:
        return GuildStatsOut.model_validate(engine.stats(guild_id))

    @app.delete("/v1/guilds/{guild_id}", response_model=WipeOut)
    async def wipe_guild(guild_id: Annotated[int, PathParam(ge=0)]) -> WipeOut:
        engine.reset(guild_id)
        gone = await asyncio.to_thread(state.store.delete_guild, guild_id) \
            if state.store is not None else 0
        return WipeOut(ok=True, events=gone)

    return app
