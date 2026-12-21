"""Writes DJ breaks with no AI call at all.

voice.write_script() needs an Anthropic key to invent a break at 4am with nobody watching.
For an attended run the words can be written ahead of time, which costs nothing. The copy here
was authored by Claude in-session; this module only fills in the live details.
"""
import random
import re

from .onair import sayable, version
from .tidbits import for_track

BAD = re.compile(r"(?i)(mix|edit|clean|dirty|acapella|bpm|intro|outro|\*|[\(\)\[\]])")


def _ok(s: str) -> bool:
    """Never put a mangled tag in front of the microphone."""
    return bool(s) and len(s) <= 46 and not BAD.search(s)


# {pa}/{pt} previous artist/title · {na}/{nt} next · {st} station · {tod} part of day
# {fact} tidbit about the song just played · {pool} pool brand · {remixer} who remixed it

BACK_TEASE = [
    "That was {pa}, {pt}, here on {st}. Coming up next, {na}.",
    "{pt} from {pa} on {st}. Stay with me — {na} {nv} on the way.",
    "That's {pa} with {pt}. You're locked into {st}, and {na} {nv} next.",
    "{pa}, {pt}, on {st}. Hang tight, we've got {na} coming your way.",
    "That was {pt}. More music in a moment on {st} — here comes {na}.",
    "{pt} from {pa}. Keep it right here on {st}, {na} {nv} up next.",
]
# with a fact — the good stuff
BACK_FACT = [
    "That was {pa}, {pt} — {fact} You're on {st}. {na} {nv} next.",
    "{pt} from {pa}. {fact} More music now on {st}.",
    "That's {pa} with {pt} — {fact} This is {st}.",
    "{pa}, {pt}. {fact} Coming up on {st}, {na}.",
]
# naming the mix
BACK_POOL = [
    "That's {pa}, {pt} — {pool}, on {st}. {na} {nv} next.",
    "{pt} from {pa} there, {pool}. You're on {st}.",
    "{pa} with {pt}, and that is {pool}. More music on {st}.",
]
BACK_REMIX = [
    "That was {pa}, {pt} — {remixer} on the remix. This is {st}.",
    "{pt} from {pa}, reworked there by {remixer}. You're on {st}, {na} {nv} next.",
    "{pa}, {pt}, and that's the {remixer} edit on {st}.",
]
TEASE_POOL = [
    "Coming up on {st}, {na} — {pool}.",
    "{na} {nv} next on {st}, and we're taking {pool}.",
]
BACK_ONLY = [
    "That was {pa} with {pt}, right here on {st}.",
    "{pt} from {pa}. You're listening to {st}.",
    "A little {pt} there from {pa}. This is {st}.",
]
TEASE_ONLY = [
    "You're on {st}. Coming up next, {na}.",
    "This is {st} — {nt} from {na}, next.",
    "More music on {st}. Here's {na}.",
]
# Reusable: identical text every time, so it is synthesized ONCE and replayed forever.
STATION_ID = [
    "You're listening to {st}.",
    "This is {st} — the music you grew up on, and the music you're growing into.",
    "{st}. More music, less talk.",
    "Non-stop favourites. This is {st}.",
]
PROMO = [
    "This is {st}, playing the biggest songs of right now alongside the ones you haven't heard "
    "in years. No repeats, no filler — just the good stuff, all day long.",

    "Every hour on {st} we dig a little deeper into the vault. Current hits, the records that "
    "defined a decade, and the odd surprise you forgot you loved.",

    "{st} — built in a back room, running on good speakers and better taste. Tell a friend "
    "where you heard it.",

    "You're hearing the edits here that you won't hear anywhere else — Funkymix, Ultimix, "
    "X-Mix, the versions the clubs actually play. That's {st}.",
]


def _caps(text: str) -> str:
    """Capitalize after sentence-ending punctuation — tidbits are written to follow a title."""
    out, cap = [], True
    for ch in text:
        out.append(ch.upper() if cap and ch.isalpha() else ch)
        if ch.isalpha() or ch.isdigit():
            cap = False
        elif ch in ".!?":
            cap = True
    return "".join(out)


def _tod(hour: int) -> str:
    if hour < 5:   return "late night"
    if hour < 12:  return "this morning"
    if hour < 17:  return "this afternoon"
    if hour < 21:  return "this evening"
    return "tonight"


def compose(prev: dict | None, nxt: dict | None, station: str, hour: int, seed: int) -> tuple[str, str]:
    """Return (slot, text). slot labels the break kind, for the log and for reuse."""
    rnd = random.Random(seed)

    pa = pt = na = nt = fact = pool = remixer = None
    if prev:
        a, t = sayable(prev.get("artist", ""), prev.get("title", ""))
        if _ok(a) and _ok(t):
            pa, pt = a, t
            fact = for_track(a, t)   # cleaned lead artist/title — never a feat. credit
            v = version(prev.get("title", ""))
            pool, remixer = v["pool"], v["remixer"]
    if nxt:
        a, t = sayable(nxt.get("artist", ""), nxt.get("title", ""))
        if _ok(a) and _ok(t):
            na, nt = a, t

    # a collaboration is plural: "Eminem and Nate Dogg ARE on the way"
    nv = "are" if (na and (" and " in na or " & " in na)) else "is"
    f = {"st": station, "tod": _tod(hour), "pa": pa, "pt": pt, "na": na, "nt": nt,
         "fact": fact, "pool": pool, "remixer": remixer, "nv": nv}

    # reusable breaks: promo every 7th, bare ID every 5th — synthesized once, replayed free
    if seed % 7 == 3:
        return "promo", _caps(rnd.choice(PROMO).format(**f))
    if seed % 5 == 2:
        return "id", _caps(rnd.choice(STATION_ID).format(**f))

    # prefer the most interesting break the data supports
    if fact and pa and pt:
        pools = [("back_fact", BACK_FACT)]
    elif pool and pa and pt:
        pools = [("back_pool", BACK_POOL), ("back_tease", BACK_TEASE)]
    elif remixer and pa and pt:
        pools = [("back_remix", BACK_REMIX), ("back_tease", BACK_TEASE)]
    elif pa and pt and na:
        pools = [("back_tease", BACK_TEASE)]
    elif pa and pt:
        pools = [("back", BACK_ONLY)]
    elif na:
        pools = [("tease", TEASE_ONLY)]
    else:
        return "id", _caps(rnd.choice(STATION_ID).format(**f))

    for slot, pool_list in pools:
        usable = [c for c in pool_list if all(f.get(k) for k in re.findall(r"\{(\w+)\}", c))]
        if usable:
            return slot, _caps(re.sub(r"\s{2,}", " ", rnd.choice(usable).format(**f)).strip())
    return "id", rnd.choice(STATION_ID).format(**f)
