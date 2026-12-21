"""Core logic tests with Claude and ElevenLabs stubbed out. Run: python -m pytest app/tests"""
import importlib
import os
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.fixture()
def sky(tmp_path, monkeypatch):
    music = tmp_path / "music"
    for i, cat in enumerate(["Power", "Power", "Gold", "Gold", "Recurrent", "Recurrent"] * 2):
        d = music / cat
        d.mkdir(parents=True, exist_ok=True)
        subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
                        "-metadata", f"title=Song {i}", "-metadata", f"artist=Artist {i}", str(d / f"s{i}.mp3")],
                       check=True)
    monkeypatch.setenv("MUSIC_DIR", str(music))
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.setenv("ELEVENLABS_API_KEY", "test")
    monkeypatch.setenv("ELEVENLABS_VOICE_ID", "voice")
    for m in [m for m in sys.modules if m.startswith("skywave")]:
        del sys.modules[m]
    mods = {n: importlib.import_module(f"skywave.{n}") for n in
            ["config", "db", "library", "scheduler", "ai", "director", "voice", "shows", "main"]}
    mods["library"].scan(measure_loudness=False)
    return mods


def test_rotation_follows_clock_and_separation(sky):
    db, sch = sky["db"], sky["scheduler"]
    db.set_setting("clock", "Power, Gold, Recurrent")
    sch.fill(6)
    up = sch.upcoming()
    assert [u["category"] for u in up] == ["Power", "Gold", "Recurrent"] * 2
    assert len({u["artist"] for u in up}) == 6


def test_request_goes_next_and_replaces_duplicate(sky):
    sch = sky["scheduler"]
    sch.fill(6)
    tid = sch.upcoming()[3]["track_id"]
    sch.insert_next(tid)
    up = sch.upcoming()
    assert up[0]["track_id"] == tid and up[0]["source"] == "manual"
    assert sum(1 for u in up if u["track_id"] == tid) == 1


def test_playout_and_history(sky):
    sch, main = sky["scheduler"], sky["main"]
    sch.fill(3)
    uri = main.playout_next()
    assert uri.startswith('annotate:skywave_id="') and uri.endswith(".mp3")
    log_id = uri.split('"')[1]
    main.playout_aired(main.Aired(log_id=log_id, title="Song", artist="Artist"))
    assert sky["db"].q1("SELECT COUNT(*) n FROM history")["n"] == 1
    assert sky["db"].q1("SELECT play_count FROM tracks WHERE last_played IS NOT NULL")["play_count"] == 1


def test_director_only_uses_offered_ids(sky, monkeypatch):
    db, sch, director = sky["db"], sky["scheduler"], sky["director"]
    db.set_setting("ai_director", "on")
    db.set_setting("voice_tracking", "on")
    real = [t["id"] for t in sch.eligible()]
    monkeypatch.setattr(sky["ai"], "ask_json", lambda *a, **k: {
        "picks": [{"track_id": 9999, "voice_break_before": False}] +
                 [{"track_id": t, "voice_break_before": i == 2} for i, t in enumerate(real[:4])],
        "notes": "test"})
    out = director.plan(n_songs=4)
    assert out["songs"] == 4
    up = sch.upcoming()
    assert [u["kind"] for u in up] == ["song", "song", "voice", "song", "song"]
    assert all(u["track_id"] in real for u in up if u["kind"] == "song")


def test_voice_break_rendered_and_skipped_if_not_ready(sky, monkeypatch):
    db, sch, voice, main = sky["db"], sky["scheduler"], sky["voice"], sky["main"]
    db.set_setting("voice_tracking", "on")
    sch.fill(2)
    sch.append("voice", status="pending", position=0.5)
    # Not rendered yet: playout must skip it, never wait (no dead air).
    first = main.playout_next()
    assert "DJ break" not in first
    sch.append("voice", status="pending", position=0.4)
    monkeypatch.setattr(voice, "write_script", lambda p, n: "That was great, here is the next one.")
    monkeypatch.setattr(voice, "synthesize", lambda text, dest: dest.write_bytes(b"ID3") or True)
    assert voice.render_pending() == 1
    nxt = main.playout_next()
    assert 'title="DJ break"' in nxt and nxt.endswith(".mp3")
