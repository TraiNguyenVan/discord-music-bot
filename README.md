# Discord Music Bot

A resilient Discord music bot — slash commands + persistent panel, YouTube via `yt-dlp` → `FFmpeg` → voice. Built for the real world: DNS stalls, voice drops, IPv6 blackholes, and users who double-tap skip.

![Python](https://img.shields.io/badge/python-3.13-blue)
![discord.py](https://img.shields.io/badge/discord.py-2.7-5865F2)
![yt-dlp](https://img.shields.io/badge/yt--dlp-latest-red)
![Docker](https://img.shields.io/badge/docker-ready-2496ED)
![License](https://img.shields.io/badge/license-MIT-green)

## Features

- **Slash + panel:** `/music` opens a persistent control panel (Add / Pause / Skip / Stop / Shuffle / Loop / Vol / Queue / Autoplay / Not-this / Refresh). Also `/play /search /playlist /queue /nowplaying /skip /pause /resume /stop /remove /clear /shuffle /loop /volume /autoplay /join /leave`.
- **Autoplay ("Up next"):** a small, fresh buffer instead of one giant stale tail — the bot keeps ~8 mix tracks queued (deduped, capped, never re-suggesting played/skipped/removed tracks) and re-seeds every fill from the freshest taste signal: your latest pick first, then the playing track. Failed fetches retry after 30, 60, then 120 seconds; further failures keep the 120-second delay. A drained bot resumes by itself, and the panel shows live status (`finding…` / `retrying…` / `ran dry`). ON by default; toggle with `/autoplay` or the panel's `🔮 Autoplay` button.
- **Recommendation engine (Phase 3):** autoplay learns from the room's listening history via a small FastAPI sidecar (`recommender/`, `docs/RECOMMENDER.md`). Full plays and user picks are positive signals; skips — and removing an autoplay track — are negative. Uploaders with a high skip ratio can be demoted or excluded based on recorded history; later events can change that ranking; junk (lives, 2h compilations) ranks behind sane songs unless the room plays long content; every 5th fill explores a past pick instead of the freshest seed. History persists in SQLite across restarts (90-day retention in Compose; the service API supports per-guild wipe), If the service is down, the bot falls back to its non-recommender ordering. Off unless `RECOMMENDER_URL` is set — compose wires it automatically. The learning is visible and actionable: **🚫 Not this** (panel row 2 + web player) skips the current track and bans its channel from autoplay suggestions for the session, `/queue` and the web rows show which mix each suggestion came from, and the buffer-depth knob (`/autoplay depth: chill|normal|marathon` or the web queue's segments) tunes how much stays queued.
- **User steering (structural):** the queue is two segments — your picks and the autoplay buffer — and yours always plays first: singles, playlists, picker adds, everything. Shuffle keeps the segments apart, `loop=queue` cycles your picks without stranding them behind autoplay, `loop=track` suspends autoplay entirely, and skipped / removed / cleared tracks are never re-suggested.
- **Browser picker (panel 🌐 Picker button):** the panel hands you a link to a page containing in-page YouTube search + a real embedded player with synced pause/timestamp. Zero-config public link via Cloudflare quick tunnel — links live while in use, the tunnel idles out after `TUNNEL_SHUTDOWN_DELAY` and restarts on demand at the next tap. Search normally uses public Piped/Invidious backends (including direct browser requests); if those backends fail, the bot-side search can fall back to its throttled `yt-dlp` resolver.
- **Fast search:** text → ranked top-5 picker (prefers official/short over mixes/lives) with lazy deep resolve; links/playlists resolve directly.
- **Playlists with pagination:** fetches 25 tracks initially, with an interactive `📥 Load next 25` button on the message to load subsequent batches on demand without hitting YouTube IP bans.
- **Stay-in-voice:** bot stays until explicit leave; 12h idle safety net only (`INACTIVITY_TIMEOUT`).
- **Resilient voice:** auto-rejoin on drops, zombie-client heal, FFmpeg reconnect + 20s stall breaker, hot-spin breaker (3 instant deaths → advance).
- **Skip:** instant for anyone, debounced (`SKIP_DEBOUNCE_SEC=1.5`) so double-taps don't drain the queue. `loop=off|track|queue` respected.
- **Interaction hardening:** `defer` with bounded 0.8s+1.5s retry on DNS blips (`Temporary failure in name resolution` → no more `Unknown interaction (10062)` ghosting).
- **Observability:** `[usage]/[event]/[extract]/[throttle]` logs for every interaction.

## Quick start

### 1) Prerequisites

- Python 3.13 + FFmpeg **or** Docker
- A Discord Bot token with `applications.commands` + `bot` scopes
- (Optional) `cookies.txt` for YouTube age/region gates

### 2) Configure

```sh
cp .env.example .env
# edit .env → set DISCORD_TOKEN
```

`.env.example`:

```
DISCORD_TOKEN=put-your-bot-token-here
SKIP_DEBOUNCE_SEC=1.5
INACTIVITY_TIMEOUT=43200
ACTIVITY_NAME=
LOG_LEVEL=INFO
YDL_FORCE_IPV4=true
```

### 3) Run with Docker (recommended)

```sh
docker compose up --build -d
docker compose logs -f --tail 50
```

Compose configures the bot container to query `172.19.0.1` and then `1.1.1.1`. The first address must be reachable and running a DNS resolver on the host; Docker Compose does not configure host `dnsmasq` or its `filter-AAAA` behavior. The image builds the web picker UI (`frontend/`) in a Node stage — no local Node needed.

### 4) Run locally

```sh
pip install -r requirements.txt

# build the web picker UI once (React + Vite) — /pick serves frontend/dist/
cd frontend && npm ci && npm run build && cd ..

python bot.py
```

## Commands

| Command | What it does |
|---|---|
| `/music [mode]` | Open the persistent panel — 🌐 Picker button for the browser YouTube picker, right alongside the classic controls |
| `/play <query>` | Video URL → plays; playlist URL (`list=`) → queues the first 25; text → picker. The panel Add box uses the shared resolver and may add a resolved text result directly. |
| `/search <text>` | Top-5 YouTube picks |
| `/playlist <url>` | Queue first 25 of playlist |
| `/queue [page]` | Show queue (10/page) |
| `/skip` | Skip one (debounced) |
| `/pause` `/resume` `/stop` | Transport |
| `/shuffle` `/loop` `/volume` `/remove` `/clear` | Queue mgmt |
| `/autoplay [on|off] [depth]` | Toggle Up Next autoplay; depth: chill (4) · normal (8) · marathon (16) |
| `/join` `/leave` `/help` `/about` | Voice + help |

Panel is the intended UX — users rarely need to type slash commands.

## How it works

```
Discord interaction → _safe_defer (0.8s retry) → _resolve_input (playlist/url/search)
→ _ensure_voice (heal + perms check) → _play_next (play_lock) → FFmpeg stream
→ voice thread after() → _play_next chain
```

- **Search:** `ytsearch10` flat listing (8s timeout, 1 retry) → `_rank_search` (demotes lives/mixes, prefers title overlap + official) → picker buttons (30m timeout, one-press lock).
- **Play:** `FFmpegPCMAudio(stream, -reconnect -rw_timeout 20s -timeout 20s)` + volume transformer.
- **Reliability:** `VOICE_REJOIN_DELAY=5`, `dns=172.19.0.1`, `YDL_FORCE_IPV4`, global `3s` search throttle to avoid YouTube IP bans (`-t sleep` equivalent).

## Logs

```sh
# all usage/events
docker compose logs --since 60m --no-color | grep -E "\[usage\]|\[event\]|\[extract\]"

# follow live
docker compose logs -f --tail 20 --no-color
```

Examples:

```
[usage] /search query=tình đầu | guild=... user=...
[event] guild=... now-playing title='...' by=... user=2 auto=8 loop=queue force_skip=False
[extract] flat=True n=10 took=2.8s query='...'
[throttle] pacing search +1.2s
[music] stream FAILED guild=... elapsed=12s streak=1
```

If a `/playlist` shows `910× Video unavailable` + `rate-limited for up to an hour` — that's a YouTube IP throttle from a huge radio mix (`RD...`), not a bot bug. Avoid `RD` mixes for ~1h, use direct links.

## Troubleshooting

- `ClientConnectorDNSError / Temporary failure in name resolution` → DNS blip; bot now retries defer once (0.8s) and then shows `Discord hiccup — try again`. Check `systemctl status dnsmasq` + `/etc/dnsmasq.conf` (`listen-address=127.0.0.1,172.19.0.1`, `filter-AAAA`, `cache-size=2000`).
- `Already playing audio.` / queue drains on double skip → fixed by serialize on `play_lock` + `SKIP_DEBOUNCE_SEC`.
- `Sign in to confirm you're not a bot` / `429` → export `cookies.txt` from your browser (yt-dlp wiki) and `docker compose up --build -d` again.

## Web picker UI (frontend/)

The `/music` 🌐 Picker link opens a React + TypeScript single-page app, served by the bot's aiohttp sidecar at `/pick` (from `frontend/dist/`). Spotify-style layout: fixed sidebar, sticky topbar, now-playing header tinted by the album art, discovery column with muted in-page auditions, a right-hand queue panel (bottom sheet on phones), and an always-on player bar with transport, modes, and bot volume. It talks to the same `/api/*` routes — the Python side is unchanged.

```sh
cd frontend
npm ci              # install deps
npm run dev         # dev server on :5173 (proxies /api → aiohttp on WEB_PORT, default 8765)
npm test            # Vitest + Testing Library suite
npm run typecheck   # tsc --noEmit
npm run build       # production bundle → frontend/dist/, served at /pick
```

Outside Docker, build once before `python bot.py`. A stale `frontend/dist` makes `/pick` return an actionable 503.

### UI dev harness (no bot required)

`frontend/` ships a mock of the aiohttp API plus headless-Chromium tooling so the UI can be developed and verified without a running bot:

```sh
cd frontend
node mock-server.mjs            # mock /api/* on :8766 (WEB_MOCK_PORT to change)
WEB_PORT=8766 npx vite --port 5199
node shot.mjs "http://localhost:5199/?token=mock" shots/desktop.png 1440 900 full   # screenshot
node e2e.mjs                    # scripted interaction pass (search/preview/add/sheet)
```

`shot.mjs`/`e2e.mjs` need `playwright-core` (dev dependency) and a system `chromium` binary. Screenshots land in `frontend/shots/` (git-ignored).

## Project structure

```
.
├── bot.py              # startup, login retry, slash sync, interaction logging
├── cogs/
│   ├── music.py        # queue, panel, search, voice heal, play/next, skip (+ web picker sessions)
│   └── youtube.py      # yt-dlp opts + FFmpeg flags
├── recommender/        # Phase 3 learning autoplay (FastAPI service + bot client)
│   ├── app.py          # endpoints: /v1/events, /v1/rank, /v1/seed, /v1/guilds/{id}
│   ├── engine.py       # pure taste state: P4 reputation, P5 explore/exploit, P6 ranking
│   ├── store.py        # sqlite event log (source of truth, retention, wipes)
│   ├── client.py       # the bot's graceful-degradation HTTP client
│   └── main.py         # `fastapi run` entrypoint
├── web/
│   ├── server.py       # picker sidecar (/pick → frontend/dist, /api/session, /api/pick, ...)
│   ├── search.py       # Piped/Invidious discovery + suggestions
│   └── tunnel.py       # Cloudflare quick tunnel
├── frontend/           # React + TS + Vite web picker UI
│   └── src/            # components, hooks, lib, styles + Vitest suite
├── tests/
│   ├── queue_sim.py    # backend regression harness (queue/autoplay + recommender scenarios)
│   ├── recommender_test.py  # recommender API suite (pytest, real app + sqlite)
│   └── web_smoke.py    # web sidecar + built-frontend integration smoke
├── compose.yaml        # music-bot + recommender + dns services
├── Dockerfile          # node stage (UI build) + python:3.13-slim + ffmpeg + cloudflared
└── requirements.txt
```

## Tests

```sh
python3 -m venv /tmp/simvenv
/tmp/simvenv/bin/pip install "discord.py>=2.4.0" yt-dlp PyNaCl "fastapi[standard]" pytest httpx

# backend regression harness — real cogs/music.py with fakes, plus the real
# recommender service over HTTP (S19-S26); 50 checks must stay green
/tmp/simvenv/bin/python tests/queue_sim.py

# recommender API suite — real FastAPI app over a real sqlite file
/tmp/simvenv/bin/python -m pytest tests/recommender_test.py -q

# web sidecar smoke (needs a built frontend)
/tmp/simvenv/bin/python tests/web_smoke.py
```

The frontend has its own Vitest suite — see "Web picker UI" above.

## Security

- Never commit `.env` or `cookies.txt` (both gitignored).
- Token pasted in chat should be rotated via Discord Developer Portal → Bot → Reset Token.

## License

MIT — see `LICENSE` if present.
