"""AI program director: Claude plans the next stretch of the log from the station's own library,
following the station format, time of day, and the separation rules."""
import datetime as dt
import logging
import threading

from . import ai, db, scheduler

log = logging.getLogger("skywave.director")
_busy = threading.Lock()
last_plan: dict = {}

SYSTEM = (
    "You are the program director of an internet radio station. You build the next stretch of the "
    "on-air log by choosing songs ONLY from the candidate list you are given (by id). Good flow matters: "
    "vary tempo, era and energy the way a great human PD would, respect the station format and the "
    "daypart, avoid two songs by the same artist, and put voice breaks where a DJ would naturally talk "
    "(after strong songs, before a change of mood). Keep notes short."
)

SCHEMA = {
    "type": "object",
    "properties": {
        "picks": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "track_id": {"type": "integer"},
                    "voice_break_before": {"type": "boolean"},
                },
                "required": ["track_id", "voice_break_before"],
                "additionalProperties": False,
            },
        },
        "notes": {"type": "string"},
    },
    "required": ["picks", "notes"],
    "additionalProperties": False,
}


def enabled() -> bool:
    return ai.available() and db.setting("ai_director") == "on"


def _fmt(t: dict) -> str:
    dur = f"{int(t['duration'] // 60)}:{int(t['duration'] % 60):02d}" if t.get("duration") else "?"
    return (f"{t['id']} | {t.get('artist') or '?'} - {t.get('title') or '?'} | {t.get('category')} | "
            f"{t.get('genre') or ''} | {t.get('year') or ''} | {dur} | plays {t.get('play_count', 0)}")


def plan(n_songs: int = 8) -> dict | None:
    """Ask Claude for the next n songs and append them to the log."""
    if not _busy.acquire(blocking=False):
        return None
    try:
        cands = scheduler.eligible(limit=120)
        if len(cands) < 3:
            return None
        ids = {c["id"] for c in cands}
        now = dt.datetime.now()
        recent = db.q("SELECT artist, title, kind FROM history ORDER BY aired_at DESC LIMIT 15")
        settings = db.get_settings()
        voice_on = settings.get("voice_tracking") == "on"
        prompt = (
            f"Station: {settings.get('station_name')}\n"
            f"Format: {settings.get('format')}\n"
            f"Now: {now:%A %-I:%M %p}\n"
            f"Voice breaks: {'about every ' + settings.get('voice_every_n_songs', '3') + ' songs' if voice_on else 'off (always false)'}\n\n"
            "Just aired (newest first):\n" + "\n".join(
                f"- {r['artist'] or ''} - {r['title'] or ''} ({r['kind']})" for r in recent) +
            f"\n\nCandidates (id | artist - title | category | genre | year | length | plays):\n" +
            "\n".join(_fmt(c) for c in cands) +
            f"\n\nChoose the next {n_songs} songs in play order."
        )
        out = ai.ask_json(SYSTEM, prompt, SCHEMA)
        if not out:
            return None
        added, seen_artists = [], set()
        for p in out.get("picks", []):
            tid = p.get("track_id")
            if tid not in ids:
                continue  # never trust an id that was not offered
            t = next(c for c in cands if c["id"] == tid)
            a = (t.get("artist") or "").lower()
            if a and a in seen_artists:
                continue
            seen_artists.add(a)
            if voice_on and p.get("voice_break_before"):
                scheduler.append("voice", status="pending", source="director")
            scheduler.append("song", tid, source="director")
            added.append(tid)
            if len(added) >= n_songs:
                break
        last_plan.clear()
        last_plan.update({"at": now.isoformat(timespec="seconds"), "songs": len(added),
                          "notes": out.get("notes", "")})
        log.info("director planned %d songs: %s", len(added), out.get("notes", ""))
        return dict(last_plan)
    finally:
        _busy.release()
