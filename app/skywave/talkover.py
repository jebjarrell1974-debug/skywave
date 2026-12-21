"""Bake a DJ break ON TOP of the next song's intro, so the host talks over the record.

Why bake instead of cue points: the Liquidsoap script runs a 6 s crossfade and has no cue_cut,
so a cue_in approach would smear the very moment we are trying to land on. Baking keeps all the
timing in Python and needs no change to the playout engine.

⚠️ The talk window is an ESTIMATE (see intro.py) — it is NOT vocal detection. Safety comes from
ducking the song under the voice for the whole window, so an early vocal sounds like an ordinary
radio talk-over instead of a clash.

⚠️ Uses the DRY voice, never the bed-mixed one: over a song, the SONG is the bed.
"""
import logging
import re
import shutil
import subprocess
from pathlib import Path

from . import config, db

log = logging.getLogger("skywave.talkover")

START = 0.8          # let the record establish before the host comes in
MARGIN = 0.4         # stop this far short of the estimated arrival
# ⚠️ The raw ElevenLabs voice is ~-21 dB mean while a mastered song is ~-8: at the original
# 9 dB duck the host was INAUDIBLE under the record (verified against a silent-voice control
# bake: only +-2 dB of speech-band difference). The voice is now normalised to a target so
# this cannot drift when ElevenLabs output level changes.
VOICE_TARGET_LUFS = -13.0   # a shade hotter than the song, so the host sits on top
DUCK_THRESHOLD = 0.020
DUCK_RATIO = 20
DUCK_ATTACK = 15
DUCK_RELEASE = 500
DEFAULT_TARGET_LUFS = -14.0


def fits(voice_seconds: float, window: float | None) -> bool:
    """Can this break be said inside the song's talk window?"""
    if not window:
        return False
    return (START + voice_seconds + MARGIN) <= window


def _duration(path: Path) -> float:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                          "-of", "csv=p=0", str(path)], capture_output=True, text=True, timeout=60)
    try:
        return float(out.stdout.strip())
    except ValueError:
        return 0.0


def _loudness(path: Path) -> float | None:
    try:
        out = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(path),
                              "-filter_complex", "ebur128", "-f", "null", "-"],
                             capture_output=True, text=True, timeout=300)
    except subprocess.TimeoutExpired:
        return None
    hits = re.findall(r"^\s+I:\s+(-?\d+\.\d+)\s+LUFS", out.stderr, re.M)
    return float(hits[-1]) if hits else None


def bake(song_path: Path, voice_dry: Path, dest: Path, gain_db: float | None = None) -> bool:
    """Full song with the break mixed over its intro. False on any failure, dest untouched."""
    vd = _duration(voice_dry)
    sd = _duration(song_path)
    if vd <= 0 or sd <= 0:
        return False
    delay_ms = int(START * 1000)
    pre_gain = f"volume={gain_db:.2f}dB," if gain_db is not None else ""
    v_loud = _loudness(voice_dry)
    v_gain = 0.0 if v_loud is None else max(min(VOICE_TARGET_LUFS - v_loud, 18.0), -6.0)
    tmp = dest.with_suffix(".baking.mp3")
    fc = (
        f"[1:a]aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo,asplit=2[vmix][vsc];"
        f"[0:a]aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo,{pre_gain}"
        f"equalizer=f=2200:t=q:w=1.6:g=-4[song];"
        # ⚠️ apad or the ducker stops with the voice and the song stays ducked / cuts
        f"[vsc]adelay={delay_ms}|{delay_ms},volume={v_gain + 6:.2f}dB,apad=whole_dur={sd:.3f}[sc];"
        f"[song][sc]sidechaincompress=threshold={DUCK_THRESHOLD}:ratio={DUCK_RATIO}:"
        f"attack={DUCK_ATTACK}:release={DUCK_RELEASE}:makeup=1:level_sc=1[ducked];"
        f"[vmix]adelay={delay_ms}|{delay_ms},volume={v_gain:.2f}dB[vd];"
        f"[ducked][vd]amix=inputs=2:duration=first:normalize=0[out]"
    )
    cmd = ["ffmpeg", "-y", "-v", "error", "-i", str(song_path), "-i", str(voice_dry),
           "-filter_complex", fc, "-map", "[out]",
           "-ac", "2", "-ar", "44100", "-c:a", "libmp3lame", "-b:a", "192k", str(tmp)]
    try:
        subprocess.run(cmd, check=True, capture_output=True, timeout=600)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as e:
        err = getattr(e, "stderr", b"") or b""
        log.warning("talkover bake failed: %s", err.decode("utf-8", "replace")[-400:])
        tmp.unlink(missing_ok=True)
        return False
    if tmp.stat().st_size < 10000:
        tmp.unlink(missing_ok=True)
        return False

    try:
        target = float(db.setting("voice_target_lufs") or DEFAULT_TARGET_LUFS)
    except ValueError:
        target = DEFAULT_TARGET_LUFS
    measured = _loudness(tmp)
    if measured is None:
        shutil.move(str(tmp), str(dest))
        return True
    tmp2 = dest.with_suffix(".level.mp3")
    try:
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(tmp),
                        "-af", f"volume={target - measured:.2f}dB,alimiter=limit=0.95",
                        "-ac", "2", "-ar", "44100", "-c:a", "libmp3lame", "-b:a", "192k", str(tmp2)],
                       check=True, capture_output=True, timeout=600)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
        shutil.move(str(tmp), str(dest))
        return True
    tmp.unlink(missing_ok=True)
    shutil.move(str(tmp2), str(dest))
    return True
