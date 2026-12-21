"""Mix a music bed under a spoken break.

Settings come from research saved in the project memory (RADIO-PRODUCTION-audio-specs):
  * duck the bed 10-15 dB under the voice (Audacity ships 12) — measured here at ~14 dB
  * dip the bed around 1-4 kHz so the voice cuts through instead of just sitting on top
  * pre-roll the bed before the voice and let it tail after, so the break breathes
  * finish at -16 LUFS (AES streaming guidance ceiling; -14 is a music-platform number
    and forces heavy limiting)

⚠️ sidechaincompress ENDS WITH ITS SIDECHAIN, so the voice leg must be apad-ded to the full
length or the bed is cut off dead the instant the voice stops (no tail at all).
"""
import logging
import random
import re
import shutil
import subprocess
from pathlib import Path

from . import config, db

log = logging.getLogger("skywave.bed")

BED_DIR = config.DATA_DIR / "beds"
PRE_ROLL = 0.6      # bed starts this far ahead of the voice
TAIL = 1.6          # and runs on this long after it
DUCK_THRESHOLD = 0.030
DUCK_RATIO = 14
DUCK_ATTACK = 12    # ms
DUCK_RELEASE = 420  # ms
BED_GAIN_DB = -7
VOICE_EQ_HZ = 2200  # where to carve the hole in the bed
VOICE_EQ_GAIN = -7
# ⚠️ Breaks must match whatever the STATION actually runs at, not a textbook number.
# Measured 2026-12-21: this stream sits near -13.3 LUFS and library tracks run -11 to -15,
# so a -16 break is audibly quieter than the music. Tunable via the voice_target_lufs setting.
DEFAULT_TARGET_LUFS = -14.0


def available() -> list[Path]:
    if not BED_DIR.is_dir():
        return []
    return sorted(p for p in BED_DIR.glob("*.mp3") if p.stat().st_size > 10000)


def pick(slot: str, seed: int) -> Path | None:
    """Same slot type tends to get the same bed, so the station stays recognisable."""
    beds = available()
    if not beds:
        return None
    preferred = {"promo": "smooth", "id": "afro"}.get(slot or "")
    if preferred:
        for b in beds:
            if preferred in b.stem:
                return b
    return beds[random.Random(f"{slot}:{seed}").randrange(len(beds))]


def _duration(path: Path) -> float:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
        capture_output=True, text=True, timeout=30)
    try:
        return float(out.stdout.strip())
    except ValueError:
        return 0.0


def apply(voice_path: Path, bed_path: Path, dest: Path) -> bool:
    """Mix voice over bed into dest. Returns False and leaves dest alone on any failure."""
    vd = _duration(voice_path)
    if vd <= 0:
        return False
    total = vd + PRE_ROLL + TAIL
    tmp = dest.with_suffix(".mixing.mp3")
    delay_ms = int(PRE_ROLL * 1000)
    fade_out_at = max(total - TAIL, 0.1)
    try:
        target = float(db.setting("voice_target_lufs") or DEFAULT_TARGET_LUFS)
    except ValueError:
        target = DEFAULT_TARGET_LUFS
    fc = (
        f"[1:a]aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo,asplit=2[vmix][vsc];"
        f"[0:a]aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo,"
        f"atrim=0:{total:.3f},asetpts=PTS-STARTPTS,"
        f"equalizer=f={VOICE_EQ_HZ}:t=q:w=1.6:g={VOICE_EQ_GAIN},"
        f"afade=t=in:st=0:d=0.4,afade=t=out:st={fade_out_at:.3f}:d={TAIL:.2f},"
        f"volume={BED_GAIN_DB}dB[bed];"
        # ⚠️ apad: without it the ducker stops with the voice and the bed tail vanishes
        f"[vsc]adelay={delay_ms}|{delay_ms},volume=3dB,apad=whole_dur={total:.3f}[sc];"
        f"[bed][sc]sidechaincompress=threshold={DUCK_THRESHOLD}:ratio={DUCK_RATIO}:"
        f"attack={DUCK_ATTACK}:release={DUCK_RELEASE}:makeup=1:level_sc=1[ducked];"
        f"[vmix]adelay={delay_ms}|{delay_ms}[vd];"
        f"[ducked][vd]amix=inputs=2:duration=longest:normalize=0[out]"
    )
    cmd = ["ffmpeg", "-y", "-v", "error", "-stream_loop", "-1", "-i", str(bed_path),
           "-i", str(voice_path), "-filter_complex", fc, "-map", "[out]",
           "-ac", "2", "-ar", "44100", "-c:a", "libmp3lame", "-b:a", "192k", str(tmp)]
    try:
        subprocess.run(cmd, check=True, capture_output=True, timeout=180)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as e:
        err = getattr(e, "stderr", b"") or b""
        log.warning("bed mix failed: %s", err.decode("utf-8", "replace")[-400:])
        tmp.unlink(missing_ok=True)
        return False
    if tmp.stat().st_size < 2000:
        tmp.unlink(missing_ok=True)
        return False

    # ⚠️ Single-pass loudnorm undershoots badly on clips this short (asked -14, got -16).
    # Measure what we actually produced, then apply the exact gain needed.
    measured = _loudness(tmp)
    if measured is None:
        shutil.move(str(tmp), str(dest))
        return True
    delta = target - measured
    tmp2 = dest.with_suffix(".level.mp3")
    try:
        subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-i", str(tmp),
             "-af", f"volume={delta:.2f}dB,alimiter=limit=0.95",
             "-ac", "2", "-ar", "44100", "-c:a", "libmp3lame", "-b:a", "192k", str(tmp2)],
            check=True, capture_output=True, timeout=120)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
        shutil.move(str(tmp), str(dest))
        return True
    tmp.unlink(missing_ok=True)
    shutil.move(str(tmp2), str(dest))
    return True


def _loudness(path: Path) -> float | None:
    """Integrated LUFS, or None if it cannot be measured."""
    try:
        out = subprocess.run(
            ["ffmpeg", "-hide_banner", "-nostats", "-i", str(path),
             "-filter_complex", "ebur128", "-f", "null", "-"],
            capture_output=True, text=True, timeout=120)
    except subprocess.TimeoutExpired:
        return None
    hits = re.findall(r"^\s+I:\s+(-?\d+\.\d+)\s+LUFS", out.stderr, re.M)
    return float(hits[-1]) if hits else None
