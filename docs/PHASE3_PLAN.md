# Phase 3 — Smarter autoplay: learning, ranking, UX

> Status: **core shipped** — P4 (skip-weighted uploader reputation), P5
> (explore/exploit seeding) and P6 (survivor ranking) run as the standalone
> `recommender/` FastAPI service; the bot feeds it listening history
> (play/skip/pick events) and consults it on every autoplay fill, with a
> graceful fallback to the pre-Phase-3 behavior when it's down. See
> **docs/RECOMMENDER.md** for the API contract and `recommender/engine.py`
> for the formulas. The original P4/P5/P6 spec sections that lived here
> described an in-process shape the service deliberately diverged from
> (engine behind HTTP, `fill_count` stays bot-side, sqlite event log
> instead of session-only state) — the shipped behavior is documented
> where it lives.
>
> **What's left: the UX section below.** Every item must land with a new
> scenario in the `tests/queue_sim.py` harness (S19–S23 are the landed
> recommender ones).

## Current architecture (phases 1–2 + recommender core, shipped)

- **Two-segment queue** (`cogs/music.py`): `GuildState.user_queue` +
  `auto_queue`; `pop_head()` = user first, `peek_head()`, `qtotal`.
- **Autoplay engine**: `_autoplay_check(reason)` is the single brain, called
  from every mutation (advance/drain/add/remove/clear/toggle/loop change).
  Fills slice to `AUTO_BUFFER_TARGET = 8` when the buffer drops below
  `AUTO_TOPUP_AT = 3`; hard cap `AUTO_MAX = 16` (oldest dropped first).
- **Seeding** (`_pick_seed`): fresh user pick (30-min `USER_SEED_WINDOW`) →
  current track → last played → stale user pick; `dry_seeds` are skipped and
  rotate after `AUTO_DRY_RETRY_DELAY`.
- **Fetches**: `_get_mix_entries(seed)` caches the RD-mix listing per seed
  (`MIX_CACHE_TTL` 30 min, `MIX_CACHE_MAX` 32). Failures retry on
  `AUTO_RETRY_DELAYS = (30, 60, 120)` via `auto_retry_task`.
- **Dedupe**: `_filter_auto_candidates()` is the only gate for auto-path
  additions (drops seed/queued/played/intra-batch dupes).
- **Recommender hooks** (Phase 3 core): events fire at the choke points —
  `_after` clean finish → play, `_do_skip` (both branches) → skip,
  `_remove_at` on autoplay rows → skip, `_note_user_seed` → pick — and
  `_autoplay_fill` consults `/v1/seed` before fetching and `/v1/rank`
  before slicing. `st.fill_count` ticks per successful fill (the
  exploration clock). Service unreachable or `RECOMMENDER_URL` unset →
  every hook no-ops and autoplay behaves exactly as before (S23).
- **Safety**: fills re-validate idleness at insertion time (never hijack a
  playing/paused player); `auto_status` (`ok|finding|retrying|dry`) is shown
  on the panel; `last_played` survives `/stop` for bootstrap.
- Loops own the queue: `loop=track` and `loop=queue` suspend autoplay;
  `loop=queue` rotates within the track's own segment.

## UX — make the learning visible and actionable (remaining work)

1. **"🚫 Nothing like this" button** on the panel (row 2):
   - New fixed `custom_id="music:notthis"` in `MusicPanelView` (persistent
     view is re-registered in `setup()`; `_update_panel` attaches a fresh view
     on every edit, so the button appears on existing panels after the next
     panel update).
   - Handler: seed-blacklists the current track's uploader for the session
     (`st.uploader_ban: set[str]` checked in `_filter_auto_candidates` as a
     hard drop) **and** performs the same skip as `_do_skip`. The ban covers
     this session; the skip itself also lands as a taste event, so the
     recommender's P4 learns from it across restarts.
   - Mirror as a web action `"notthis"` in `web_control` (add to the allowed
     set in `web/server.py`), and a "Queue" item button in `web_queue_page`
     output if the web UI wants it.
2. **Seed lineage in `/queue`**: `Track.seeded_from: str = ""`, set in
   `_filter_auto_candidates` (needs the seed's title passed in — it already
   receives `seed_id`; pass `seed_title` from callers). Render as
   `… — 🔮 Autoplay (mix of "Song B")` in `/queue`, the panel queue button,
   and `web_queue_page` items (`"seeded_from"` field, additive for the web UI).
3. **Autoplay buffer knob**: `AUTO_MODES = {"chill": 4, "normal": 8, "marathon": 16}`;
   `GuildState.auto_target: int = AUTO_BUFFER_TARGET`. `/autoplay` gains
   choices `chill|normal|marathon` (plus the existing on/off/toggle);
   `_autoplay_fill` uses `st.auto_target` instead of the constant. Panel
   button stays a plain on/off toggle; show the mode in the Autoplay label
   (e.g. `ON — marathon (16)`).

## Non-goals / later ideas

- Multi-seed blending (interleave two mixes per fill) — costs an extra
  fetch per fill; revisit only if exploration doesn't diversify enough.
- `/autoplay` per-user profiles — the queue is a shared room, keep it room-wide.
- Making the 🚫 button teach the engine more strongly than a normal skip
  (e.g. a weighted skip event) — revisit if P4's 1:1 skip weighting feels
  too slow to respond.

## How to test (required per item)

Harness: `tests/queue_sim.py`. Run:

```sh
python3 -m venv /tmp/simvenv && /tmp/simvenv/bin/pip install "discord.py>=2.4.0" yt-dlp PyNaCl "fastapi[standard]"
/tmp/simvenv/bin/python tests/queue_sim.py
```

The Phase 3 core landed as S19–S23 (telemetry flow, skip-streak demotion,
explore/exploit, junk ranking, service-down fallback). New scenarios for the
remaining items:

- **Not-this button**: 3 autoplay tracks from uploader X queued; press the
  button (call the web action or panel callback path) → current skipped,
  X's remaining tracks gone from the queue, X absent from the next fill
  (and X's skip count up in the recommender stats).
- **Knob**: set marathon → fill brings the buffer to 16; chill → 4.
