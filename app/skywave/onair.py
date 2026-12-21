"""Turn DJ-pool tags into something a human would say out loud.

Two jobs:
  sayable()  -> clean artist/title for a natural read
  version()  -> the pool brand / mix type / remixer, because on a DJ-pool station that IS content
"""
import re

JUNK = re.compile(r"""(?ix)
    \b(acapella|accapella|instrumental|intro|outro|extended|exten|short|long|quick|flat|
       clean|dirty|explicit|super|starter|edit|remix|rmx|mix|re-?drum|redrum|transition|
       segue|hype|bootleg|mashup|blend|vip|radio|club|dub|version|ver|main|aa|ab|
       snip|snippet|loop|tool|wav|mp3|bpm|dj|ck|cut|slam|hard|open|closer|
       lyrics?|hq|hd|audio|official|video|full|remaster(ed)?|mono|stereo|cutdown|
       party\s*break)\b
""")
JUNK_SUB = re.compile(r"(?i)(mix|edit|acapella|accapella|instrumental|bootleg|mashup|redrum|"
                      r"snippet|extended|explicit|karaoke|transition)")
BY_WHO   = re.compile(r"(?i)\bby\s+\S")
KEYBPM   = re.compile(r"(?i)(?<!\w)(\d{1,2}[AB])\s*[-–]?\s*(\d{2,3})(?!\w)")
BAREBPM  = re.compile(r"(?i)(?<!\w)(?:bpm\s*)?1\d{2}(?:\.\d)?(?!\w)\s*$")
BRACKETS = re.compile(r"[\(\[\{]([^\)\]\}]*)[\)\]\}]")
FEAT     = re.compile(r"(?i)\s*\b(?:feat\.?|ft\.?|featuring|with)\b\s*.*$")
MULTISP  = re.compile(r"\s{2,}")

# ── version / pool metadata the host should actually mention ──────────────────
POOLS = [
    (re.compile(r"(?i)\bfunky\s*mix\b"),  "the Funkymix"),
    (re.compile(r"(?i)\bult[iy]-?\s*(?:re)?mix\b"), "the Ultimix"),
    (re.compile(r"(?i)\bkwik\s*mix\b"),   "the kwikMIX"),
    (re.compile(r"(?i)\bx-?mix(r)?\b"),   "the X-Mix"),
    (re.compile(r"(?i)\bmastermix\b"),    "the Mastermix"),
    (re.compile(r"(?i)\bstarjack\b"),     "the Starjack edit"),
    (re.compile(r"(?i)\bselect\s*mix\b"), "the Select Mix"),
    (re.compile(r"(?i)\bhot\s*tracks\b"), "the Hot Tracks edit"),
]
SHAPES = [
    (re.compile(r"(?i)\bacc?apella\b"),      "an acapella"),
    (re.compile(r"(?i)\bextended\b"),        "the extended mix"),
    (re.compile(r"(?i)\bbootleg\b"),         "a bootleg"),
    (re.compile(r"(?i)\bmash-?up\b"),        "a mashup"),
    (re.compile(r"(?i)\bvip\b"),             "the VIP mix"),
    (re.compile(r"(?i)\bdub\b"),             "the dub"),
    (re.compile(r"(?i)\bre-?drum\b"),        "a redrum"),
    (re.compile(r"(?i)\bradio\s*(edit|mix)\b"), "the radio edit"),
    (re.compile(r"(?i)\bclub\s*(mix|edit)\b"),  "the club mix"),
    (re.compile(r"(?i)\bremix\b"),           "a remix"),
]
# "(Rick Wonder Edit)", "(Galo Remix)", "by Mark Roberts", "- Tall Boys Halloween Remix"
NAMED = re.compile(r"(?i)[\(\[]\s*([A-Z][\w'’.\-]*(?:\s+[A-Z&][\w'’.\-]*){0,3})\s+"
                   r"(?:remix|rmx|edit|mix|bootleg|flip|refix|rework)\s*[\)\]]")
BYNAME = re.compile(r"(?i)\bby\s+((?:DJ\s+)?[A-Z][\w'’.\-]*(?:\s+[A-Z][\w'’.\-]*){0,2})")
# "(Michael Brun Mix / ...)" and "- Tiësto Remix"
NAMED2 = re.compile(r"(?i)[\(\[]\s*((?:DJ\s+)?[A-Z][\w'’.\-]*(?:\s+[A-Z&][\w'’.\-]*){0,3})\s+"
                    r"(?:remix|rmx|edit|mix|bootleg|flip|refix|rework)\b")
NAMED3 = re.compile(r"(?i)\s[-–]\s((?:DJ\s+)?[A-Z\u00C0-\u024F][\w'’.\-\u00C0-\u024F]*"
                    r"(?:\s+[A-Z&][\w'’.\-]*){0,2})\s+(?:remix|rmx|edit|mix|bootleg|flip)\b")

_STOP = {"the","a","an","original","official","club","radio","extended","clean","dirty",
         "short","long","intro","outro","super","main","vocal","dirty","instrumental"}


def version(title: str) -> dict:
    """{'pool':..,'shape':..,'remixer':..} — any may be None."""
    t = title or ""
    pool = next((lbl for rx, lbl in POOLS if rx.search(t)), None)
    shape = next((lbl for rx, lbl in SHAPES if rx.search(t)), None)

    remixer = None
    m = BYNAME.search(t) or NAMED.search(t) or NAMED2.search(t) or NAMED3.search(t)
    if m:
        cand = MULTISP.sub(" ", m.group(1)).strip(" .-")
        words = [w for w in cand.split() if w.lower() not in _STOP]
        # "DJ" leads a name, it is not junk there; only reject if nothing real is left
        real = [w for w in words if not JUNK.fullmatch(w) or w.lower() == "dj"]
        if len(real) == 1 and real[0].lower() == "dj":
            real = []
        words = real
        if words and 1 <= len(words) <= 4:
            remixer = " ".join(words)
    # a pool brand is not a person
    if remixer and any(rx.search(remixer) for rx, _ in POOLS):
        remixer = None
    return {"pool": pool, "shape": shape, "remixer": remixer}


def _drop_bracket(m):
    inner = m.group(1)
    if JUNK.search(inner) or JUNK_SUB.search(inner) or KEYBPM.search(inner) or BY_WHO.search(inner):
        return ""
    return "" if len(inner) > 28 else m.group(0)


def _shouty(s: str) -> bool:
    """True when tags are SHOUTING — all caps, or an all-caps word sat next to normal words."""
    if not s:
        return False
    if s.isupper() or re.search(r"[A-Z]{4,}", s):
        return True
    words = [w for w in re.findall(r"[A-Za-z']+", s) if len(w) >= 2]
    shouted = [w for w in words if w.isupper()]
    return bool(shouted) and len(shouted) < len(words)   # mixed = sloppy, not an acronym band name


def _titlecase(s: str, force: bool = False) -> str:
    """force=True when the tag is mixed-case sloppy, so even GET / LIL / YOU get cased.
    Short all-caps tokens are only preserved as acronyms (DMX, TLC, 112) when the WHOLE
    string is shouting, which is the one case they are probably a real name."""
    small = {"a","an","and","the","of","in","on","at","to","for","or","nor","but","with","from","by","vs"}
    # short words that are never band acronyms, however they are capitalised in the tag
    never_acronym = {"lil","get","you","the","and","for","out","off","pt","ft","my","me","we",
                     "up","on","in","it","is","so","no","go","da","do","be","da","all","now",
                     "one","two","her","him","his","too","not","but","can","got","put","let"}
    words, out = s.split(), []
    for i, w in enumerate(words):
        if w.isupper() and len(w) > 1 and re.fullmatch(r"[A-Z0-9'&.\-]+", w):
            keep = (not force) and len(w) <= 3 and w.isalpha() and w.lower() not in never_acronym
            w = w if keep else w.title()
        lw = w.lower()
        out.append(w if i == 0 or lw not in small else lw)
    return " ".join(out)


def clean_title(t: str) -> str:
    t = t or ""
    t = BRACKETS.sub(_drop_bracket, t)
    t = KEYBPM.sub("", t)
    t = re.sub(r"(?i)\s[-–]\s[^-–]*\b(remix|edit|mix|version|bootleg|mashup|intro|outro)\b.*$", "", t)
    t = FEAT.sub("", t)
    t = BAREBPM.sub("", t)
    TRAIL = re.compile(r"(?i)[\s\-–—/|]+(" + "|".join([
        "ck cut","cut","clean","dirty","explicit","short","long","quick","flat","intro","outro",
        "extended","acapella","accapella","instrumental","dub","main","aa","ab","snip","snippet",
        "hype","transition","xmix","x-mix","xmixr","party break","break","cutdown","party",
    ]) + r")\s*$")
    prev = None
    while prev != t:
        prev = t
        t = TRAIL.sub("", t).rstrip(" -–—_|/.")
    t = re.sub(r"[\(\[\{\)\]\}]", "", t)
    t = t.strip(" -–—_|/~\t")
    t = MULTISP.sub(" ", t)
    if _shouty(t):
        t = _titlecase(t, force=True)
    return t.strip()


def clean_artist(a: str) -> str:
    a = a or ""
    a = FEAT.sub("", a)
    a = re.sub(r"\s*[,&/·•|]\s*", " and ", a, count=1)
    a = re.sub(r"\s*[,&/·•|]\s*.*$", "", a)
    a = BRACKETS.sub("", a)
    a = MULTISP.sub(" ", a).strip(" -–—_|/")
    if _shouty(a):
        a = _titlecase(a, force=not a.isupper())
    return a.strip()


def sayable(artist: str, title: str) -> tuple[str, str]:
    return clean_artist(artist), clean_title(title)


# ── genre / pool lock ─────────────────────────────────────────────────────────
POOL_KEYS = [
    (re.compile(r"(?i)\bult[iy]-?\s*(?:re)?mix\b"), "ultimix"),
    (re.compile(r"(?i)\bfunky\s*mix\b"),        "funkymix"),
    (re.compile(r"(?i)\bkwik\s*mix\b"),         "kwikmix"),
    (re.compile(r"(?i)\bx-?mix(r)?\b"),          "xmix"),
    (re.compile(r"(?i)\bmastermix\b"),           "mastermix"),
    (re.compile(r"(?i)\bstarjack\b"),            "starjack"),
    (re.compile(r"(?i)\bselect\s*mix\b"),       "selectmix"),
    (re.compile(r"(?i)\bhot\s*tracks\b"),       "hottracks"),
]


def pool_key(*parts: str) -> str | None:
    """Which DJ pool a track came from. Checks the TITLE and the FILENAME, because the brand
    is often only in the filename ("Beyonce-Ego(Ultimix).mp3" tags its title as just "Ego")."""
    blob = " ".join(p for p in parts if p)
    for rx, key in POOL_KEYS:
        if rx.search(blob):
            return key
    return None
