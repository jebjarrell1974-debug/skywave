# Skywave — our own AI radio station

Original code. Built on two open-source engines used by AzuraCast and LibreTime:
**Liquidsoap** (playout: crossfades, live DJ takeover, never-silent fallback) and **Icecast** (streaming to listeners).
Our part is the control app: music library, rotation log, AI program director, AI voice tracker, dashboard and API.

## Run it (any always-on computer at home with Docker)

```bash
cp .env.example .env        # change every password; add the AI keys if you have them
# put music in ./music  (sub-folders = categories, e.g. music/Power, music/Gold)
docker compose up -d --build
```

| What | Where |
|---|---|
| Dashboard (login = ADMIN_USER / ADMIN_PASSWORD) | http://THIS-COMPUTER:8080 |
| The stream listeners hear | http://THIS-COMPUTER:8000/radio.mp3 |
| Now-playing JSON for a website | http://THIS-COMPUTER:8080/api/public/nowplaying |
| Live DJ input (BUTT, Mixxx, OBS: Icecast, mount `/live`, user `source`, LIVE_DJ_PASSWORD) | THIS-COMPUTER:8005 |
| API docs | http://THIS-COMPUTER:8080/api/docs |

No music yet? `./scripts/make-test-music.sh` makes 12 tagged test tones so you can hear it work.

To let the public listen, forward port 8000 on the router (or use a Cloudflare Tunnel). Keep 8080 private
(home network or Tailscale only).

## What it does today (milestone 1)

- **Library**: scans the music folder every 10 minutes, reads tags, measures loudness (EBU R128) so every song plays at the same level.
- **Log + rotation**: keeps the next 6 items ready. Category clock, artist separation, song separation, least-recently-played first.
- **Shows (podcasts)**: paste a Spotify or Apple Podcasts link, an RSS address or a name in the dashboard's Shows box. New episodes are found within 10 minutes, downloaded, levelled and aired once, with songs in between. "Play next" replays any of the latest 12. Spotify does not give its audio to other players, so a Spotify link works only when the show also has a public feed.
- **Spotify show player**: a show that is only on Spotify plays on the dashboard page through Spotify's own player, and the radio on that page pauses while it plays. It is not part of the stream.
- **Playout**: 6-second smart crossfades, live DJ takes over instantly when they connect and hands back when they leave, emergency audio if anything fails. No dead air.
- **Dashboard**: on air, up next (move / remove), library search with "Play next", skip, history, station settings.
- **AI program director** (needs `ANTHROPIC_API_KEY`): Claude plans the next 8 songs from *our* library using the station format, time of day and what just aired. It can only pick songs it was offered; the rules engine keeps the log full if the AI is slow or down.
- **AI voice tracking** (needs Claude + `ELEVENLABS_API_KEY` + `ELEVENLABS_VOICE_ID`): Claude writes each DJ break for the songs around it, ElevenLabs voices it, it drops into the log. A break that isn't ready in time is skipped, never waited on.

## Layout

```
docker-compose.yml      icecast + playout (liquidsoap) + app
liquidsoap/radio.liq    playout engine script
app/skywave/            control app (FastAPI + SQLite)
  library.py            scanner + loudness
  scheduler.py          the log, rotation rules
  director.py           AI program director (Claude)
  shows.py              podcast feeds, downloads, airing
  voice.py              AI voice tracker (Claude + ElevenLabs)
  main.py               API, dashboard, playout endpoints
  static/index.html     dashboard
app/tests/              tests (python -m pytest app/tests)
data/                   database + rendered voice breaks (created on first run)
```

## Before going public: licensing

Streaming music to the public needs performance + sound-recording licences. In the US that means
SoundExchange (webcasting) plus ASCAP, BMI, SESAC and GMR, or streaming through a host that already
carries them (e.g. Live365 / StreamGuys-style licensed hosting). Sort this out before sharing the link.

The same goes for other people's shows: listening at home is one thing, but get the host's permission before
putting their show on a public stream.
