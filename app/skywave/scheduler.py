"""The log: what plays next. Rotation rules fill it; the AI director can fill it instead;
humans can always insert, remove and reorder items."""
import logging
import os
import re
import random
import threading
import time

from . import db, library

log = logging.getLogger("skywave.scheduler")
_fill_lock = threading.Lock()


def _recent_cutoffs() -> tuple[float, float]:
    now = time.time()
    a = float(db.setting("artist_separation_min") or 60) * 60
    t = float(db.setting("title_separation_min") or 180) * 60
    return now - a, now - t


def _blocked() -> tuple[set[str], set[int]]:
    """Artists and tracks that would break separation rules (aired recently or already in the log)."""
    a_cut, t_cut = _recent_cutoffs()
    artists = {(r["artist"] or "").lower() for r in db.q(
        "SELECT artist FROM history WHERE kind='song' AND aired_at>?", (a_cut,))}
    tracks = {r["track_id"] for r in db.q(
        "SELECT track_id FROM history WHERE kind='song' AND aired_at>?", (t_cut,))}
    for r in db.q("""SELECT t.id, t.artist FROM log l JOIN tracks t ON t.id=l.track_id
                     WHERE l.status IN ('ready','pending','sent') AND l.kind='song'"""):
        artists.add((r["artist"] or "").lower())
        tracks.add(r["id"])
    artists.discard("")
    return artists, tracks


def pool_lock() -> str | None:
    """Genre lock: when set, the rotation plays ONLY tracks from that DJ pool."""
    v = (db.setting("pool_lock") or "").strip().lower()
    return v or None


def eligible(category: str | None = None, limit: int = 200) -> list[dict]:
    artists, tracks = _blocked()
    sql = "SELECT * FROM tracks WHERE enabled=1"
    args: list = []
    if category:
        sql += " AND category=?"
        args.append(category)
    lock = pool_lock()
    if lock:
        sql += " AND pool=?"
        args.append(lock)
    sql += " ORDER BY COALESCE(last_played, 0) ASC, play_count ASC"
    out = []
    for r in db.q(sql, args):
        if r["id"] in tracks or (r["artist"] or "").lower() in artists:
            continue
        out.append(dict(r))
        if len(out) >= limit:
            break
    return out


def _clock() -> list[str]:
    raw = db.setting("clock").strip()
    cats = library.categories()
    if raw:
        wanted = [c.strip() for c in raw.split(",") if c.strip()]
        valid = [c for c in wanted if c in cats]
        if valid:
            return valid
    return cats


def _clock_position() -> int:
    r = db.q1("SELECT value FROM settings WHERE key='clock_pos'")
    return int(r["value"]) if r else 0


def songs_since_last_drop() -> int:
    """Songs since the last Drops element, counting aired history plus what is already queued,
    so a drop that is merely SCHEDULED still pushes the next one away."""
    rows = [dict(r) for r in db.q(
        "SELECT track_id FROM history ORDER BY aired_at DESC LIMIT 60")]
    drop_ids = {r["id"] for r in db.q("SELECT id FROM tracks WHERE category='Drops'")}
    items = list(reversed(rows)) + [{"track_id": u.get("track_id")} for u in upcoming()]
    n = 0
    for it in reversed(items):
        if it.get("track_id") in drop_ids:
            break
        n += 1
    return n


def drop_hours() -> set[int]:
    """The clock hours a show is allowed to air in, as whole numbers 0-23."""
    raw = db.setting("drop_hours") or "7,8,9,16,17,18"
    out = set()
    for part in str(raw).replace(" ", "").split(","):
        if not part:
            continue
        try:
            h = int(part)
        except ValueError:
            continue
        if 0 <= h <= 23:
            out.add(h)
    return out


def due_drop() -> dict | None:
    """The show to air right now, or None.

    Jeb, 2026-12-21: *"Let's do one of those shows an hour. But not like every hour. Let's do
    like 3 in the morning and 3 of them after, say, 4 p.m."* So this is a CLOCK rule, not a
    spacing rule — exactly one show per listed hour, and nothing in the hours between. He also
    said he should not have to *"go into the programmer and hit a button to make it play"*, so
    nothing here waits on a human.
    """
    if (db.setting("drops_enabled") or "off").strip().lower() != "on":
        return None

    now = time.localtime()
    if now.tm_hour not in drop_hours():
        return None

    drop_ids = {r["id"] for r in db.q("SELECT id FROM tracks WHERE category='Drops'")}
    if not drop_ids:
        return None

    # ⚠️ ONE PER HOUR. Check aired history AND what is already queued: a show sitting in the
    # log has not aired yet, so history alone would queue a second one on the next fill and
    # play two back to back.
    hour_start = time.mktime((now.tm_year, now.tm_mon, now.tm_mday, now.tm_hour,
                              0, 0, now.tm_wday, now.tm_yday, now.tm_isdst))
    for r in db.q("SELECT track_id FROM history WHERE aired_at >= ?", (hour_start,)):
        if dict(r).get("track_id") in drop_ids:
            return None
    for u in upcoming():
        if u.get("track_id") in drop_ids:
            return None

    today_only = (db.setting("drops_today_only") or "off").strip().lower() == "on"
    today = time.strftime("%Y-%m-%d")
    for r in db.q("""SELECT * FROM tracks WHERE enabled=1 AND category='Drops'
                     ORDER BY COALESCE(last_played,0) ASC"""):
        d = dict(r)
        if today_only:
            m = re.search(r"(\d{4}-\d{2}-\d{2})", d["path"])
            if m and m.group(1) != today:
                continue
        return d
    return None


def pick_by_rotation() -> dict | None:
    clock = _clock()
    if not clock:
        return None
    pos = _clock_position()
    for step in range(len(clock)):
        cat = clock[(pos + step) % len(clock)]
        cands = eligible(cat, limit=5)
        if cands:
            db.set_setting("clock_pos", str((pos + step + 1) % len(clock)))
            return random.choice(cands)
    # Rules too strict for a small library: relax to least-recently-played overall.
    # ⚠️ The genre lock is NOT relaxed here — a lock the fallback ignores is not a lock.
    lock = pool_lock()
    sql = """SELECT * FROM tracks WHERE enabled=1
             AND id NOT IN (SELECT track_id FROM log WHERE status IN ('ready','pending') AND track_id IS NOT NULL)"""
    args: list = []
    if lock:
        sql += " AND pool=?"
        args.append(lock)
    sql += " ORDER BY COALESCE(last_played,0) ASC LIMIT 1"
    any_track = db.q1(sql, args)
    return dict(any_track) if any_track else None


def _tail_position() -> float:
    r = db.q1("SELECT MAX(position) p FROM log WHERE status IN ('ready','pending')")
    return (r["p"] or 0) + 1 if r else 1.0


def append(kind: str, track_id: int | None = None, source: str = "rotation", note: str | None = None,
           text: str | None = None, status: str = "ready", position: float | None = None,
           episode_id: int | None = None) -> int:
    pos = position if position is not None else _tail_position()
    return db.ex("""INSERT INTO log(position, kind, track_id, episode_id, text, status, source, note, created_at)
                    VALUES (?,?,?,?,?,?,?,?,?)""",
                 (pos, kind, track_id, episode_id, text, status, source, note, time.time()))


def insert_next(track_id: int) -> int:
    # A request replaces any copy of the same song already waiting in the log.
    db.ex("UPDATE log SET status='removed' WHERE track_id=? AND status IN ('ready','pending')", (track_id,))
    r = db.q1("SELECT MIN(position) p FROM log WHERE status IN ('ready','pending')")
    pos = (r["p"] - 1) if r and r["p"] is not None else 1.0
    return append("song", track_id, source="manual", note="Requested", position=pos)


def insert_show(episode_id: int, source: str = "show") -> int:
    """Put a show episode on as the next item, after whatever playout has already fetched."""
    db.ex("UPDATE log SET status='removed' WHERE episode_id=? AND status IN ('ready','pending')", (episode_id,))
    first = db.q1("SELECT MIN(position) p FROM log WHERE status IN ('ready','pending')")["p"]
    sent = db.q1("SELECT MAX(position) p FROM log WHERE status='sent'")["p"]
    if first is None:
        pos = (sent or 0) + 1
    elif sent is not None and sent < first:
        pos = (sent + first) / 2
    else:
        pos = first - 1
    log_id = append("show", source=source, position=pos, episode_id=episode_id)
    db.ex("UPDATE episodes SET status='queued' WHERE id=?", (episode_id,))
    return log_id


def upcoming(limit: int = 30) -> list[dict]:
    rows = db.q("""SELECT l.*, COALESCE(t.title, e.title) title, COALESCE(t.artist, s.title) artist,
                          t.category, COALESCE(t.duration, e.duration) duration FROM log l
                   LEFT JOIN tracks t ON t.id=l.track_id
                   LEFT JOIN episodes e ON e.id=l.episode_id LEFT JOIN shows s ON s.id=e.show_id
                   WHERE l.status IN ('ready','pending') ORDER BY l.position LIMIT ?""", (limit,))
    return [dict(r) for r in rows]


def songs_since_last_voice_in_log() -> int:
    n = 0
    items = [dict(r) for r in db.q("""SELECT kind FROM history ORDER BY aired_at DESC LIMIT 20""")]
    items = list(reversed(items)) + [{"kind": u["kind"]} for u in upcoming()]
    for it in reversed(items):
        if it["kind"] == "voice":
            break
        n += 1
    return n


def place_due_drop(d: dict) -> int:
    """Put a scheduled show where it will actually air inside its own hour.

    ⚠️ NOT at the tail: with a 6-deep queue of 5-minute records a show appended behind them
    airs ~30 minutes late and can slip past the hour it belongs to, losing that airing.
    ⚠️ NOT at MIN(position)-1 either: Liquidsoap PREFETCHES, so the item it is already holding
    is marked 'sent' and is invisible to a ready/pending query. Inserting ahead of it puts the
    show behind a record that is already on the way out, which is how two shows once played
    back to back. Place it strictly between the last held item and the next waiting one.
    """
    sent = db.q1("SELECT MAX(position) p FROM log WHERE status='sent'")
    nxt = db.q1("SELECT MIN(position) p FROM log WHERE status IN ('ready','pending')")
    sp = dict(sent)["p"] if sent and dict(sent)["p"] is not None else None
    rp = dict(nxt)["p"] if nxt and dict(nxt)["p"] is not None else None
    if rp is None:
        pos = (sp + 1.0) if sp is not None else 1.0
    elif sp is None or sp >= rp:
        pos = rp - 0.5
    else:
        pos = (sp + rp) / 2.0
    return append("song", d["id"], source="drop", note="scheduled show", position=pos)


def fill(target: int) -> None:
    """Top the log up to `target` items using the rotation rules."""
    from . import voice  # local import to avoid cycles

    with _fill_lock:
        # ⭐ A due show is placed FIRST and REGARDLESS of queue depth. Inside the loop it was
        # unreachable whenever the queue sat at or above target (which is most of the time), and
        # the voice branch appends two items so it routinely overshoots. due_drop() self-guards
        # against duplicates, so calling it on every fill is safe.
        due = due_drop()
        if due:
            place_due_drop(due)
            log.info("scheduled show placed: %s", due.get("title"))

        guard = 0
        while len(upcoming()) < target and guard < 50:
            guard += 1
            if voice.enabled() and songs_since_last_voice_in_log() >= int(db.setting("voice_every_n_songs") or 3):
                append("voice", status="pending", source="rotation")
                # ⚠️ Always put a song BEHIND the break, even if that overshoots the target.
                # A break is appended at the tail, and the worker renders it in the same tick;
                # with no song after it, talkover._next_song_row() finds no host track and the
                # break silently degrades to a standalone bedded one. Ignoring the target here
                # is what guarantees the host always has a record to talk over.
                nxt = pick_by_rotation()
                if nxt:
                    append("song", nxt["id"])
                continue
            t = pick_by_rotation()
            if not t:
                return
            append("song", t["id"])


def pop_next() -> dict | None:
    """Hand the next playable item to the playout engine."""
    with db.tx() as c:
        rows = c.execute("""SELECT l.*, COALESCE(t.path, e.path) AS track_path, COALESCE(t.title, e.title) title,
                                   COALESCE(t.artist, s.title) artist, COALESCE(t.gain_db, e.gain_db) gain_db
                            FROM log l LEFT JOIN tracks t ON t.id=l.track_id
                            LEFT JOIN episodes e ON e.id=l.episode_id LEFT JOIN shows s ON s.id=e.show_id
                            WHERE l.status IN ('ready','pending') ORDER BY l.position""").fetchall()
        for r in rows:
            if r["kind"] == "voice" and (r["status"] != "ready" or not r["path"]):
                # Voice break not rendered in time: drop it rather than wait (no dead air).
                c.execute("UPDATE log SET status='failed', note=COALESCE(note,'')||' skipped: not ready' WHERE id=?",
                          (r["id"],))
                continue
            if r["kind"] == "show" and not (r["track_path"] and os.path.exists(r["track_path"])):
                c.execute("UPDATE log SET status='failed', note='episode file missing' WHERE id=?", (r["id"],))
                continue
            c.execute("UPDATE log SET status='sent' WHERE id=?", (r["id"],))
            return dict(r)
    return None


def mark_aired(log_id: int | None, title: str | None, artist: str | None, source: str | None) -> None:
    item = db.q1("SELECT * FROM log WHERE id=?", (log_id,)) if log_id else None
    kind = item["kind"] if item else ("live" if source == "live" else "other")
    track_id = item["track_id"] if item else None
    now = time.time()
    db.ex("""INSERT INTO history(aired_at, log_id, track_id, kind, title, artist, source)
             VALUES (?,?,?,?,?,?,?)""", (now, log_id, track_id, kind, title, artist, source))
    if item:
        db.ex("UPDATE log SET status='aired' WHERE id=?", (log_id,))
        # Anything handed to playout before this item but never reported (skipped while
        # buffered) is closed out so it stops counting against the separation rules.
        db.ex("UPDATE log SET status='missed' WHERE status='sent' AND position<?", (item["position"],))
    if item and item["episode_id"]:
        db.ex("UPDATE episodes SET status='aired' WHERE id=?", (item["episode_id"],))
    if track_id:
        db.ex("UPDATE tracks SET last_played=?, play_count=play_count+1 WHERE id=?", (now, track_id))
