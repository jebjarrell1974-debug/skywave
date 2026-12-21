"""Shows: follows podcast feeds, downloads new episodes and puts them on the air between songs."""
import ipaddress
import logging
import re
import socket
import subprocess
import threading
import time
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urlparse

import httpx

from . import config, db, library, scheduler

log = logging.getLogger("skywave.shows")
_download_lock = threading.Lock()

CHECK_EVERY = 600             # seconds between looks at each feed
BACKLOG_DAYS = 3              # when a show is added, only air editions at most this old
MAX_FEED = 20 * 1024 * 1024
MAX_AUDIO = 400 * 1024 * 1024
MAX_ATTEMPTS = 5
ITUNES = "{http://www.itunes.com/dtds/podcast-1.0.dtd}"


class ShowError(Exception):
    """A problem worth showing to the person using the dashboard."""


# ---------------------------------------------------------------- fetching
def _check_public(request: httpx.Request) -> None:
    """Feeds are written by strangers: never let one point us at a machine on the home network."""
    if request.url.scheme not in ("http", "https"):
        raise ShowError("Only web addresses can be used")
    try:
        found = socket.getaddrinfo(request.url.host, None)
    except OSError:
        raise ShowError(f"Could not find {request.url.host}")
    if not all(ipaddress.ip_address(a[4][0]).is_global for a in found):
        raise ShowError(f"{request.url.host} is not a public address")


def _client() -> httpx.Client:
    return httpx.Client(follow_redirects=True, timeout=30, headers={"User-Agent": "Skywave/1.0 (podcast client)"},
                        event_hooks={"request": [_check_public]})


def _get(url: str, params: dict | None = None) -> bytes:
    try:
        with _client() as c, c.stream("GET", url, params=params) as r:
            r.raise_for_status()
            body = bytearray()
            for chunk in r.iter_bytes():
                body += chunk
                if len(body) > MAX_FEED:
                    raise ShowError("That feed is too large")
            return bytes(body)
    except (httpx.HTTPError, httpx.InvalidURL) as e:
        raise ShowError(f"Could not reach {urlparse(url).hostname}: {e}")


def _get_json(url: str, params: dict) -> dict:
    import json
    try:
        return json.loads(_get(url, params))
    except ValueError:
        raise ShowError(f"{urlparse(url).hostname} sent an unexpected answer")


# ---------------------------------------------------------------- finding the feed
def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (s or "").lower())


def _directory(results: list[dict]) -> list[dict]:
    return [{"title": r.get("collectionName") or "", "author": r.get("artistName") or "", "feed_url": r["feedUrl"]}
            for r in results if r.get("feedUrl")]


def find(link: str) -> list[dict]:
    """Turn a link or a name into candidate feeds: [{title, author, feed_url}]."""
    link = link.strip()
    u = urlparse(link)
    if u.scheme in ("http", "https"):
        host = u.hostname or ""
        if host.endswith("spotify.com"):
            if "/show/" not in u.path:
                raise ShowError("Use the link of the show itself, not of one episode")
            # Spotify does not hand out audio, so look the show's own public feed up by name.
            name = _get_json("https://open.spotify.com/oembed", {"url": f"https://open.spotify.com{u.path}"}).get("title")
            exact = [c for c in _search(name or "") if _norm(c["title"]) == _norm(name)]
            if not exact:
                raise ShowError(f"“{name}” has no public feed in the podcast directory. "
                                "It may be on Spotify only; if you have its RSS address, paste that.")
            return exact
        if host.endswith("podcasts.apple.com"):
            m = re.search(r"/id(\d+)", u.path)
            if not m:
                raise ShowError("That Apple Podcasts link has no show in it")
            return _directory(_get_json("https://itunes.apple.com/lookup", {"id": m[1]}).get("results", []))
        return [{"title": "", "author": "", "feed_url": link}]
    return _search(link)


def _search(name: str) -> list[dict]:
    return _directory(_get_json("https://itunes.apple.com/search",
                                {"media": "podcast", "term": name, "limit": "25"}).get("results", []))


# ---------------------------------------------------------------- feeds
def edition_of(title: str) -> str:
    """"FRI | 18 DEC 2026 | Cybersecurity Report" -> "Cybersecurity Report"."""
    return title.rsplit("|", 1)[1].strip() if "|" in title else ""


def parse_feed(body: bytes) -> dict:
    if b"<!ENTITY" in body:
        raise ShowError("That feed is not safe to read")
    try:
        channel = ET.fromstring(body).find("channel")
    except ET.ParseError:
        channel = None
    if channel is None:
        raise ShowError("That address is not a podcast feed")
    episodes = []
    for item in channel.findall("item"):
        enc = item.find("enclosure")
        url = (enc.get("url") or "").strip() if enc is not None else ""
        if not url or (enc.get("type") or "").startswith("video"):
            continue
        try:
            published = parsedate_to_datetime(item.findtext("pubDate") or "").timestamp()
        except ValueError:
            continue
        title = " ".join((item.findtext("title") or "Untitled").split())
        episodes.append({"guid": (item.findtext("guid") or url).strip(), "title": title,
                         "edition": edition_of(title), "published": published, "audio_url": url})
    return {"title": (channel.findtext("title") or "Untitled show").strip(),
            "author": (channel.findtext(f"{ITUNES}author") or "").strip(), "episodes": episodes}


def add(link: str) -> dict:
    found = find(link)
    if not found:
        raise ShowError("No show found with that name")
    if len(found) > 1:
        return {"choices": found}
    url = found[0]["feed_url"]
    feed = parse_feed(_get(url))
    if not feed["episodes"]:
        raise ShowError("That feed has no audio episodes")
    if db.q1("SELECT id FROM shows WHERE feed_url=?", (url,)):
        raise ShowError(f"{feed['title']} is already on the station")
    now = time.time()
    show_id = db.ex("INSERT INTO shows(feed_url, title, author, last_checked, added_at) VALUES (?,?,?,?,?)",
                    (url, feed["title"], feed["author"], now, now))
    # Start with the newest episode of each edition; the rest of the back catalogue stays available to play.
    fresh, editions = set(), set()
    for e in sorted(feed["episodes"], key=lambda e: -e["published"]):
        if e["published"] > now - BACKLOG_DAYS * 86400 and _norm(e["edition"]) not in editions:
            editions.add(_norm(e["edition"]))
            fresh.add(e["guid"])
    _store(show_id, feed["episodes"], lambda e: "new" if e["guid"] in fresh else "skipped")
    log.info("added show %s (%d episodes, %d to air)", feed["title"], len(feed["episodes"]), len(fresh))
    return {"added": {"id": show_id, "title": feed["title"], "author": feed["author"]}}


def _store(show_id: int, episodes: list[dict], status) -> None:
    with db.tx() as c:
        for e in episodes:
            c.execute("""INSERT OR IGNORE INTO episodes(show_id, guid, title, edition, published, audio_url, status)
                         VALUES (?,?,?,?,?,?,?)""",
                      (show_id, e["guid"], e["title"], e["edition"], e["published"], e["audio_url"], status(e)))
            c.execute("UPDATE episodes SET audio_url=? WHERE show_id=? AND guid=?",
                      (e["audio_url"], show_id, e["guid"]))


def refresh_all() -> None:
    for s in db.q("SELECT * FROM shows WHERE COALESCE(last_checked,0)<?", (time.time() - CHECK_EVERY,)):
        error = None
        try:
            _store(s["id"], parse_feed(_get(s["feed_url"]))["episodes"],
                   # Anything old that turns up late (a re-published archive) does not flood the air.
                   lambda e: "new" if e["published"] > time.time() - BACKLOG_DAYS * 86400 else "skipped")
        except ShowError as e:
            error = str(e)
            log.warning("%s: %s", s["title"], e)
        db.ex("UPDATE shows SET last_checked=?, error=? WHERE id=?", (time.time(), error, s["id"]))


# ---------------------------------------------------------------- episodes
def _duration(path: Path) -> float | None:
    try:
        out = subprocess.run(["ffprobe", "-v", "error", "-protocol_whitelist", "file", "-select_streams", "a:0",
                              "-show_entries", "stream=codec_type:format=duration", "-of", "csv=p=0", str(path)],
                             capture_output=True, text=True, timeout=60).stdout.split()
        return float(out[-1]) if out and out[0].startswith("audio") else None
    except (subprocess.SubprocessError, OSError, ValueError):
        return None


def download(episode_id: int) -> bool:
    """Fetch one episode, check that it really is audio, and measure its loudness."""
    with _download_lock:
        e = db.q1("SELECT * FROM episodes WHERE id=?", (episode_id,))
        if not e:
            return False
        if e["path"] and Path(e["path"]).exists():
            return True
        config.SHOWS_DIR.mkdir(parents=True, exist_ok=True)
        ext = Path(urlparse(e["audio_url"]).path).suffix.lower()
        dest = config.SHOWS_DIR / f"ep_{e['id']}{ext if ext in config.AUDIO_EXTS else '.mp3'}"
        part = dest.with_suffix(".part")
        try:
            with _client() as c, c.stream("GET", e["audio_url"]) as r, open(part, "wb") as f:
                r.raise_for_status()
                size = 0
                for chunk in r.iter_bytes():
                    size += len(chunk)
                    if size > MAX_AUDIO:
                        raise ShowError("episode is too large")
                    f.write(chunk)
            duration = _duration(part)
            if not duration:
                raise ShowError("the download is not audio")
            part.replace(dest)
        except (httpx.HTTPError, httpx.InvalidURL, ShowError, OSError) as err:
            part.unlink(missing_ok=True)
            log.warning("download of %s failed: %s", e["title"], err)
            return False
        db.ex("UPDATE episodes SET path=?, duration=?, gain_db=? WHERE id=?",
              (str(dest), duration, library.measure_gain(dest), episode_id))
        return True


def download_new() -> None:
    for e in db.q("SELECT id, attempts FROM episodes WHERE status='new' ORDER BY published"):
        if download(e["id"]):
            db.ex("UPDATE episodes SET status='ready' WHERE id=? AND status='new'", (e["id"],))
        else:
            status = "failed" if e["attempts"] + 1 >= MAX_ATTEMPTS else "new"
            db.ex("UPDATE episodes SET attempts=attempts+1, status=? WHERE id=? AND status='new'", (status, e["id"]))
    _clean_up()


def _clean_up() -> None:
    old = time.time() - config.SHOW_KEEP_DAYS * 86400
    for e in db.q("""SELECT id, path FROM episodes WHERE path IS NOT NULL AND published<? AND id NOT IN
                     (SELECT episode_id FROM log WHERE episode_id IS NOT NULL AND status IN ('ready','sent'))""", (old,)):
        # An old episode someone just asked for is kept until its file is old too.
        p = Path(e["path"])
        if p.exists() and p.stat().st_mtime > old:
            continue
        p.unlink(missing_ok=True)
        db.ex("UPDATE episodes SET path=NULL WHERE id=?", (e["id"],))


def queue_due() -> int | None:
    """Put the oldest waiting episode on next, keeping some songs between episodes."""
    if db.q1("SELECT id FROM log WHERE kind='show' AND status IN ('ready','sent')"):
        return None
    gap = int(db.setting("songs_between_shows") or 2)
    recent = [r["kind"] for r in db.q("SELECT kind FROM history WHERE kind IN ('song','show') ORDER BY id DESC LIMIT ?",
                                      (gap,))]
    if "show" in recent:
        return None
    e = db.q1("""SELECT e.id FROM episodes e JOIN shows s ON s.id=e.show_id
                 WHERE e.status='ready' AND s.auto_air=1 ORDER BY e.published LIMIT 1""")
    return scheduler.insert_show(e["id"]) if e else None


def play_now(episode_id: int) -> int:
    if not db.q1("SELECT id FROM episodes WHERE id=?", (episode_id,)):
        raise ShowError("That episode is gone")
    if not download(episode_id):
        raise ShowError("That episode could not be downloaded")
    return scheduler.insert_show(episode_id, source="manual")


def remove(show_id: int) -> None:
    db.ex("""UPDATE log SET status='removed' WHERE status IN ('ready','pending') AND episode_id IN
             (SELECT id FROM episodes WHERE show_id=?)""", (show_id,))
    paths = [r["path"] for r in db.q("SELECT path FROM episodes WHERE show_id=? AND path IS NOT NULL", (show_id,))]
    db.ex("DELETE FROM episodes WHERE show_id=?", (show_id,))
    db.ex("DELETE FROM shows WHERE id=?", (show_id,))
    for p in paths:
        Path(p).unlink(missing_ok=True)


def listing() -> list[dict]:
    out = []
    for s in db.q("SELECT * FROM shows ORDER BY title"):
        eps = db.q("""SELECT id, title, edition, published, duration, status FROM episodes
                      WHERE show_id=? ORDER BY published DESC LIMIT 12""", (s["id"],))
        out.append({**dict(s), "episodes": [dict(e) for e in eps]})
    return out
