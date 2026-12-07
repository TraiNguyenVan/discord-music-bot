# Phase 3 — Smarter autoplay: shipped implementation notes

> Status: **shipped, all of it.** The core (P4 skip-weighted reputation, P5
> explore/exploit, P6 survivor ranking) runs as the standalone `recommender/`
> FastAPI service — see **docs/RECOMMENDER.md** for the contract and
> `recommender/engine.py` for the formulas. The UX layer (below) shipped in
> the bot + web picker: every item landed with a scenario in the
> `tests/queue_sim.py` harness (S19–S26).
>
> This document records the shipped design, implementation, and test scenarios.
> The non-goals section records decisions that remain out of scope.

## Current architecture (phases 1–2 + recommender core, shipped)

- **Two-segment queue** (`cogs/music.py`): `GuildState.user_queue` +
  `auto_queue`; `pop_head()` = user first, `peek_head()`, `qtotal`.
- **Autoplay engine**: `_autoplay_check(reason)` is the single brain, called
  from every mutation (advance/drain/add/remove/clear/toggle/loop change).
  Fills slice to the room's buffer depth (`st.auto_target` — the knob) when
  the buffer drops below `AUTO_TOPUP_AT = 3`; hard cap `AUTO_MAX = 16`
  (oldest dropped first).
- **Seeding** (`_pick_seed`): fresh user pick (30-min `USER_SEED_WINDOW`) →
  current track → last played → stale user pick; `dry_seeds` are skipped and
  rotate after `AUTO_DRY_RETRY_DELAY`.
- **Fetches**: `_get_mix_entries(seed)` caches the RD-mix listing per seed
  (`MIX_CACHE_TTL` 30 min, `MIX_CACHE_MAX` 32). Failures retry on
  `AUTO_RETRY_DELAYS = (30, 60, 120)` via `auto_retry_task`.
- **Dedupe**: `_filter_auto_candidates()` is the only gate for auto-path
  additions (drops seed/queued/played/intra-batch dupes, session-banned
  channels, and stamps `seeded_from` lineage).
- **Recommender hooks**: events fire at the choke points — `_after` clean
  finish → play, `_do_skip` (both branches) → skip, `_remove_at` on
  autoplay rows → skip, `_note_user_seed` → pick, `_do_notthis` → skip for
  the current track + one per swept queue track — and `_autoplay_fill`
  consults `/v1/seed` before fetching and `/v1/rank` before slicing.
  `st.fill_count` ticks per successful fill (the exploration clock).
  Service unreachable or `RECOMMENDER_URL` unset → every hook no-ops and
  autoplay behaves exactly as before (S23).
- **Safety**: fills re-validate idleness at insertion time (never hijack a
  playing/paused player); `auto_status` (`ok|finding|retrying|dry`) is shown
  on the panel; `last_played` survives `/stop` for bootstrap.
- Loops own the queue: `loop=track` and `loop=queue` suspend autoplay;
  `loop=queue` rotates within the track's own segment.

## UX — make the learning visible and actionable (shipped)

1. **🚫 Nothing like this** (`_do_notthis`, wired to the panel's row-2
   danger button `music:notthis`, the web picker's red Ban button in the
   mode cluster, and the `notthis` web action):
   - skips the current track (the skip event feeds P4 across restarts),
   - filters its channel from autoplay **suggestions** while the guild's
     music state remains in memory, including after `/stop` and `/leave`
     (`st.uploader_ban` hard-dropped in `_filter_auto_candidates` — manual
     adds still work, like `played_ids`),
   - sweeps that channel's queued autoplay tracks (each counts as a skip,
     same rule as `/remove`; user picks are never touched),
   - tops the buffer back up. No confirm dialog: nothing user-authored is
     destroyed, the filter lasts while the music cog remains loaded, and the
     visible state change (skip + sweep) is the feedback. → S24
2. **Seed lineage** (`Track.seeded_from`, stamped by
   `_filter_auto_candidates` with the seed's title — the *explored* seed
   when P5 swaps it): rendered as `— 🔮 Autoplay (mix of "Song B")` in
   `/queue` (`_queue_lines`), and as `Autoplay · mix of "Song B" · 3:20` in
   the web picker's queue rows (`seeded_from` field in `web_queue_page` +
   the now snapshot, additive). → S25 + S21c
3. **Autoplay buffer knob** (`AUTO_MODES = {"chill": 4, "normal": 8,
   "marathon": 16}`, `GuildState.auto_target`): `/autoplay depth:` choices
   (+ panel button stays on/off and labels the mode: `ON — marathon (16)`),
   the web picker's queue sheet carries a three-segment depth control
   (active segment green, `aria-pressed`), `_autoplay_fill` slices to
   `st.auto_target`. → S26

## Non-goals

- **Per-user taste profiles** — decided against, not deferred: the queue is a
  shared room, so taste stays room-wide. Per-user profiles would also mean
  storing Discord user ids in the recommender's event log, which the
  privacy design (docs/RECOMMENDER.md) deliberately avoids.
- Two "revisit later" ideas were closed by the shipped design and dropped:
  multi-seed blending (P5 exploration + dry-rotation already diversify
  seeding, at half the fetch cost) and weighted not-this events. The action
  filters the uploader immediately in guild memory and records a skip for
  the current track and each swept autoplay track. Persistent ranking still
  depends on the room's accumulated play and skip history.

## How to test

Harness: `tests/queue_sim.py` — every queue/autoplay change lands with a
scenario there. Phase 3's shipped scenarios:

- **S19** telemetry: pick/play/skip/remove events reach the service, one per
  interaction, nothing double-fired.
- **S20** P4: a skip streak burns the uploader out of the next fill.
- **S21** P5: the 5th fill explores a past pick, the 6th exploits; the
  explored fill's tracks carry the explored seed's lineage.
- **S22** P6: junk-heavy mixes rank sane tracks first, nothing lost.
- **S23** fallback: service unreachable → autoplay behaves exactly as before.
- **S24** not-this: skip + session ban + buffer sweep + recommender taste;
  the ban holds across later fills.
- **S25** lineage: `seeded_from` on autoplay rows only, rendered in
  `/queue` + web payloads.
- **S26** knob: marathon fills to 16, chill back to 4, panel label shows
  the mode, unknown depths rejected.

```sh
python3 -m venv /tmp/simvenv && /tmp/simvenv/bin/pip install "discord.py>=2.4.0" yt-dlp PyNaCl "fastapi[standard]" pytest httpx
/tmp/simvenv/bin/python tests/queue_sim.py           # 50 checks
/tmp/simvenv/bin/python -m pytest tests/recommender_test.py -q
(cd frontend && npm ci && npx vitest run)             # incl. phase3-ux.test.tsx
```
