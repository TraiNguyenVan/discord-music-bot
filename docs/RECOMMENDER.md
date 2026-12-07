# Recommendation engine (`recommender/`)

Phase 3's learning autoplay, shipped as a standalone FastAPI service. The
bot records the room's listening history and asks the engine to shape
autoplay fills. It implements the core of `docs/PHASE3_PLAN.md`:

| Plan item | What landed |
|---|---|
| **P4** skip-weighted reputation | Play and skip events shape each uploader's skip ratio. Ratios above 60% demote; ratios above 90% with at least 3 skips hard-drop. Skipped videos are excluded for a week and played videos for 12 hours. |
| **P5** explore/exploit seeding | 4 of 5 fills exploit the freshest seed; every 5th fill seeds from a random past user pick (≥2 qualifying picks required, dry seeds excluded). |
| **P6** survivor ranking | Penalize live streams and long compilations (unless the room plays long content, with a recent average ≥600s), apply uploader demotion after live and duration-fit penalties, then prefer official channels and longer durations. |

The shipped UX includes the 🚫 **Nothing like this** action, seed lineage in
queue rows, and a buffer-depth control. The uploader filter lasts while the
guild's music state remains in memory, including across `/stop` and `/leave`.

## Architecture

```
bot (cogs/music.py)                    recommender service
  _note_user_seed ── pick ──┐
  _after clean finish ─play─┤           app.py      FastAPI endpoints
  _do_skip/_remove_at ─skip─┼─HTTP──▶   engine.py   pure fold: events → taste state
  _do_notthis ──── skip ×N ─┤           store.py    sqlite event log (source of truth)
  _autoplay_fill ◀──rank/seed────────
```

Skip-event sources: an explicit `/skip` (either branch), removing an
autoplay track (`/remove`, web remove — the room rejected a suggestion),
and the 🚫 **Nothing like this** button, which counts as one skip for the
audible rejection plus one per swept queued track of the same channel — an
explicit "no" is the strongest signal the room can send.

- The **event log is the source of truth**. Taste state is a pure fold of
  the events (`engine.apply_event`), rebuilt from the log on startup —
  restarts forget nothing.
- The bot talks to it via `recommender/client.py` (aiohttp, no fastapi
  imports). Events are fire-and-forget and thread-safe (the voice `after()`
  callback runs in a worker thread); `rank`/`pick_seed` await a ≤1.5s
  answer.
- **Failure contract:** if the service is down (or `RECOMMENDER_URL` is
  empty), the client backs off 60s and every caller falls back to exactly
  the pre-Phase-3 autoplay behavior. A dead recommender is never an
  autoplay outage.
- Ranking checks recent video exclusions first. It then prioritizes live
  status and duration fit, uploader demotion, official-channel preference,
  and duration. Duration and live penalties can place a healthy uploader's
  track after a demoted uploader's track. Python's stable sort keeps
  YouTube's order for ties.

## API

| Method & path | Body → Response |
|---|---|
| `POST /v1/events` | `{guild_id, type: play\|skip\|pick, video_id, title?, uploader?, duration?}` → `{ok, plays, skips, score}` (the uploader's totals after the event) |
| `POST /v1/rank` | `{guild_id, candidates: [{video_id, title?, uploader?, duration?, live_status?}], exclude_ids?}` → `{ranked: [...], demoted, dropped}` — survivors in serving order; `exclude_ids`, recently-skipped (7d) and recently-played (12h) videos are dropped |
| `POST /v1/seed` | `{guild_id, fill_count, default: {video_id, title}, exclude_ids?}` → `{video_id, title, explored, history_size}` — `explored: true` means the fill should use the returned past pick instead of the default |
| `GET /v1/guilds/{id}` | → `{events, uploaders: [{uploader, plays, skips, score}], picks: [{video_id, title}]}` (newest first) |
| `DELETE /v1/guilds/{id}` | → `{ok, events}` — privacy wipe: forgets the guild |
| `GET /healthz` | → `{ok: true}` |

`fill_count` is the bot's count of successful fills so far; the exploration
check is `(fill_count + 1) % EXPLORE_EVERY == 0`, i.e. the 5th, 10th… fill
explores (plan §P5 test recipe: `fill_count = EXPLORE_EVERY - 1` explores,
`0` exploits).

## Configuration

| Env var | Where | Default | Meaning |
|---|---|---|---|
| `RECOMMENDER_URL` | bot | *(empty = off)* | Service base URL, e.g. `http://127.0.0.1:8770` |
| `RECOMMENDER_DB` | service | `data/recommender.db` | sqlite event log path |
| `RECOMMENDER_RETENTION_DAYS` | service | `90` | Events older than this are pruned at startup (`0` = keep forever) |

## Privacy

The log stores guild id, video id/title/uploader, duration and a timestamp —
**no Discord user ids**. Retention prunes old events on startup;
`DELETE /v1/guilds/{id}` wipes a room immediately (both the log and the
in-memory state). `/stop` and `/leave` in Discord do **not** wipe history —
taste is meant to persist; wipe via the API if you want a fresh start.

## Running

```sh
# with the bot (compose starts both and wires RECOMMENDER_URL)
docker compose up --build -d

# standalone, dev loop
fastapi dev recommender/main.py            # reload + docs UI

# standalone, production
fastapi run recommender/main.py --host 0.0.0.0 --port 8770
# or: uvicorn recommender.main:app --host 0.0.0.0 --port 8770
```

Logs to watch: `[recommender] replayed N events …` on startup, and on the
bot side `[event] autoplay-rank demoted=… dropped=…` and
`[event] autoplay-explore seed=…` — the learning is observable.

## Tests

- `tests/recommender_test.py` — Seam A: the real app over a real sqlite
  file via TestClient. P4/P6 formulas, P5 exploration, video exclusions,
  persistence replay, retention, wipe.
- `tests/queue_sim.py` S19–S26 — Seam B: the real bot + real client + real
  service over real HTTP. Telemetry flows (one event per interaction),
  skip-streak demotion end-to-end, explore/exploit fill seeds, junk
  ranking, the service-down fallback (identical to pre-Phase-3 behavior),
  and the UX layer: 🚫 not-this (skip + session ban + sweep), seed lineage
  in `/queue` + web payloads, and the buffer-depth knob.

```sh
python3 -m venv /tmp/simvenv
/tmp/simvenv/bin/pip install "discord.py>=2.4.0" yt-dlp PyNaCl "fastapi[standard]" pytest httpx
/tmp/simvenv/bin/python -m pytest tests/recommender_test.py -q
/tmp/simvenv/bin/python tests/queue_sim.py
```
