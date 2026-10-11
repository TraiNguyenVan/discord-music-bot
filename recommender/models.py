"""API contract for the recommender service (Pydantic).

recommender/client.py (used by the bot) stays dependency-free and posts
plain dicts shaped like these models — the shapes must stay in sync."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, Field

VideoId = Annotated[str, Field(min_length=1, max_length=64)]
Uploader = Annotated[str, Field(max_length=200)]


class EventIn(BaseModel):
    guild_id: int = Field(ge=0)
    type: Literal["play", "skip", "pick"]
    video_id: VideoId
    title: str = ""
    uploader: Uploader = ""
    duration: int = Field(default=0, ge=0)


class EventOut(BaseModel):
    ok: bool
    plays: int
    skips: int
    score: float


class Candidate(BaseModel):
    video_id: VideoId
    title: str = ""
    uploader: Uploader = ""
    duration: int = Field(default=0, ge=0)
    live_status: str | None = None


class RankIn(BaseModel):
    guild_id: int = Field(ge=0)
    candidates: list[Candidate]
    exclude_ids: list[VideoId] = Field(default_factory=list)


class RankOut(BaseModel):
    ranked: list[Candidate]
    demoted: int
    dropped: int


class SeedCandidate(BaseModel):
    video_id: VideoId
    title: str = ""


class SeedIn(BaseModel):
    guild_id: int = Field(ge=0)
    fill_count: int = Field(default=0, ge=0)
    default: SeedCandidate
    exclude_ids: list[VideoId] = Field(default_factory=list)


class SeedOut(BaseModel):
    video_id: str
    title: str
    explored: bool
    history_size: int


class UploaderStats(BaseModel):
    uploader: str
    plays: int
    skips: int
    score: float


class GuildStatsOut(BaseModel):
    events: int
    uploaders: list[UploaderStats]
    picks: list[SeedCandidate]


class WipeOut(BaseModel):
    ok: bool
    events: int
