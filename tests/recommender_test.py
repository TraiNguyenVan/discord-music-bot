"""Recommender service API tests (Seam A of the Phase 3 engine).

Drives the real FastAPI app through its HTTP surface with a real sqlite
file per test — no mocks anywhere: TestClient → app → engine → sqlite.

Domain vocabulary follows docs/PHASE3_PLAN.md:
  play/skip/pick events, uploader stats, skip ratio, demote/drop,
  survivors, fill, seed, explore/exploit, dry seeds.

Run:  /tmp/simvenv/bin/python -m pytest tests/recommender_test.py -q
"""
import pytest
from fastapi.testclient import TestClient

from recommender.app import create_app


@pytest.fixture()
def client(tmp_path):
    app = create_app(tmp_path / "recs.db")
    with TestClient(app) as c:  # context manager: lifespan opens/closes the store
        yield c


@pytest.fixture()
def service(tmp_path):
    """(client, db_path) — for tests that reboot the app over the same file."""
    db = tmp_path / "recs.db"
    app = create_app(db)
    with TestClient(app) as c:
        yield c, db


def test_healthz(client):
    r = client.get("/healthz")
    assert r.status_code == 200
    assert r.json() == {"ok": True}


# ---------------------------------------------------------------- helpers --

def _event(client, gid, ev_type, vid, uploader, *, duration=200, title=None):
    r = client.post("/v1/events", json={
        "guild_id": gid, "type": ev_type, "video_id": vid,
        "title": title or f"Track {vid}", "uploader": uploader, "duration": duration,
    })
    assert r.status_code == 200, r.text
    return r.json()


def _rank(client, gid, candidates, exclude_ids=None):
    payload = {"guild_id": gid, "candidates": candidates}
    if exclude_ids is not None:
        payload["exclude_ids"] = exclude_ids
    r = client.post("/v1/rank", json=payload)
    assert r.status_code == 200, r.text
    return r.json()


def _vids(out):
    return [c["video_id"] for c in out["ranked"]]


def _cand(vid, uploader, *, duration=200, live_status=None, title=None):
    c = {"video_id": vid, "title": title or f"Track {vid}",
         "uploader": uploader, "duration": duration}
    if live_status:
        c["live_status"] = live_status
    return c


# ------------------------------------------------- P4: skip-weighted rep --

def test_p4_three_skips_no_plays_hard_drops_uploader(client):
    gid = 1
    for i in range(3):
        _event(client, gid, "skip", f"s{i:02d}", "Spam Records")
    _event(client, gid, "play", "g00", "Good Tunes")

    out = _rank(client, gid, [
        _cand("x1", "Spam Records"), _cand("y1", "Good Tunes"), _cand("z1", "Unknown"),
    ])
    assert _vids(out) == ["y1", "z1"]  # x1 dropped; survivors keep YouTube order
    assert out["dropped"] == 1 and out["demoted"] == 0


def test_p4_two_skips_demote_to_back_without_dropping(client):
    gid = 2
    _event(client, gid, "skip", "a1", "Meh Chan")
    _event(client, gid, "skip", "a2", "Meh Chan")

    out = _rank(client, gid, [
        _cand("m1", "Meh Chan"), _cand("p1", "OK Chan"), _cand("p2", "OK Chan"),
    ])
    assert _vids(out) == ["p1", "p2", "m1"]  # demoted tracks go to the back
    assert out["dropped"] == 0 and out["demoted"] == 1


def test_p4_balanced_or_below_min_sample_stay_put(client):
    gid = 3
    _event(client, gid, "skip", "b1", "Half Chan")
    _event(client, gid, "play", "b2", "Half Chan")  # 1 skip + 1 play → 0.5 ≤ 0.6: keep
    _event(client, gid, "skip", "c1", "Tiny Chan")  # 1 sample < MIN_SAMPLE: ignore

    out = _rank(client, gid, [_cand("h1", "Half Chan"), _cand("t1", "Tiny Chan")])
    assert _vids(out) == ["h1", "t1"]
    assert out["dropped"] == 0 and out["demoted"] == 0


def test_event_response_reports_the_uploaders_current_stats(client):
    gid = 4
    out = _event(client, gid, "play", "g1", "Good Tunes")
    assert out == {"ok": True, "plays": 1, "skips": 0, "score": 0.0}
    out = _event(client, gid, "skip", "g2", "Good Tunes")
    assert out == {"ok": True, "plays": 1, "skips": 1, "score": 0.5}


def test_uploader_stats_are_isolated_per_guild(client):
    _event(client, 10, "skip", "a1", "Spam Records")
    _event(client, 10, "skip", "a2", "Spam Records")
    _event(client, 10, "skip", "a3", "Spam Records")

    out = _rank(client, 20, [_cand("x1", "Spam Records"), _cand("y1", "Fresh")])
    assert _vids(out) == ["x1", "y1"]  # guild 20 never saw those skips


# ------------------------------------------- video-level exclusions (P4) --

def test_recently_skipped_video_is_never_resuggested(client):
    gid = 9
    _event(client, gid, "skip", "burned1", "Some Chan")

    out = _rank(client, gid, [_cand("fresh1", "Some Chan"), _cand("burned1", "Some Chan")])
    assert _vids(out) == ["fresh1"]
    assert out["dropped"] == 1


def test_recently_played_video_is_not_resuggested(client):
    gid = 10
    _event(client, gid, "play", "heard1", "Some Chan")

    out = _rank(client, gid, [_cand("heard1", "Some Chan"), _cand("fresh1", "Some Chan")])
    assert _vids(out) == ["fresh1"]
    assert out["dropped"] == 1


def test_exclude_ids_are_hard_dropped(client):
    gid = 11
    out = _rank(client, gid,
                [_cand("a1", "X"), _cand("b1", "X"), _cand("c1", "X")],
                exclude_ids=["b1"])
    assert _vids(out) == ["a1", "c1"]
    assert out["dropped"] == 1


# ------------------------------------------------ P5: explore/exploit seed --

def _seed(client, gid, default_vid, default_title, fill_count, exclude_ids=None):
    payload = {"guild_id": gid, "fill_count": fill_count,
               "default": {"video_id": default_vid, "title": default_title}}
    if exclude_ids is not None:
        payload["exclude_ids"] = exclude_ids
    r = client.post("/v1/seed", json=payload)
    assert r.status_code == 200, r.text
    return r.json()


def test_p5_explores_on_every_fifth_fill_then_exploits_again(client):
    gid = 12
    for vid, title, up in (("AAAAA01", "Song A", "Chan A"),
                           ("BBBBB02", "Song B", "Chan B"),
                           ("CCCCC03", "Song C", "Chan C")):
        _event(client, gid, "pick", vid, up, title=title)

    for fc in (0, 1, 2, 3):  # fills 1-4: exploit the default seed
        out = _seed(client, gid, "CCCCC03", "Song C", fc)
        assert (out["video_id"], out["explored"]) == ("CCCCC03", False), fc

    out = _seed(client, gid, "CCCCC03", "Song C", 4)  # the 5th fill explores
    assert out["explored"] is True
    assert out["video_id"] in ("AAAAA01", "BBBBB02")

    out = _seed(client, gid, "CCCCC03", "Song C", 5)  # the 6th exploits again
    assert (out["video_id"], out["explored"]) == ("CCCCC03", False)


def test_p5_needs_two_distinct_history_picks_beside_the_default(client):
    gid = 13
    _event(client, gid, "pick", "AAAAA01", "Chan A", title="Song A")
    _event(client, gid, "pick", "BBBBB02", "Chan B", title="Song B")

    out = _seed(client, gid, "BBBBB02", "Song B", 4)  # only Song A qualifies
    assert out["explored"] is False
    assert out["video_id"] == "BBBBB02"


def test_p5_dry_seeds_excluded_and_consecutive_repeat_picks_deduped(client):
    gid = 14
    _event(client, gid, "pick", "AAAAA01", "Chan A", title="Song A")
    _event(client, gid, "pick", "AAAAA01", "Chan A", title="Song A")  # deduped
    _event(client, gid, "pick", "BBBBB02", "Chan B", title="Song B")
    _event(client, gid, "pick", "CCCCC03", "Chan C", title="Song C")

    assert _seed(client, gid, "CCCCC03", "Song C", 0)["history_size"] == 3

    # Song A is a dry seed; Song C is the default → only Song B qualifies
    out = _seed(client, gid, "CCCCC03", "Song C", 4, exclude_ids=["AAAAA01"])
    assert out["explored"] is False
    assert out["video_id"] == "CCCCC03"


# ------------------------------------------- stats + privacy wipe + disk --

def test_guild_stats_snapshot(client):
    gid = 31
    _event(client, gid, "play", "a1", "Good Tunes", duration=200)
    _event(client, gid, "skip", "b1", "Meh Chan")
    _event(client, gid, "pick", "c1", "Some Chan", title="Picked Song")

    r = client.get(f"/v1/guilds/{gid}")
    assert r.status_code == 200
    body = r.json()
    assert body["events"] == 3
    ups = {u["uploader"]: u for u in body["uploaders"]}
    assert (ups["Good Tunes"]["plays"], ups["Good Tunes"]["skips"]) == (1, 0)
    assert ups["Meh Chan"]["skips"] == 1
    assert ups["Meh Chan"]["score"] == 1.0
    assert body["picks"] == [{"video_id": "c1", "title": "Picked Song"}]

    r = client.get("/v1/guilds/999")  # never-seen guild: empty, not an error
    assert r.status_code == 200
    assert r.json()["events"] == 0


def test_delete_guild_wipes_history(client):
    gid = 32
    for i in range(3):
        _event(client, gid, "skip", f"s{i}", "Spam Records")

    r = client.delete(f"/v1/guilds/{gid}")
    assert r.status_code == 200
    assert r.json() == {"ok": True, "events": 3}

    out = _rank(client, gid, [_cand("x1", "Spam Records"), _cand("y1", "Other")])
    assert _vids(out) == ["x1", "y1"]  # reputation is gone


def test_state_survives_a_restart(service):
    c1, db = service
    for i in range(3):
        _event(c1, 1, "skip", f"s{i}", "Spam Records")
    _event(c1, 1, "play", "g0", "Good Tunes", duration=200)
    _event(c1, 1, "pick", "p0", "Chan P", title="Picked")

    app2 = create_app(db)  # same sqlite file, fresh process state
    with TestClient(app2) as c2:
        out = _rank(c2, 1, [_cand("x1", "Spam Records"), _cand("y1", "Good Tunes")])
        assert _vids(out) == ["y1"]      # skip reputation survived the restart
        out = _rank(c2, 1, [_cand("g0", "Good Tunes"), _cand("y1", "Good Tunes")])
        assert _vids(out) == ["y1"]      # the played video is remembered too
        assert _seed(c2, 1, "zzz", "Default", 0)["history_size"] == 1  # picks survived
        assert c2.get("/v1/guilds/1").json()["events"] == 5


def test_retention_prunes_ancient_history_on_startup(service):
    c1, db = service
    for i in range(3):
        _event(c1, 1, "skip", f"s{i}", "Ancient")
    import sqlite3
    con = sqlite3.connect(db)
    con.execute("UPDATE events SET ts = ts - 400 * 86400")  # 400 days stale
    con.commit()
    con.close()

    app2 = create_app(db, retention_days=90)
    with TestClient(app2) as c2:
        assert c2.get("/v1/guilds/1").json()["events"] == 0
        out = _rank(c2, 1, [_cand("fresh1", "Ancient")])
        assert _vids(out) == ["fresh1"]  # reputation aged out with the events


# ------------------------------------------------- P6: survivor ranking --

def test_p6_lives_and_compilations_rank_behind_sane_songs(client):
    gid = 5
    out = _rank(client, gid, [
        _cand("long1", "Compilations", duration=7200),  # 2h compilation
        _cand("live1", "Some Chan", live_status="is_live"),
        _cand("topic1", "Song Topic", duration=200),    # official Topic channel
        _cand("plain1", "Some Chan", duration=200),
    ])
    assert _vids(out)[:2] == ["topic1", "plain1"]
    assert set(_vids(out)[2:]) == {"long1", "live1"}
    assert out["dropped"] == 0


def test_p6_official_channel_beats_plain_channel(client):
    gid = 6
    out = _rank(client, gid, [
        _cand("plain", "Some Chan", duration=200),
        _cand("vevo", "ArtistVEVO", duration=210),
    ])
    assert _vids(out) == ["vevo", "plain"]


def test_p6_sane_duration_band_preferred(client):
    gid = 7
    out = _rank(client, gid, [
        _cand("midlong", "Chan", duration=800),  # >720: long-penalized
        _cand("short", "Chan", duration=30),     # <60: band-penalized
        _cand("band", "Chan", duration=200),     # 60-720: the sweet spot
    ])
    assert _vids(out) == ["band", "short", "midlong"]


def test_p6_room_plays_long_content_flips_the_duration_heuristic(client):
    gid = 8
    for i in range(3):
        _event(client, gid, "play", f"L{i}", "LongSets", duration=1200)

    out = _rank(client, gid, [
        _cand("setclip", "LongSets", duration=2400),  # 40-min set: fine here
        _cand("pop", "Pop Chan", duration=200),
    ])
    assert _vids(out) == ["setclip", "pop"]

