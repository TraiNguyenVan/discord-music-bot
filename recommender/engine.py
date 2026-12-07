"""The pure recommendation engine — no HTTP, no I/O.

Implements the Phase 3 core (docs/PHASE3_PLAN.md):
- P4  skip-weighted uploader reputation from play/skip events
- P5  explore/exploit seeding over the user's pick history
- P6  mix-survivor ranking (lives / compilations / official channels)

Taste state is per-guild, updated incrementally by apply_event(), and
rebuilt from the sqlite event log on startup (store.py). All formulas and
constants come from the plan so the regression harness can reason about
them."""

from __future__ import annotations

import random
import time
from collections import deque
from dataclasses import dataclass, field

# P4 — skip-weighted uploader reputation (plan §P4)
MIN_SAMPLE = 2          # ignore the ratio until plays + skips reaches this
SKIP_RATIO_DEMOTE = 0.6  # apply uploader demotion after content-fit penalties
SKIP_RATIO_DROP = 0.9    # hard-drop above this …
SKIP_DROP_MIN = 3        # … but only with at least this many skips

# P5 — explore/exploit seeding (plan §P5)
EXPLORE_EVERY = 5   # every Nth fill escapes the freshest-seed rut
PICKS_MAX = 12      # user pick history size (plan: deque maxlen 12)

# P6 — mix-survivor ranking (plan §P6: _rank_search's heuristics applied to
# flat mix entries — no query, so no title-overlap term)
OFFICIAL_KEYS = ("official", "topic", "vevo")
LONG_DUR = 900         # hard long-penalty above this (2h compilations…)
MID_LONG_DUR = 720     # soft long-penalty above this
GOOD_DUR = (60, 720)   # the song sweet spot
ROOM_LONG_AVG = 600    # avg recent duration that marks a long-content room
ROOM_LONG_MIN = 600     # in long rooms, prefer entries at least this long
RECENT_DURATIONS_MAX = 10
LIVE_STATUSES = ("is_live", "is_upcoming")

# video-level exclusions: a track the room skipped (or just heard) is not
# re-suggested for a while — the bot's session played_ids only covers the
# current session; the service remembers across restarts.
SKIP_VIDEO_WINDOW = 7 * 86400    # skipped → excluded for a week
PLAYED_VIDEO_WINDOW = 12 * 3600  # played → excluded for half a day


@dataclass
class Event:
    """One listening-history fact, as the bot observed it."""

    guild_id: int
    type: str            # play | skip | pick
    video_id: str = ""
    title: str = ""
    uploader: str = ""
    duration: int = 0
    ts: float = 0.0      # 0 → time.time() when applied


@dataclass
class GuildTaste:
    """Per-guild listening signals, folded in by apply_event()."""

    events: int = 0     # listening-history events applied (retained ones)
    uploader_plays: dict[str, int] = field(default_factory=dict)
    uploader_skips: dict[str, int] = field(default_factory=dict)
    recent_durations: deque[int] = field(
        default_factory=lambda: deque(maxlen=RECENT_DURATIONS_MAX))
    last_skip_ts: dict[str, float] = field(default_factory=dict)   # video_id -> ts
    last_play_ts: dict[str, float] = field(default_factory=dict)   # video_id -> ts
    picks: deque[tuple[str, str, float]] = field(                   # (vid, title, ts)
        default_factory=lambda: deque(maxlen=PICKS_MAX))


@dataclass
class SeedChoice:
    video_id: str
    title: str
    explored: bool
    history_size: int


@dataclass
class RankOutcome:
    ranked: list[dict]   # candidates in serving order (dicts as posted)
    demoted: int
    dropped: int


class Engine:
    """In-memory taste state. The app owns one instance per process."""

    def __init__(self):
        self.guilds: dict[int, GuildTaste] = {}

    def taste(self, guild_id: int) -> GuildTaste:
        t = self.guilds.get(guild_id)
        if t is None:
            t = self.guilds[guild_id] = GuildTaste()
        return t

    # ------------------------------------------------------------- events --

    def apply_event(self, ev: Event) -> tuple[int, int]:
        """Fold one listening-history event into the guild's taste state.
        Returns the uploader's (plays, skips) after applying.

        Full plays also feed the recent-duration ring that decides whether
        the room plays long content (P6). `ts` is the event time —
        time.time() from the API, the stored timestamp on replay."""
        t = self.taste(ev.guild_id)
        t.events += 1
        if not ev.uploader:
            return 0, 0
        ts = ev.ts or time.time()
        if ev.type == "play":
            t.uploader_plays[ev.uploader] = t.uploader_plays.get(ev.uploader, 0) + 1
            if ev.duration > 0:
                t.recent_durations.append(ev.duration)
            if ev.video_id:
                t.last_play_ts[ev.video_id] = max(ts, t.last_play_ts.get(ev.video_id, 0.0))
        elif ev.type == "skip":
            t.uploader_skips[ev.uploader] = t.uploader_skips.get(ev.uploader, 0) + 1
            if ev.video_id:
                t.last_skip_ts[ev.video_id] = max(ts, t.last_skip_ts.get(ev.video_id, 0.0))
        elif ev.type == "pick":
            # the exploration pool (P5); consecutive repeats are deduped
            if ev.video_id and (not t.picks or t.picks[-1][0] != ev.video_id):
                t.picks.append((ev.video_id, ev.title, ts))
        return t.uploader_plays.get(ev.uploader, 0), t.uploader_skips.get(ev.uploader, 0)

    def uploader_stats(self, guild_id: int, uploader: str) -> tuple[int, int, float | None]:
        """(plays, skips, skip-ratio) — ratio is None with no samples."""
        t = self.guilds.get(guild_id)
        if t is None:
            return 0, 0, None
        p = t.uploader_plays.get(uploader, 0)
        s = t.uploader_skips.get(uploader, 0)
        return p, s, (s / (p + s)) if (p + s) else None

    def _verdict(self, guild_id: int, uploader: str) -> str | None:
        """P4 verdict for one uploader: 'drop' | 'demote' | None (fine)."""
        if not uploader:
            return None
        t = self.guilds.get(guild_id)
        if t is None:
            return None
        p = t.uploader_plays.get(uploader, 0)
        s = t.uploader_skips.get(uploader, 0)
        n = p + s
        if n < MIN_SAMPLE:
            return None
        score = s / n
        if score > SKIP_RATIO_DROP and s >= SKIP_DROP_MIN:
            return "drop"
        if score > SKIP_RATIO_DEMOTE:
            return "demote"
        return None

    # ------------------------------------------------------------ ranking --

    @staticmethod
    def _room_plays_long(t: GuildTaste) -> bool:
        """P6 heuristic: the room plays long content when recent listens
        average ≥ ROOM_LONG_AVG seconds."""
        return bool(t.recent_durations) and sum(t.recent_durations) / len(t.recent_durations) >= ROOM_LONG_AVG

    @staticmethod
    def _sort_key(c: dict, room_long: bool, demote: bool) -> tuple:
        """One comparator for the whole rank pass (plan §P6 + P4 fold).
        Lower sorts first; Python's stable sort preserves YouTube order
        for ties. Live and duration penalties precede uploader demotion,
        so a demoted uploader can still rank ahead of a live or poor-fit
        track from a healthy uploader."""
        live = 1 if c.get("live_status") in LIVE_STATUSES else 0
        dur = int(c.get("duration") or 0)
        if room_long:
            long_pen = 0
            dur_pen = 0 if dur == 0 or dur >= ROOM_LONG_MIN else 1
        else:
            long_pen = 2 if dur > LONG_DUR else (1 if dur > MID_LONG_DUR else 0)
            dur_pen = 0 if dur == 0 or GOOD_DUR[0] <= dur <= GOOD_DUR[1] else 1
        chan = (str(c.get("uploader") or "") + " " + str(c.get("title") or "")).lower()
        official = 1 if any(k in chan for k in OFFICIAL_KEYS) else 0
        return (live, long_pen, dur_pen, 1 if demote else 0, -official, -dur if dur else 0)

    def rank(self, guild_id: int, candidates: list[dict],
             exclude_ids: list[str] | None = None) -> RankOutcome:
        """P4+P6 in one pass: burned uploaders drop out, the rest sort by
        junk-penalties → uploader demotion → official channels → longer.
        Video-level exclusions come first: anything the caller excluded,
        the room skipped recently, or the room just heard is dropped."""
        t = self.taste(guild_id)
        room_long = self._room_plays_long(t)
        now = time.time()
        exclude = set(exclude_ids or ())
        scored: list[tuple[tuple, dict]] = []
        demoted = dropped = 0
        for c in candidates:
            vid = str(c.get("video_id") or "")
            if vid and (vid in exclude
                        or now - t.last_skip_ts.get(vid, 0.0) < SKIP_VIDEO_WINDOW
                        or now - t.last_play_ts.get(vid, 0.0) < PLAYED_VIDEO_WINDOW):
                dropped += 1
                continue
            verdict = self._verdict(guild_id, str(c.get("uploader") or ""))
            if verdict == "drop":
                dropped += 1
                continue
            is_demoted = verdict == "demote"
            demoted += 1 if is_demoted else 0
            scored.append((self._sort_key(c, room_long, is_demoted), c))
        scored.sort(key=lambda kv: kv[0])
        return RankOutcome([c for _k, c in scored], demoted, dropped)

    # -------------------------------------------------------- explore/exploit --

    def choose_seed(self, guild_id: int, fill_count: int,
                    default_vid: str, default_title: str,
                    exclude_ids: list[str] | None = None) -> SeedChoice:
        """P5: pick the seed for the next autoplay fill. 4 of 5 fills
        exploit the freshest taste signal (the bot's default candidate);
        every EXPLORE_EVERY-th fill instead seeds from a past user pick,
        so the engine escapes its own recs-of-recs rut.

        fill_count = successful fills so far; the exploration check is
        (fill_count + 1) % EXPLORE_EVERY == 0 — i.e. the 5th, 10th, …
        fill explores (plan test recipe: fill_count=EXPLORE_EVERY-1 →
        explore; fill_count=0 → default)."""
        t = self.taste(guild_id)
        default = SeedChoice(default_vid, default_title, False, len(t.picks))
        if (fill_count + 1) % EXPLORE_EVERY != 0:
            return default
        exclude = set(exclude_ids or ())
        qualifying: list[tuple[str, str]] = []
        seen: set[str] = set()
        for vid, title, _ts in reversed(t.picks):  # freshest first
            if vid == default_vid or vid in exclude or vid in seen:
                continue
            seen.add(vid)
            qualifying.append((vid, title))
        if len(qualifying) < 2:
            return default
        vid, title = random.choice(qualifying)
        return SeedChoice(vid, title, True, len(t.picks))

    # ------------------------------------------------------------ observability --

    def stats(self, guild_id: int) -> dict:
        """Snapshot for GET /v1/guilds/{id}: event count, uploader table
        (most-sampled first), pick history (newest first)."""
        t = self.guilds.get(guild_id)
        if t is None:
            return {"events": 0, "uploaders": [], "picks": []}
        uploaders = []
        for name in set(t.uploader_plays) | set(t.uploader_skips):
            p, s, score = self.uploader_stats(guild_id, name)
            uploaders.append({"uploader": name, "plays": p, "skips": s,
                              "score": score if score is not None else 0.0})
        uploaders.sort(key=lambda u: (-(u["plays"] + u["skips"]), u["uploader"]))
        picks = [{"video_id": vid, "title": title} for vid, title, _ts in reversed(t.picks)]
        return {"events": t.events, "uploaders": uploaders, "picks": picks}

    def reset(self, guild_id: int) -> None:
        """Forget everything about a guild (privacy wipe)."""
        self.guilds.pop(guild_id, None)
