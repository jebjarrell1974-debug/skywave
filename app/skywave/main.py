"""Skywave control app: library, log, rotation, AI director, voice tracker, dashboard and API."""
import html
import logging
import os
import secrets
import socket
import threading
import time
from pathlib import Path

from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse, HTMLResponse, FileResponse, PlainTextResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from pydantic import BaseModel

from . import ai, config, db, director, library, scheduler, shows, voice

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
log = logging.getLogger("skywave")

security = HTTPBasic()
STATIC = Path(__file__).parent / "static"


def admin(creds: HTTPBasicCredentials = Depends(security)) -> str:
    ok_user = secrets.compare_digest(creds.username.encode(), config.ADMIN_USER.encode())
    ok_pass = secrets.compare_digest(creds.password.encode(), config.ADMIN_PASSWORD.encode())
    if not (ok_user and ok_pass):
        raise HTTPException(401, "Wrong username or password", headers={"WWW-Authenticate": "Basic"})
    return creds.username


def playout(x_playout_token: str = Header("")) -> None:
    if not secrets.compare_digest(x_playout_token.encode(), config.PLAYOUT_TOKEN.encode()):
        raise HTTPException(403, "bad playout token")


# ---------------------------------------------------------------- background worker
def _worker() -> None:
    last_scan = 0.0
    while True:
        try:
            if time.time() - last_scan > 600:
                library.scan()
                last_scan = time.time()
            ahead = len(scheduler.upcoming())
            if director.enabled() and ahead < 4:
                director.plan()
            scheduler.fill(config.LOG_AHEAD)  # rotation always tops up, so the log never runs dry
            shows.queue_due()
            voice.render_pending()
        except Exception:
            log.exception("worker loop error")
        time.sleep(3)


def _shows_worker() -> None:
    # Separate thread: slow downloads must never hold up the log.
    while True:
        try:
            shows.refresh_all()
            shows.download_new()
        except Exception:
            log.exception("shows worker error")
        time.sleep(60)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    db.conn()
    config.VOICE_DIR.mkdir(parents=True, exist_ok=True)
    threading.Thread(target=_worker, daemon=True, name="skywave-worker").start()
    threading.Thread(target=_shows_worker, daemon=True, name="skywave-shows").start()
    yield


app = FastAPI(title="Skywave", docs_url="/api/docs", redoc_url=None, lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["GET"], allow_headers=["*"])


# ---------------------------------------------------------------- playout engine endpoints
def _annotate(fields: dict, path: str) -> str:
    def esc(v) -> str:
        return str(v).replace("\\", "\\\\").replace('"', '\\"')
    inner = ",".join(f'{k}="{esc(v)}"' for k, v in fields.items() if v is not None)
    return f"annotate:{inner}:{path}"


# On the public radio hostname, "/" must never reach the admin UI (it would just 401).
# Middleware runs BEFORE route dependencies, so this redirects before auth is evaluated.
PUBLIC_HOSTS = {"radio.kybercypher.com"}


@app.middleware("http")
async def _public_root_to_player(request: Request, call_next):
    host = (request.headers.get("host") or "").split(":")[0].lower()
    if host in PUBLIC_HOSTS and request.url.path in ("/", ""):
        return RedirectResponse("/listen", status_code=302)
    return await call_next(request)


@app.get("/playout/next", response_class=PlainTextResponse, dependencies=[Depends(playout)])
def playout_next() -> str:
    item = scheduler.pop_next()
    if not item:
        scheduler.fill(config.LOG_AHEAD)
        item = scheduler.pop_next()
    if not item:
        return ""
    if item["kind"] == "voice":
        return _annotate({"skywave_id": item["id"], "title": "DJ break",
                          "artist": db.setting("station_name")}, item["path"])
    # A baked talk-over is already levelled and already has the track gain in it,
    # so it must NOT be amplified again.
    baked = item.get("path")
    if baked and os.path.exists(baked):
        return _annotate({"skywave_id": item["id"], "title": item.get("title"),
                          "artist": item.get("artist")}, baked)
    gain = item.get("gain_db")
    if item["kind"] == "show":
        # Short crossfade so music never covers the end of the talking.
        return _annotate({"skywave_id": item["id"], "title": item["title"], "artist": item["artist"],
                          "liq_cross_duration": "0.5", "liq_fade_in": "0.", "liq_fade_out": "0.",
                          "liq_amplify": f"{gain:.2f} dB" if gain is not None else None}, item["track_path"])
    return _annotate({"skywave_id": item["id"],
                      "liq_amplify": f"{gain:.2f} dB" if gain is not None else None}, item["track_path"])


class Aired(BaseModel):
    log_id: str | None = None
    filename: str | None = None
    title: str | None = None
    artist: str | None = None
    source: str | None = None


@app.post("/playout/aired", dependencies=[Depends(playout)])
def playout_aired(a: Aired) -> dict:
    log_id = int(a.log_id) if a.log_id and a.log_id.isdigit() else None
    src = "live" if a.source == "live" else ("log" if log_id else a.source)
    scheduler.mark_aired(log_id, a.title, a.artist, src)
    return {"ok": True}


# ---------------------------------------------------------------- public
def _now_playing() -> dict | None:
    r = db.q1("SELECT * FROM history ORDER BY aired_at DESC LIMIT 1")
    if not r:
        return None
    d = dict(r)
    if d.get("kind") == "show":
        e = db.q1("SELECT e.duration FROM log l JOIN episodes e ON e.id=l.episode_id WHERE l.id=?", (d["log_id"],))
        if e:
            d.update(dict(e))
    if d.get("track_id"):
        t = db.q1("SELECT duration, category, album, year FROM tracks WHERE id=?", (d["track_id"],))
        if t:
            d.update(dict(t))
    return d


@app.get("/api/public/nowplaying")
def public_now_playing() -> dict:
    np = _now_playing()
    nxt = next((u for u in scheduler.upcoming(5) if u["kind"] in ("song", "show")), None)
    return {
        "station": db.setting("station_name"),
        "now": {k: np.get(k) for k in ("title", "artist", "album", "year", "aired_at", "duration")} if np else None,
        "next": {"title": nxt["title"], "artist": nxt["artist"]} if nxt else None,
        "recent": [dict(r) for r in db.q(
            "SELECT title, artist, aired_at FROM history WHERE kind='song' ORDER BY aired_at DESC LIMIT 10")],
    }


# ---------------------------------------------------------------- dashboard + admin API
@app.get("/", dependencies=[Depends(admin)])
def dashboard():
    return FileResponse(STATIC / "index.html")


@app.get("/api/state", dependencies=[Depends(admin)])
def state() -> dict:
    lib = db.q1("SELECT COUNT(*) n, COALESCE(SUM(duration),0) secs FROM tracks WHERE enabled=1")
    return {
        "now": _now_playing(),
        "upcoming": scheduler.upcoming(20),
        "history": [dict(r) for r in db.q("SELECT * FROM history ORDER BY aired_at DESC LIMIT 15")],
        "settings": db.get_settings(),
        "library": {"tracks": lib["n"], "hours": round(lib["secs"] / 3600, 1),
                    "categories": library.categories()},
        "ai": {"claude": ai.available(), "voice": voice.configured(), "model": config.CLAUDE_MODEL,
               "last_plan": director.last_plan},
    }


@app.get("/api/library", dependencies=[Depends(admin)])
def library_search(q: str = "", category: str = "", limit: int = 50) -> list[dict]:
    sql = "SELECT id, title, artist, album, genre, year, duration, category, play_count, last_played FROM tracks WHERE enabled=1"
    args: list = []
    if q:
        sql += " AND (title LIKE ? OR artist LIKE ? OR album LIKE ?)"
        args += [f"%{q}%"] * 3
    if category:
        sql += " AND category=?"
        args.append(category)
    sql += " ORDER BY artist, title LIMIT ?"
    args.append(min(limit, 500))
    return [dict(r) for r in db.q(sql, args)]


@app.post("/api/library/scan", dependencies=[Depends(admin)])
def library_scan() -> dict:
    return library.scan()


class TrackRef(BaseModel):
    track_id: int


@app.post("/api/log/request", dependencies=[Depends(admin)])
def log_request(t: TrackRef) -> dict:
    if not db.q1("SELECT id FROM tracks WHERE id=? AND enabled=1", (t.track_id,)):
        raise HTTPException(404, "track not found")
    return {"log_id": scheduler.insert_next(t.track_id)}


@app.delete("/api/log/{log_id}", dependencies=[Depends(admin)])
def log_remove(log_id: int) -> dict:
    db.ex("UPDATE log SET status='removed' WHERE id=? AND status IN ('ready','pending')", (log_id,))
    return {"ok": True}


class Move(BaseModel):
    direction: str  # up | down


@app.post("/api/log/{log_id}/move", dependencies=[Depends(admin)])
def log_move(log_id: int, m: Move) -> dict:
    items = scheduler.upcoming(100)
    idx = next((i for i, it in enumerate(items) if it["id"] == log_id), None)
    if idx is None:
        raise HTTPException(404, "not in log")
    j = idx - 1 if m.direction == "up" else idx + 1
    if 0 <= j < len(items):
        a, b = items[idx], items[j]
        with db.tx() as c:
            c.execute("UPDATE log SET position=? WHERE id=?", (b["position"], a["id"]))
            c.execute("UPDATE log SET position=? WHERE id=?", (a["position"], b["id"]))
    return {"ok": True}


@app.post("/api/log/clear", dependencies=[Depends(admin)])
def log_clear() -> dict:
    """Drop the automatic part of the log (keeps manual requests and shows); it refills within seconds."""
    db.ex("UPDATE log SET status='removed' WHERE status IN ('ready','pending') AND source!='manual' AND kind!='show'")
    return {"ok": True}


# ---------------------------------------------------------------- shows (podcasts)
@app.get("/api/shows", dependencies=[Depends(admin)])
def shows_list() -> list[dict]:
    return shows.listing()


class ShowLink(BaseModel):
    link: str


@app.post("/api/shows", dependencies=[Depends(admin)])
def shows_add(s: ShowLink) -> dict:
    """Add a show from a Spotify or Apple Podcasts link, an RSS address, or a name.
    Returns {"added": show} or, when several shows match, {"choices": [...]}."""
    try:
        return shows.add(s.link)
    except shows.ShowError as e:
        raise HTTPException(400, str(e))


class ShowToggle(BaseModel):
    auto_air: bool


@app.post("/api/shows/{show_id}", dependencies=[Depends(admin)])
def shows_toggle(show_id: int, t: ShowToggle) -> dict:
    db.ex("UPDATE shows SET auto_air=? WHERE id=?", (int(t.auto_air), show_id))
    return {"ok": True}


@app.delete("/api/shows/{show_id}", dependencies=[Depends(admin)])
def shows_remove(show_id: int) -> dict:
    shows.remove(show_id)
    return {"ok": True}


@app.post("/api/episodes/{episode_id}/play", dependencies=[Depends(admin)])
def episode_play(episode_id: int) -> dict:
    try:
        return {"log_id": shows.play_now(episode_id)}
    except shows.ShowError as e:
        raise HTTPException(400, str(e))


def _liquidsoap(cmd: str) -> str:
    with socket.create_connection((config.LIQUIDSOAP_HOST, config.LIQUIDSOAP_PORT), timeout=5) as s:
        s.sendall(f"{cmd}\nquit\n".encode())
        chunks = []
        while True:
            b = s.recv(4096)
            if not b:
                break
            chunks.append(b)
    return b"".join(chunks).decode(errors="replace")


@app.post("/api/skip", dependencies=[Depends(admin)])
def skip() -> dict:
    try:
        return {"ok": True, "reply": _liquidsoap("skip").strip()}
    except OSError as e:
        raise HTTPException(502, f"playout engine unreachable: {e}")


@app.post("/api/settings", dependencies=[Depends(admin)])
def update_settings(values: dict[str, str]) -> dict:
    allowed = set(config.DEFAULT_SETTINGS)
    for k, v in values.items():
        if k in allowed:
            db.set_setting(k, str(v))
    return db.get_settings()


@app.post("/api/director/plan", dependencies=[Depends(admin)])
def director_plan() -> dict:
    if not ai.available():
        raise HTTPException(400, "Add ANTHROPIC_API_KEY to .env to use the AI director")
    log_clear()
    result = director.plan()
    if not result:
        raise HTTPException(502, "The AI director could not build a plan; rotation rules are covering")
    return result


class Say(BaseModel):
    text: str = ""


@app.post("/api/voice/break", dependencies=[Depends(admin)])
def voice_break(s: Say) -> dict:
    """Queue a DJ break next: your own words, or blank to let the AI write it."""
    if not voice.configured():
        raise HTTPException(400, "Add ANTHROPIC_API_KEY, ELEVENLABS_API_KEY and ELEVENLABS_VOICE_ID to .env")
    r = db.q1("SELECT MIN(position) p FROM log WHERE status IN ('ready','pending')")
    pos = (r["p"] - 0.5) if r and r["p"] is not None else 1.0
    log_id = scheduler.append("voice", status="pending", source="manual", text=s.text.strip() or None,
                              position=pos)
    threading.Thread(target=voice.render_pending, daemon=True).start()
    return {"log_id": log_id}


LISTEN_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex,nofollow">
<title>%(station)s</title>
<style>
 :root{--bg:#0a0d12;--fg:#e8eaf0;--dim:#8891a4;--accent:#39d0d8;--line:#1d242e}
 *{box-sizing:border-box}
 body{margin:0;min-height:100vh;background:var(--bg);color:var(--fg);
      font:16px/1.5 ui-sans-serif,system-ui,-apple-system,Segoe UI,Roboto,sans-serif;
      display:grid;place-items:center;padding:24px}
 .card{width:100%%;max-width:440px;text-align:center}
 .station{font-size:13px;letter-spacing:.22em;text-transform:uppercase;color:var(--accent);margin-bottom:28px}
 .live{display:inline-flex;align-items:center;gap:7px;font-size:11px;letter-spacing:.14em;
       text-transform:uppercase;color:var(--dim);margin-bottom:18px}
 .dot{width:7px;height:7px;border-radius:50%%;background:#e0483d;animation:p 2s ease-in-out infinite}
 @keyframes p{0%%,100%%{opacity:1}50%%{opacity:.25}}
 #title{font-size:25px;font-weight:600;margin:0 0 6px;overflow-wrap:anywhere}
 #artist{font-size:17px;color:var(--dim);margin:0 0 34px;overflow-wrap:anywhere}
 button{appearance:none;border:1px solid var(--line);background:#121820;color:var(--fg);
        width:84px;height:84px;border-radius:50%%;cursor:pointer;font-size:27px;line-height:1;
        transition:.15s;display:grid;place-items:center;margin:0 auto}
 button:hover{border-color:var(--accent);color:var(--accent)}
 .hint{margin-top:26px;font-size:12px;color:var(--dim)}
 a{color:var(--dim)}
</style></head>
<body><div class="card">
 <div class="station">%(station)s</div>
 <div class="live"><span class="dot"></span><span>On air</span></div>
 <h1 id="title">&hellip;</h1>
 <p id="artist"></p>
 <button id="b" aria-label="Play">&#9654;</button>
 <audio id="a" preload="none" src="/radio.mp3"></audio>
 <div class="hint">Direct stream: <a href="/radio.mp3">/radio.mp3</a></div>
</div>
<script>
 const a=document.getElementById('a'),b=document.getElementById('b');
 b.onclick=()=>{ if(a.paused){ a.src='/radio.mp3?t='+Date.now(); a.play(); b.innerHTML='&#10073;&#10073;'; }
                 else { a.pause(); b.innerHTML='&#9654;'; } };
 async function now(){
   try{ const r=await fetch('/api/public/nowplaying',{cache:'no-store'}); const d=await r.json();
        if(d && d.now){ document.getElementById('title').textContent=d.now.title||'';
                        document.getElementById('artist').textContent=d.now.artist||''; }
   }catch(e){}
 }
 now(); setInterval(now,10000);
</script></body></html>"""


@app.get("/listen", response_class=HTMLResponse)
def listen() -> str:
    """Public player page. Deliberately NO admin dependency, and the only app route
    the radio tunnel exposes besides /api/public/nowplaying."""
    return LISTEN_PAGE % {"station": html.escape(db.setting("station_name") or "Skywave Radio")}
