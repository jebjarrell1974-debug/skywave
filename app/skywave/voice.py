"""AI voice tracker: Claude writes each DJ break for the songs around it, ElevenLabs voices it."""
import datetime as dt
import hashlib
import logging
import shutil
import threading
from pathlib import Path

import httpx

from . import ai, bed, config, db, intro, scriptwriter, talkover

log = logging.getLogger("skywave.voice")
_busy = threading.Lock()

SCHEMA = {
    "type": "object",
    "properties": {"script": {"type": "string"}},
    "required": ["script"],
    "additionalProperties": False,
}


def configured() -> bool:
    """Only the voice matters. The SCRIPT can come from scriptwriter (no API key, no cost);
    Claude is just one of two writers — see settings voice_writer."""
    return bool(config.ELEVENLABS_API_KEY and config.ELEVENLABS_VOICE_ID)


def enabled() -> bool:
    return configured() and db.setting("voice_tracking") == "on"


def _neighbours(item: dict) -> tuple[dict | None, dict | None]:
    # Drops are programme elements, not records: never named in a back-announce.
    prev = db.q1("""SELECT t.artist, t.title FROM log l JOIN tracks t ON t.id=l.track_id
                    WHERE l.kind='song' AND t.category<>'Drops'
                      AND l.position<? AND l.status IN ('ready','pending','sent')
                    ORDER BY l.position DESC LIMIT 1""", (item["position"],))
    if not prev:
        prev = db.q1("SELECT artist, title FROM history WHERE kind='song' ORDER BY aired_at DESC LIMIT 1")
    nxt = db.q1("""SELECT t.artist, t.title, t.year FROM log l JOIN tracks t ON t.id=l.track_id
                   WHERE l.kind='song' AND l.position>? AND l.status IN ('ready','pending')
                   ORDER BY l.position LIMIT 1""", (item["position"],))
    return (dict(prev) if prev else None), (dict(nxt) if nxt else None)


def write_script(prev: dict | None, nxt: dict | None) -> str | None:
    s = db.get_settings()
    now = dt.datetime.now()
    prompt = (
        f"Station: {s.get('station_name')}\nFormat: {s.get('format')}\nDJ persona: {s.get('dj_persona')}\n"
        f"Local time: {now:%A %-I:%M %p}\n"
        f"Song that just played: {prev['artist'] + ' - ' + prev['title'] if prev else 'none'}\n"
        f"Song coming up next: {nxt['artist'] + ' - ' + nxt['title'] if nxt else 'none'}\n\n"
        "Write one short DJ break to be read aloud between these songs: 1 to 3 sentences, about 8-15 "
        "seconds spoken. Back-announce and/or tease the next song, mention the station name naturally. "
        "Only say facts given here. No stage directions, no emojis."
    )
    if not ai.available():
        return None
    out = ai.ask_json("You write live-sounding radio DJ breaks.", prompt, SCHEMA, max_tokens=2000)
    return (out or {}).get("script") or None


def budget() -> tuple[int, int, int]:
    """(cap, spent, left) in ElevenLabs characters — 1 character is 1 credit."""
    cap = int(db.setting("voice_budget_chars") or 0)
    spent = int(db.setting("voice_chars_spent") or 0)
    return cap, spent, max(cap - spent, 0)


def _cache_path(text: str):
    return config.VOICE_DIR / ("cache_" + hashlib.sha1(text.encode("utf-8")).hexdigest()[:16] + ".mp3")


def synthesize(text: str, dest) -> bool:
    try:
        r = httpx.post(
            f"https://api.elevenlabs.io/v1/text-to-speech/{config.ELEVENLABS_VOICE_ID}",
            params={"output_format": "mp3_44100_128"},
            headers={"xi-api-key": config.ELEVENLABS_API_KEY, "Content-Type": "application/json"},
            json={"text": text, "model_id": config.ELEVENLABS_MODEL},
            timeout=60,
        )
        r.raise_for_status()
    except httpx.HTTPError as e:
        log.warning("ElevenLabs failed: %s", e)
        return False
    dest.write_bytes(r.content)
    return True


def _next_song_row(position: float):
    """The song that will play straight after this break — the talk-over host."""
    # ⚠️ NEVER a Drops element: talking over a security briefing would bury the content
    # the drop exists to deliver.
    return db.q1("""SELECT l.id, l.track_id, t.path, t.gain_db
                    FROM log l JOIN tracks t ON t.id=l.track_id
                    WHERE l.kind='song' AND t.category<>'Drops'
                      AND l.position>? AND l.status IN ('ready','pending')
                    ORDER BY l.position LIMIT 1""", (position,))


def _try_talkover(item: dict, dry: "object", slot: str, text: str) -> bool:
    """Lay the break over the next song's intro. True if it worked and the break is handled."""
    if (db.setting("voice_talkover") or "on").strip().lower() != "on":
        return False
    nxt = _next_song_row(item["position"])
    if not nxt:
        return False
    nxt = dict(nxt)
    window = intro.window_for(nxt["track_id"], nxt["path"])
    vd = talkover._duration(dry)
    if not talkover.fits(vd, window):
        log.info("no talk-over: voice %.1fs does not fit window %s", vd, window)
        return False
    dest = config.VOICE_DIR / f"talk_{nxt['id']}.mp3"
    if not talkover.bake(Path(nxt["path"]), dry, dest, nxt.get("gain_db")):
        return False
    # the song now carries the break; play the baked file instead of the raw track
    db.ex("UPDATE log SET path=?, note=? WHERE id=?",
          (str(dest), f"talkover {slot}", nxt["id"]))
    db.ex("UPDATE log SET status='merged', text=?, note=? WHERE id=?",
          (text, f"{slot} -> talkover on log {nxt['id']}", item["id"]))
    log.info("talk-over baked over log %s (window %.1fs, voice %.1fs)", nxt["id"], window, vd)
    return True


def sweep_talkovers(keep_recent: int = 6) -> int:
    """Baked talk-over songs are ~5 MB and single-use. Remove ones nothing points at."""
    removed = 0
    try:
        live = {r["path"] for r in db.q(
            "SELECT path FROM log WHERE path IS NOT NULL AND status IN ('ready','pending','sent')")}
        files = sorted(config.VOICE_DIR.glob("talk_*.mp3"), key=lambda p: p.stat().st_mtime,
                       reverse=True)
        for f in files[keep_recent:]:
            if str(f) not in live:
                f.unlink(missing_ok=True)
                removed += 1
    except OSError:
        log.exception("talk-over sweep failed")
    return removed


def render_pending() -> int:
    """Render every pending voice break in the log. Safe to call often."""
    if not configured() or not _busy.acquire(blocking=False):
        return 0
    done = 0
    try:
        config.VOICE_DIR.mkdir(parents=True, exist_ok=True)
        station = db.setting("station_name") or "this station"
        writer = (db.setting("voice_writer") or "local").strip().lower()
        for row in db.q("SELECT * FROM log WHERE kind='voice' AND status='pending' ORDER BY position"):
            item = dict(row)
            text, slot = item["text"], item["note"] or ""
            if not text:
                prev, nxt = _neighbours(item)
                if writer == "ai" and ai.available():
                    text = write_script(prev, nxt)
                if not text:
                    slot, text = scriptwriter.compose(
                        prev, nxt, station, dt.datetime.now().hour, seed=item["id"])
            if not text:
                db.ex("UPDATE log SET status='failed', note='script failed' WHERE id=?", (item["id"],))
                continue

            # an identical break was already voiced: replay it, spend nothing
            cached = _cache_path(text)
            if cached.exists() and cached.stat().st_size > 1024:
                # ⚠️ Do NOT shortcut to the cached file before trying a talk-over. The cached
                # file is the standalone BEDDED mix; a talk-over has to be baked onto the
                # specific song behind it, so a cache hit could never become one. Re-bake from
                # the saved dry voice instead — free, the characters were already paid for.
                dry = cached.with_name(cached.stem + ".dry.mp3")
                if dry.exists() and _try_talkover(item, dry, slot, text):
                    done += 1
                    log.info("voiced %s as talk-over (reused voice, 0 chars)", slot)
                    continue
                db.ex("UPDATE log SET status='ready', path=?, text=?, note=? WHERE id=?",
                      (str(cached), text, f"{slot} (reused)", item["id"]))
                done += 1
                continue

            cap, spent, left = budget()
            if len(text) > left:
                log.warning("voice budget exhausted: need %d, %d left of %d", len(text), left, cap)
                db.ex("UPDATE log SET status='failed', text=?, note='budget exhausted' WHERE id=?",
                      (text, item["id"]))
                continue

            raw = cached.with_name(cached.stem + ".dry.mp3")
            if raw.exists() or synthesize(text, raw):
                db.ex("INSERT INTO settings(key,value) VALUES('voice_chars_spent',?) "
                      "ON CONFLICT(key) DO UPDATE SET value=CAST(CAST(value AS INTEGER)+? AS TEXT)",
                      (str(len(text)), len(text)))

                # First choice: talk over the next song's intro, the way a real jock does.
                # Fallback: a standalone break with a music bed under it.
                if _try_talkover(item, raw, slot, text):
                    done += 1
                    log.info("voiced %s as talk-over (%d chars, %d left)",
                             slot, len(text), budget()[2])
                    continue
                use_bed = (db.setting("voice_bed") or "on").strip().lower() == "on"
                b = bed.pick(slot, item["id"]) if use_bed else None
                if not (b and bed.apply(raw, b, cached)):
                    if b:
                        log.warning("bed mix failed for log %s — using dry voice", item["id"])
                    shutil.copy2(raw, cached)
                db.ex("UPDATE log SET status='ready', path=?, text=?, note=? WHERE id=?",
                      (str(cached), text, slot, item["id"]))
                done += 1
                log.info("voiced %s (%d chars, %d left)", slot, len(text), budget()[2])
            else:
                db.ex("UPDATE log SET status='failed', text=?, note='voice failed' WHERE id=?",
                      (text, item["id"]))
        sweep_talkovers()
    finally:
        _busy.release()
    return done
