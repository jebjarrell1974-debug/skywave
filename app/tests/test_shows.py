"""Shows (podcasts): feed reading, downloading and airing, against a local web server."""
import functools
import http.server
import subprocess
import threading
import time
from email.utils import formatdate

import pytest

from test_core import sky  # noqa: F401  (fixture)


def item(guid, title, age_h, base, file="ep.mp3"):
    return (f"<item><guid>{guid}</guid><title>{title}</title><pubDate>{formatdate(time.time() - age_h * 3600)}</pubDate>"
            f'<enclosure url="{base}/{file}" type="audio/mpeg"/></item>')


def feed(*items):
    return ("<rss><channel><title>Cyber F.M.</title>" + "".join(items) + "</channel></rss>")


@pytest.fixture()
def site(sky, tmp_path, monkeypatch):  # noqa: F811
    web = tmp_path / "web"
    web.mkdir()
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "sine=duration=3", str(web / "ep.mp3")], check=True)
    (web / "bad.mp3").write_text("<html>not audio</html>")
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(
        http.server.SimpleHTTPRequestHandler, directory=str(web)))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_port}"
    monkeypatch.setattr(sky["shows"], "_check_public", lambda r: None)
    (web / "feed.xml").write_text(feed(
        item("a", "MON | 21 DEC 2026 | Big Tech &amp; Market Moves", 1, base),
        item("b", "MON | 21 DEC 2026 | Cybersecurity Report", 2, base),
        item("c", "SUN | 20 DEC 2026 | A.I. News", 20, base),
        item("d", "FRI | 18 DEC 2026 | Cybersecurity Report", 60, base),
        item("e", "SUN | 1 NOV 2026 | A.I. News", 1200, base)))
    yield web, base
    srv.shutdown()


def play_one(sky):  # noqa: F811
    sky["scheduler"].fill(6)
    uri = sky["main"].playout_next()
    log_id = uri.split('"')[1]
    sky["main"].playout_aired(sky["main"].Aired(log_id=log_id, title="t", artist="a"))
    return sky["db"].q1("SELECT * FROM log WHERE id=?", (int(log_id),)), uri


def test_all_editions_air_once_with_songs_between(sky, site):  # noqa: F811
    db, shows = sky["db"], sky["shows"]
    _, base = site
    assert shows.add(f"{base}/feed.xml")["added"]["title"] == "Cyber F.M."
    shows.download_new()
    kinds, titles = [], []
    for _ in range(12):
        shows.queue_due()
        row, uri = play_one(sky)
        kinds.append(row["kind"])
        if row["kind"] == "show":
            titles.append(db.q1("SELECT edition FROM episodes WHERE id=?", (row["episode_id"],))["edition"])
            assert 'artist="Cyber F.M."' in uri and "liq_cross_duration" in uri
    assert titles == ["A.I. News", "Cybersecurity Report", "Big Tech & Market Moves"]
    assert kinds[:7] == ["show", "song", "song", "show", "song", "song", "show"]
    assert db.q1("SELECT COUNT(*) n FROM episodes WHERE status='aired'")["n"] == 3


def test_new_episode_is_picked_up_and_old_ones_are_not(sky, site):  # noqa: F811
    db, shows = sky["db"], sky["shows"]
    web, base = site
    shows.add(f"{base}/feed.xml")
    db.ex("UPDATE episodes SET status='aired' WHERE status='new'")
    (web / "feed.xml").write_text(feed(item("new", "TUE | A.I. News", 0, base), item("late", "x | Old one", 500, base),
                                       item("a", "same", 1, base)))
    shows.refresh_all()  # checked a moment ago: nothing to do yet
    assert not db.q("SELECT 1 FROM episodes WHERE status='new'")
    db.ex("UPDATE shows SET last_checked=0")
    shows.refresh_all()
    assert [r["guid"] for r in db.q("SELECT guid FROM episodes WHERE status='new'")] == ["new"]


def test_play_now_auto_off_and_rebuild(sky, site):  # noqa: F811
    db, shows, main, sch = sky["db"], sky["shows"], sky["main"], sky["scheduler"]
    _, base = site
    sid = shows.add(f"{base}/feed.xml")["added"]["id"]
    main.shows_toggle(sid, main.ShowToggle(auto_air=False))
    shows.download_new()
    assert shows.queue_due() is None
    sch.fill(6)
    old = db.q1("SELECT id FROM episodes WHERE guid='e'")["id"]
    main.episode_play(old)
    main.log_clear()
    assert [u["title"] for u in sch.upcoming()] == ["SUN | 1 NOV 2026 | A.I. News"]
    shows.remove(sid)
    assert sch.upcoming() == [] and not list(sky["config"].SHOWS_DIR.iterdir())


def test_bad_audio_never_reaches_the_air(sky, site):  # noqa: F811
    db, shows = sky["db"], sky["shows"]
    web, base = site
    (web / "f2.xml").write_text(feed(item("x", "broken", 1, base, "bad.mp3")))
    shows.add(f"{base}/f2.xml")
    for _ in range(shows.MAX_ATTEMPTS):
        shows.download_new()
    assert db.q1("SELECT status FROM episodes")["status"] == "failed"
    assert shows.queue_due() is None


def test_home_network_addresses_are_refused(sky):  # noqa: F811
    for url in ("http://127.0.0.1/feed", "http://192.168.10.49:8080/", "http://100.75.105.53/x"):
        with pytest.raises(sky["shows"].ShowError):
            sky["shows"].add(url)


def test_spotify_link_finds_the_public_feed(sky, monkeypatch):  # noqa: F811
    shows = sky["shows"]
    hits = [{"collectionName": "Cyber FM", "artistName": "Someone", "feedUrl": "https://x.test/rss"},
            {"collectionName": "Cyber Radio", "feedUrl": "https://y.test/rss"}, {"collectionName": "Cyber FM"}]
    monkeypatch.setattr(shows, "_get_json", lambda url, params: {"title": "Cyber F.M."} if "oembed" in url else {"results": hits})
    link = "https://open.spotify.com/show/033JNI1rasI7PBObCVDCmk?si=x"
    assert [c["feed_url"] for c in shows.find(link)] == ["https://x.test/rss"]
    hits.clear()
    with pytest.raises(shows.ShowError, match="no public feed"):
        shows.find(link)


def test_milestone_1_database_is_upgraded(sky):  # noqa: F811
    db = sky["db"]
    db.ex("ALTER TABLE log DROP COLUMN episode_id")
    db.ex("ALTER TABLE tracks DROP COLUMN pool")
    db.ex("ALTER TABLE tracks DROP COLUMN intro_sec")
    db._conn.close()
    db._conn = None
    assert db.q("SELECT episode_id FROM log") == []
    assert sky["library"].scan(measure_loudness=False)["updated"] == 12
