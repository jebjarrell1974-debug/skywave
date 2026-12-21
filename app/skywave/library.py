"""Music library scanner: reads tags, durations and loudness from the music folder."""
import json
import logging
import subprocess
import time
from pathlib import Path

import mutagen

from . import config, db, onair

log = logging.getLogger("skywave.library")


def _first(tags, *keys):
    if not tags:
        return None
    for k in keys:
        v = tags.get(k)
        if v:
            v = v[0] if isinstance(v, list) else v
            return str(v).strip() or None
    return None


def read_tags(path: Path) -> dict:
    info = {"title": None, "artist": None, "album": None, "genre": None, "year": None, "duration": None}
    try:
        f = mutagen.File(path, easy=True)
    except Exception:  # unreadable file: still index it by filename
        f = None
    if f is not None:
        info["duration"] = getattr(f.info, "length", None)
        t = f.tags
        info["title"] = _first(t, "title")
        info["artist"] = _first(t, "artist", "albumartist")
        info["album"] = _first(t, "album")
        info["genre"] = _first(t, "genre")
        y = _first(t, "date", "year")
        if y and y[:4].isdigit():
            info["year"] = int(y[:4])
    if not info["title"]:
        stem = path.stem
        if " - " in stem and not info["artist"]:
            info["artist"], info["title"] = [s.strip() for s in stem.split(" - ", 1)]
        else:
            info["title"] = stem
    return info


def measure_gain(path: Path, target_lufs: float = -14.0) -> float | None:
    """EBU R128 loudness via ffmpeg; returns the dB change to reach the target."""
    try:
        out = subprocess.run(
            ["ffmpeg", "-hide_banner", "-nostats", "-t", "240", "-i", str(path),
             "-af", f"loudnorm=I={target_lufs}:print_format=json", "-f", "null", "-"],
            capture_output=True, text=True, timeout=120,
        ).stderr
        blob = out[out.rindex("{"): out.rindex("}") + 1]
        measured = float(json.loads(blob)["input_i"])
        if measured < -70:
            return None
        return max(-12.0, min(12.0, target_lufs - measured))
    except Exception:
        return None


def category_for(path: Path) -> str:
    rel = path.relative_to(config.MUSIC_DIR)
    return rel.parts[0] if len(rel.parts) > 1 else "General"


def scan(measure_loudness: bool = True) -> dict:
    root = config.MUSIC_DIR
    seen: set[str] = set()
    added = updated = 0
    now = time.time()
    if not root.exists():
        return {"added": 0, "updated": 0, "removed": 0, "total": 0, "error": f"{root} not found"}
    for p in sorted(root.rglob("*")):
        if not p.is_file() or p.suffix.lower() not in config.AUDIO_EXTS or p.name.startswith("."):
            continue
        sp = str(p)
        seen.add(sp)
        mtime = p.stat().st_mtime
        row = db.q1("SELECT id, mtime FROM tracks WHERE path=?", (sp,))
        if row and row["mtime"] == mtime:
            continue
        t = read_tags(p)
        gain = measure_gain(p) if measure_loudness else None
        cat = category_for(p)
        # which DJ pool this came from — checks the filename too, the brand is often only there
        pool = onair.pool_key(t["title"] or "", p.name)
        if row:
            db.ex("""UPDATE tracks SET title=?, artist=?, album=?, genre=?, year=?, duration=?, category=?,
                     gain_db=COALESCE(?, gain_db), pool=?, mtime=?, enabled=1 WHERE id=?""",
                  (t["title"], t["artist"], t["album"], t["genre"], t["year"], t["duration"], cat, gain,
                   pool, mtime, row["id"]))
            updated += 1
        else:
            db.ex("""INSERT INTO tracks(path, title, artist, album, genre, year, duration, category, gain_db,
                     pool, added_at, mtime) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                  (sp, t["title"], t["artist"], t["album"], t["genre"], t["year"], t["duration"], cat, gain,
                   pool, now, mtime))
            added += 1
    removed = 0
    for r in db.q("SELECT id, path FROM tracks WHERE enabled=1"):
        if r["path"] not in seen:
            db.ex("UPDATE tracks SET enabled=0 WHERE id=?", (r["id"],))
            removed += 1
    total = db.q1("SELECT COUNT(*) n FROM tracks WHERE enabled=1")["n"]
    log.info("library scan: +%d ~%d -%d (total %d)", added, updated, removed, total)
    return {"added": added, "updated": updated, "removed": removed, "total": total}


def categories() -> list[str]:
    return [r["category"] for r in db.q(
        "SELECT category FROM tracks WHERE enabled=1 GROUP BY category ORDER BY category")]
