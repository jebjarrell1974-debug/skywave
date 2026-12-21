import os
from pathlib import Path


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


MUSIC_DIR = Path(env("MUSIC_DIR", "/music"))
DATA_DIR = Path(env("DATA_DIR", "/data"))
VOICE_DIR = DATA_DIR / "voice"
SHOWS_DIR = DATA_DIR / "shows"
DB_PATH = DATA_DIR / "skywave.db"

STATION_NAME = env("STATION_NAME", "Skywave Radio")
ADMIN_USER = env("ADMIN_USER", "admin")
ADMIN_PASSWORD = env("ADMIN_PASSWORD", "changeme-dashboard")
PLAYOUT_TOKEN = env("PLAYOUT_TOKEN", "changeme-internal")

LIQUIDSOAP_HOST = env("LIQUIDSOAP_HOST", "playout")
LIQUIDSOAP_PORT = int(env("LIQUIDSOAP_PORT", "1234"))

ANTHROPIC_API_KEY = env("ANTHROPIC_API_KEY")
CLAUDE_MODEL = env("CLAUDE_MODEL", "claude-opus-5-5")
ELEVENLABS_API_KEY = env("ELEVENLABS_API_KEY")
ELEVENLABS_VOICE_ID = env("ELEVENLABS_VOICE_ID")
ELEVENLABS_MODEL = env("ELEVENLABS_MODEL", "eleven_multilingual_v2")

AUDIO_EXTS = {".mp3", ".flac", ".ogg", ".oga", ".opus", ".m4a", ".aac", ".wav"}

# Downloaded episodes are deleted after this many days.
SHOW_KEEP_DAYS = int(env("SHOW_KEEP_DAYS", "14"))

# How many items the log keeps ready ahead of air.
LOG_AHEAD = 6

DEFAULT_SETTINGS = {
    "station_name": STATION_NAME,
    "format": "Adult hits: upbeat, familiar, positive. Mix newer songs with proven favourites.",
    "dj_persona": "Warm, quick, upbeat host. Keeps breaks under 15 seconds. Never cheesy.",
    "clock": "",  # comma-separated categories; empty = rotate through every category
    "artist_separation_min": "60",
    "title_separation_min": "180",
    "ai_director": "off",
    "voice_tracking": "off",
    "voice_every_n_songs": "3",
    "songs_between_shows": "2",
    # A show that is only on Spotify: played on the dashboard through Spotify's own player.
    "spotify_show": "https://open.spotify.com/show/033JNI1rasI7PBObCVDCmk",
}
