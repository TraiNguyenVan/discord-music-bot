import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import App from './App'
import type { NowState } from './types/music'
import type { SessionInfo } from './types/api'

/**
 * Phase 3 UX (plan §UX): seed lineage in queue rows, the 🚫 Nothing-like-this
 * action, and the autoplay buffer-depth knob — end to end through the App,
 * the same route-dispatching fetch mock as player-queue.test.tsx.
 */

const SESSION: SessionInfo = {
  ok: true,
  guild: 'Test Guild',
  user: 'Tester',
  queue_len: 2,
  expires_in: null,
}

const NOW_IDLE: NowState = {
  playing: false,
  queue_len: 0,
  user_len: 0,
  auto_len: 0,
  queue: [],
  loop: 'off',
  volume: 50,
  autoplay: true,
  auto_status: '',
  connected: true,
  voice_channel: 'General',
  listeners: [],
}

const NOW_PLAYING: NowState = {
  ...NOW_IDLE,
  playing: true,
  title: 'Test Song',
  uploader: 'Test Uploader',
  duration: 180,
  thumbnail: 'https://example.com/art.jpg',
  requester: 'Req',
  paused: false,
  elapsed: 30,
}

/** One user pick + one autoplay suggestion that came from Song B's mix. */
const NOW_WITH_LINEAGE: NowState = {
  ...NOW_PLAYING,
  queue_len: 2,
  user_len: 1,
  auto_len: 1,
  auto_depth: 'normal',
  queue: [
    { title: 'User pick', duration: 100, requester: 'Alice', qid: 'u1' },
    { title: 'Suggestion', duration: 200, requester: '🔮 Autoplay', qid: 'a1', seeded_from: 'Song B' },
  ],
}

type Handler = (url: string, init?: RequestInit) => Response

function jsonResponse(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

function mockBackend(routes: Record<string, Handler>) {
  const calls: Array<{ url: string; body: Record<string, unknown> | null }> = []
  const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
    const path = url.split('?')[0]
    calls.push({ url, body: typeof init?.body === 'string' ? JSON.parse(init.body) : null })
    const handler = routes[path]
    if (!handler) throw new TypeError(`No mock route for ${path}`)
    return handler(url, init)
  })
  vi.stubGlobal('fetch', fetchMock)
  return calls
}

function controlBodies(calls: Array<{ url: string; body: Record<string, unknown> | null }>) {
  return calls.filter((c) => c.url.startsWith('/api/control')).map((c) => c.body)
}

function setTokenUrl(token: string): void {
  window.history.replaceState(null, '', `/?token=${token}`)
}

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  window.history.replaceState(null, '', '/')
})

describe('Phase 3 UX — lineage, not-this, depth knob', () => {
  it('autoplay rows name the mix they came from; user rows do not', async () => {
    setTokenUrl('good-token')
    mockBackend({
      '/api/session': () => jsonResponse(200, SESSION),
      '/api/now': () => jsonResponse(200, { ok: true, now: NOW_WITH_LINEAGE }),
    })

    render(<App />)

    const autoSub = await screen.findByText(/mix of “Song B”/)
    expect(autoSub.textContent).toContain('Autoplay')
    const userSub = await screen.findByText(/Alice · 1:40/)
    expect(userSub.textContent).not.toContain('mix of')
  })

  it('the depth control posts autoplay_set with the depth and applies the piggybacked state', async () => {
    setTokenUrl('good-token')
    // Stateful mock: the control really changes the served snapshot, so the
    // piggybacked state and the follow-up poll agree (as against the backend).
    let nowState = NOW_WITH_LINEAGE
    const calls = mockBackend({
      '/api/session': () => jsonResponse(200, SESSION),
      '/api/now': () => jsonResponse(200, { ok: true, now: nowState }),
      '/api/control': () => {
        nowState = { ...nowState, auto_depth: 'chill' }
        return jsonResponse(200, {
          ok: true,
          message: '🔮 Autoplay depth: chill (4 buffered).',
          now: nowState,
        })
      },
    })

    render(<App />)

    const chill = await screen.findByRole('button', { name: 'Autoplay depth: chill — keep about 4 queued' })
    expect(chill.getAttribute('aria-pressed')).toBe('false') // normal is active

    fireEvent.click(chill)

    const bodies = controlBodies(calls)
    expect(bodies).toContainEqual(expect.objectContaining({ action: 'autoplay_set', depth: 'chill' }))
    await waitFor(() => expect(chill.getAttribute('aria-pressed')).toBe('true'))
  })

  it('Nothing like this is disabled while nothing plays', async () => {
    setTokenUrl('good-token')
    const calls = mockBackend({
      '/api/session': () => jsonResponse(200, SESSION),
      '/api/now': () => jsonResponse(200, { ok: true, now: NOW_IDLE }),
    })

    render(<App />)

    const reject = await screen.findByRole('button', {
      name: 'Nothing like this — skip and stop suggesting this channel',
    })
    expect(reject).toBeTruthy()
    expect((reject as HTMLButtonElement).disabled).toBe(true)
    fireEvent.click(reject) // disabled → must not send anything
    expect(controlBodies(calls)).toHaveLength(0)
  })

  it('Nothing like this posts notthis while playing', async () => {
    setTokenUrl('good-token')
    const calls = mockBackend({
      '/api/session': () => jsonResponse(200, SESSION),
      '/api/now': () => jsonResponse(200, { ok: true, now: NOW_PLAYING }),
      '/api/control': () =>
        jsonResponse(200, {
          ok: true,
          message: '🚫 Not this — no more from Test Uploader while the bot is running.',
          now: NOW_PLAYING,
        }),
    })

    render(<App />)

    // The button renders before the first poll — wait for proof the snapshot
    // (playing) has landed, then assert it is enabled.
    expect((await screen.findAllByText('Test Uploader')).length).toBeGreaterThan(0)
    const reject = await screen.findByRole('button', {
      name: 'Nothing like this — skip and stop suggesting this channel',
    })
    expect(reject).toBeTruthy()
    expect((reject as HTMLButtonElement).disabled).toBe(false)
    fireEvent.click(reject)
    await waitFor(() =>
      expect(controlBodies(calls)).toContainEqual(expect.objectContaining({ action: 'notthis' })),
    )
    expect(await screen.findByText(/no more from Test Uploader/)).toBeTruthy()
  })
})
