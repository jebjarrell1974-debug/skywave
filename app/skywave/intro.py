"""Estimate a TALK-SAFE window: how long the host can speak before the song 'arrives'.

⚠️ This is NOT vocal detection. Vocal onset needs source separation; mid/side fails because
much of the Gold library is mono. What IS measurable is the first sustained ENERGY RISE after
the opening, which in most arrangements is where the song fills out.

Safety comes from TWO things, not from the estimate being right:
  * the estimate is capped and biased early
  * the song is DUCKED under the voice for the whole window, so an early vocal sounds like a
    normal radio talk-over rather than a clash
"""
import logging
import statistics
import subprocess
import sys

logger = logging.getLogger("skywave.intro")

WIN = 0.25
SAMPLES = int(44100 * WIN)
FLOOR, CEIL = 4.0, 20.0

def _rms(path, dur=45.0):
    af = (f"aresample=44100,pan=mono|c0=0.5*c0+0.5*c1,"
          f"asetnsamples=n={SAMPLES}:p=0,astats=metadata=1:reset=1,"
          f"ametadata=print:key=lavfi.astats.Overall.RMS_level:file=-")
    out = subprocess.run(["ffmpeg","-hide_banner","-nostats","-t",str(dur),"-i",path,
                          "-af",af,"-f","null","-"], capture_output=True, text=True, timeout=120)
    vals=[]
    for line in out.stdout.splitlines():
        if "RMS_level=" in line:
            v=line.split("=")[1].strip()
            vals.append(-90.0 if v in ("-inf","nan") else float(v))
    return vals

def talk_window(path, rise=3.0, sustain=0.75):
    e=_rms(path)
    if len(e) < 24: return None, {}
    # skip leading near-silence
    start=0
    while start < len(e) and e[start] < -60: start += 1
    usable=e[start:]
    if len(usable) < 24: return None, {}
    base_n=max(int(3.0/WIN),4)
    baseline=statistics.median(usable[:base_n])
    need=max(int(sustain/WIN),2)
    found=None
    for i in range(base_n, len(usable)-need):
        if all(usable[j] > baseline + rise for j in range(i,i+need)):
            found=(start+i)*WIN
            break
    raw = found if found is not None else CEIL
    return round(max(FLOOR, min(raw, CEIL)),2), {
        "baseline":round(baseline,1), "raw":None if found is None else round(found,2),
        "lead_silence":round(start*WIN,2)}

if __name__ == "__main__":  # pragma: no cover
    for p in sys.argv[1:]:
        w,info=talk_window(p)
        print(f"  {p.split(chr(47))[-1][:50]:52s} talk={' none' if w is None else f'{w:5.2f}s'}  {info}")


def window_for(track_id: int, path: str) -> float | None:
    """Talk window for a track, measured once and remembered. None if it cannot be measured."""
    from . import db
    row = db.q1("SELECT intro_sec FROM tracks WHERE id=?", (track_id,))
    if row is not None and row["intro_sec"] is not None:
        v = float(row["intro_sec"])
        return None if v < 0 else v
    try:
        w, info = talk_window(path)
    except Exception:
        logger.exception("intro measurement failed for %s", path)
        w, info = None, {}
    db.ex("UPDATE tracks SET intro_sec=? WHERE id=?", (-1.0 if w is None else w, track_id))
    logger.info("intro measured: %.2fs %s (%s)", w or -1, info, path.split("/")[-1][:48])
    return w
