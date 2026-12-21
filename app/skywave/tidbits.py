"""Short, on-air-safe facts about songs and artists in rotation.

Rules for anything added here:
  * one clause, readable in ~4 seconds, no chart positions and NO YEARS
    (the library's year tags are DJ-pool re-release years and are often wrong)
  * only well-established facts — a station that states a wrong fact sounds worse than a quiet one
  * written to drop straight after the title: "... Peg. <fact>"
"""
import re

# (artist substring, title substring or None, clause)
FACTS: list[tuple[str, str | None, str]] = [
    # ── the classics ──
    ("chordettes",      "sandman",   "a barbershop-harmony group out of Sheboygan, Wisconsin."),
    ("diamonds",        "stroll",    "one of the great Canadian vocal groups."),
    ("drifters",        "goes my baby", "that's Ben E. King on lead, and one of the first R&B records to use a string section."),
    ("della reese",     None,        "who later found a whole second career on Touched by an Angel."),
    ("matt monro",      None,        "they called him the Man with the Golden Voice — he sang the From Russia with Love theme."),
    ("hank ballard",    None,        "and it was Hank Ballard who wrote The Twist."),
    ("ray stevens",     "ahab",      "a novelty record from a man who built a career on them."),
    ("archies",         "sugar",     "a cartoon band with no actual members — that's session man Ron Dante singing."),
    ("blood sweat",     "spinning",  "written by their own frontman, David Clayton-Thomas."),
    ("three dog night", "easy to be hard", "lifted straight out of the musical Hair."),
    ("isaac hayes",     "shaft",     "the first Black composer to win the Academy Award for Best Original Song."),
    ("bowie",           "space oddity", "released just days before Apollo 11 left the pad."),
    ("maria muldaur",   "oasis",     "that gorgeous guitar solo is Amos Garrett, in one take."),
    ("labelle",         "marmalade", "cut in New Orleans with Allen Toussaint producing."),
    ("brothers johnson", None,       "produced by Quincy Jones."),
    ("who",             "squeeze box", "that's Pete Townshend on accordion, which he taught himself for the session."),
    ("rita coolidge",   "higher",    "a Jackie Wilson song, slowed right down."),
    ("bj thomas",       "don't worry baby", "a Beach Boys song, taken somewhere gentler."),
    ("tom petty",       None,        "Tom Petty and the Heartbreakers."),
    ("patti labelle",   "on my own", "Patti and Michael McDonald recorded their parts in different cities and never met for it."),
    ("bruce willis",    "respect",   "yes — that Bruce Willis, covering the Staple Singers."),
    ("bon jovi",        "blaze",     "written for Young Guns Two."),
    ("miracles",        "love machine", "the Miracles after Smokey Robinson had gone solo."),
    ("men at work",     "who can it be", "that sax hook is the late Greg Ham."),
    ("tom cochrane",    "highway",   "a Canadian road record long before Rascal Flatts got hold of it."),
    ("kris kross",      "alright",   "the kids who wore every stitch of clothing backwards."),
    ("john michael montgomery", None, "brother of Eddie Montgomery, of Montgomery Gentry."),
    ("blackstreet",     "diggity",   "Teddy Riley on the boards, with Bill Withers' Grandma's Hands underneath."),
    ("everclear",       None,        "Portland's own Everclear."),
    ("toni",            "get down",  "that's Raphael Saadiq's group, before he went solo."),
    ("112",             None,        "one of the cornerstones of the Bad Boy roster."),
    ("dr. dre",         "forgot about dre", "Eminem wrote that verse, and most of Dre's too."),
    ("afroman",         "got high",  "recorded in a bedroom in Palmdale for almost nothing."),
    ("five stairsteps", "child",     "a family group out of Chicago — five actual siblings."),
    ("nelly",           "dilemma",   "with Kelly Rowland."),
    ("santana",         "game of love", "Carlos Santana with Michelle Branch."),
    ("mad cobra",       "flex",      "one of dancehall's great crossover moments."),
    ("kevin lyttle",    "turn me on", "soca, straight out of St. Vincent."),
    ("t-pain",          None,        "the man who made Auto-Tune an instrument instead of a repair tool."),
    ("danity kane",     None,        "assembled on television, on Making the Band."),
    ("cassie",          "me & u",    "produced by Ryan Leslie, who also wrote it."),
    ("kings of leon",   "sex on fire", "three brothers and a cousin from Tennessee."),
    ("lil wayne",       "lollipop",  "the biggest single of his career."),
    ("jay sean",        "down",      "a British R&B singer who got there through Cash Money."),
    ("tag team",        "whoomp",    "a record you have heard in every arena in America."),
    ("deadmau5",        "veldt",     "named after the Ray Bradbury short story."),
    ("gotye",           "somebody",  "built on a Luiz Bonfá sample, with Kimbra answering back."),
    ("grace potter",    "tush",      "a ZZ Top cover, and she does not hold back."),
    ("notorious",       "hypnotize", "Biggie."),
    ("a$ap rocky",      None,        "with Drake, Kendrick Lamar and 2 Chainz all on one track."),
    ("j. cole",         "power trip", "with Miguel on the hook."),
    ("mike will",       "23",        "Miley Cyrus, Wiz Khalifa and Juicy J, all at once."),
    ("the-dream",       None,        "the man who wrote Umbrella and Single Ladies."),
    ("gramophonedzie",  None,        "built on an old Peggy Lee record."),
    ("company b",       "fascinated", "pure Miami freestyle."),
    ("willy chirino",   None,        "a cornerstone of Miami's Cuban salsa scene."),
    ("juvenile",        "nolia",     "named for the Magnolia projects in New Orleans."),
    ("far east movement", None,      "the Like a G6 crew."),
    ("usher",           "fallin in love", "with Pitbull."),
    ("omarion",         None,        "who came up through B2K."),
    ("nate dogg",       None,        "Long Beach's own — the most reliable hook in hip-hop."),
    ("childish gambino", None,       "which is Donald Glover, when he feels like rapping."),
    ("midnight star",   None,        "the Kentucky funk band behind No Parking on the Dance Floor."),
    ("vitamin c",       "smile",     "she fronted a rock band called Eve's Plum before all this."),
    ("pacific gas",     "are you ready", "a band that named itself after a power company."),
    ("hollies",         "carousel",  "Manchester's finest."),
    ("wham",            "freedom",   "George Michael, before he went his own way."),
    ("jay-z",           "next one",  "Jay-Z with Swizz Beatz."),
    ("ludacris",        None,        "Atlanta's own."),
    ("lil mama",        "shawty",    "with Chris Brown and T-Pain."),
    ("colby o'donis",   None,        "with Akon."),
]

_norm = lambda s: re.sub(r"[^a-z0-9 ]", "", (s or "").lower())


def for_track(artist: str, title: str) -> str | None:
    a, t = _norm(artist), _norm(title)
    for asub, tsub, fact in FACTS:
        if _norm(asub) in a and (tsub is None or _norm(tsub) in t):
            return fact
    return None
