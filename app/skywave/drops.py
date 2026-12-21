# -*- coding: utf-8 -*-
"""Topping and tailing a Drops element so the stream cannot eat it.

WHY THIS EXISTS. Liquidsoap runs crossfade(fade_in=1.5, fade_out=3., duration=6.) over every
log item. On a record that is the point. On a 2.5-minute show it means the last SIX SECONDS
overlap the next track and the final three fade away — Jeb heard exactly that: "the end was
cut off... it doesn't cut off the beginning or the end or fade in and out because it's not a
song."

THE FIX IS PADDING, NOT A LIQUIDSOAP CHANGE. Give the crossfade silence to chew on at both
ends and it never reaches the speech. Changing the crossfade would alter every song on the
station to fix three files, which is the wrong trade.

Layout:  [HEAD silence] [intro ident] [gap] ...show... [gap] [outro ident] [TAIL silence]
         ^ fade_in 1.5s lands here                                          ^ 6s crossfade lands here

The idents are synthesised ONCE into data/voice/ident_*.mp3 and reused by every drop, so the
ElevenLabs cost is paid a single time no matter how many shows go through here.
"""
import logging
import subprocess
from pathlib import Path

from . import config, db

log = logging.getLogger("skywave.drops")

HEAD_SILENCE = 1.8    # > fade_in (1.5s), so the fade-in eats silence, not the first word
GAP_AFTER_INTRO = 0.35
GAP_BEFORE_OUTRO = 0.5
TAIL_SILENCE = 7.0    # > crossfade duration (6s), so the overlap eats silence, not the last word
TARGET_LUFS = -14.0

INTRO_TEXT = "Kyber Cypher Radio. Your security check-in."
OUTRO_TEXT = "Back to the music on Kyber Cypher Radio."


def _loudness(path: Path) -> float | None:
    p = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(path),
                        "-filter_complex", "ebur128", "-f", "null", "-"],
                       capture_output=True, text=True)
    for line in reversed(p.stderr.splitlines()):
        s = line.strip()
        if s.startswith("I:") and "LUFS" in s:
            try:
                return float(s.split()[1])
            except (ValueError, IndexError):
                return None
    return None


def _normalise(src: Path, dest: Path, target: float = TARGET_LUFS) -> bool:
    """Measure then apply an EXACT gain. Single-pass loudnorm undershoots on short speech."""
    cur = _loudness(src)
    gain = 0.0 if cur is None else target - cur
    r = subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(src),
                        "-af", f"volume={gain:.2f}dB,alimiter=limit=0.95",
                        "-ac", "2", "-ar", "44100", "-c:a", "libmp3lame", "-b:a", "192k",
                        str(dest)], capture_output=True, text=True)
    return r.returncode == 0 and dest.exists()


def ensure_idents() -> tuple[Path, Path] | None:
    """Synthesise the two idents once. Returns (intro, outro) or None if voice is unavailable."""
    from . import voice
    out = []
    for name, text in (("intro", INTRO_TEXT), ("outro", OUTRO_TEXT)):
        final = config.VOICE_DIR / f"ident_{name}.mp3"
        if final.exists() and final.stat().st_size > 1024:
            out.append(final)
            continue
        if not voice.configured():
            return None
        raw = config.VOICE_DIR / f"ident_{name}.raw.mp3"
        if not voice.synthesize(text, raw):
            return None
        db.ex("INSERT INTO settings(key,value) VALUES('voice_chars_spent',?) "
              "ON CONFLICT(key) DO UPDATE SET value=CAST(CAST(value AS INTEGER)+? AS TEXT)",
              (str(len(text)), len(text)))
        if not _normalise(raw, final):
            return None
        raw.unlink(missing_ok=True)
        log.info("ident synthesised: %s (%d chars)", name, len(text))
        out.append(final)
    return (out[0], out[1]) if len(out) == 2 else None


def wrap(show: Path, dest: Path) -> bool:
    """Top and tail `show` with the idents and the silence pads. Idempotent: always builds
    from the ORIGINAL show file, never from an already-wrapped one."""
    idents = ensure_idents()
    if not idents:
        log.warning("no idents available — drop left unwrapped")
        return False
    intro, outro = idents
    sil = "anullsrc=r=44100:cl=stereo"
    fc = (
        f"[0:a]aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo[i];"
        f"[1:a]aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo[s];"
        f"[2:a]aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo[o];"
        f"aevalsrc=0:d={HEAD_SILENCE}:s=44100:c=stereo[h];"
        f"aevalsrc=0:d={GAP_AFTER_INTRO}:s=44100:c=stereo[g1];"
        f"aevalsrc=0:d={GAP_BEFORE_OUTRO}:s=44100:c=stereo[g2];"
        f"aevalsrc=0:d={TAIL_SILENCE}:s=44100:c=stereo[t];"
        f"[h][i][g1][s][g2][o][t]concat=n=7:v=0:a=1[out]"
    )
    tmp = dest.with_suffix(".tmp.mp3")
    r = subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(intro), "-i", str(show),
                        "-i", str(outro), "-filter_complex", fc, "-map", "[out]",
                        "-ac", "2", "-ar", "44100", "-c:a", "libmp3lame", "-b:a", "192k",
                        str(tmp)], capture_output=True, text=True)
    if r.returncode != 0 or not tmp.exists():
        log.error("drop wrap failed: %s", (r.stderr or "")[-300:])
        tmp.unlink(missing_ok=True)
        return False
    tmp.replace(dest)
    return True
