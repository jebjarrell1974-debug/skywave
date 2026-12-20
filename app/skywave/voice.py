"""AI voice tracker: Claude writes each DJ break for the songs around it, ElevenLabs voices it."""
import datetime as dt
import logging
import threading

import httpx

from . import ai, config, db

log = logging.getLogger("skywave.voice")
_busy = threading.Lock()

SCHEMA = {
    "type": "object",
    "properties": {"script": {"type": "string"}},
    "required": ["script"],
    "additionalProperties": False,
}


def configured() -> bool:
    return ai.available() and bool(config.ELEVENLABS_API_KEY and config.ELEVENLABS_VOICE_ID)


def enabled() -> bool:
    return configured() and db.setting("voice_tracking") == "on"


def _neighbours(item: dict) -> tuple[dict | None, dict | None]:
    prev = db.q1("""SELECT t.artist, t.title FROM log l JOIN tracks t ON t.id=l.track_id
                    WHERE l.kind='song' AND l.position<? AND l.status IN ('ready','pending','sent')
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
    out = ai.ask_json("You write live-sounding radio DJ breaks.", prompt, SCHEMA, max_tokens=2000)
    return (out or {}).get("script") or None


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


def render_pending() -> int:
    """Render every pending voice break in the log. Safe to call often."""
    if not configured() or not _busy.acquire(blocking=False):
        return 0
    done = 0
    try:
        config.VOICE_DIR.mkdir(parents=True, exist_ok=True)
        for row in db.q("SELECT * FROM log WHERE kind='voice' AND status='pending' ORDER BY position"):
            item = dict(row)
            text = item["text"]
            if not text:
                prev, nxt = _neighbours(item)
                text = write_script(prev, nxt)
            if not text:
                db.ex("UPDATE log SET status='failed', note='script failed' WHERE id=?", (item["id"],))
                continue
            dest = config.VOICE_DIR / f"vt_{item['id']}.mp3"
            if synthesize(text, dest):
                db.ex("UPDATE log SET status='ready', path=?, text=? WHERE id=?", (str(dest), text, item["id"]))
                done += 1
            else:
                db.ex("UPDATE log SET status='failed', text=?, note='voice failed' WHERE id=?", (text, item["id"]))
    finally:
        _busy.release()
    return done
