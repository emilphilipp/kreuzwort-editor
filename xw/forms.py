"""Morphological classifier for German crossword fill quality.

Uses the igerman98 Hunspell dictionary + affix grammar (data/hunspell/de.dic
and de.aff) directly instead of brittle string heuristics, so we know *why* a
word is valid German:

  * clean lemmas, normal nominative/accusative plurals, derived lemmas
    (-ung, -chen, -in, -bar, -lich, present participle -d) -> kept as-is
  * genitives (-s/-es/-ses/-chens, proper-noun + s), dative plurals,
    declined adjectives/participles (-e/-er/-en/-em/-es), declined
    comparatives/superlatives, declined pronouns, 1st/2nd-person &
    imperative verbs, unseparated separable verbs, colloquial contractions
    -> classified as hard awkward forms (excluded at default min_score)
  * 3rd-person singular / simple past non-separable verbs -> soft penalty
    so nouns, infinitives and base adjectives are preferred while keeping
    tight grids fillable.
"""

from __future__ import annotations

import re
from collections import defaultdict
from functools import lru_cache

from .normalize import to_entry
from .wordlist import DATA

SEP_PREFIXES = (
    "ZURUECK", "HERAUS", "HINAUS", "HERAB", "WEITER", "VORBEI", "NIEDER",
    "ZUSAMMEN", "ENTGEGEN", "NACH", "AUF", "AUS", "BEI", "EIN", "MIT",
    "VOR", "WEG", "HER", "HIN", "LOS", "FEST", "AB", "AN", "UM", "ZU",
)

CONTRACTIONS = frozenset({
    "UNSRE", "UNSRER", "UNSREN", "UNSREM", "UNSRES",
    "ANDRE", "ANDREN", "ANDRER", "ANDRES", "ANDREM",
    "EURN", "NEM", "NEN", "NER", "NES",
    "HAB", "GEH", "SEH", "STEH", "GEB", "LEB", "SAG", "TU",
    "HAETT", "WAER", "KOENNT", "WUERD", "GIBTS", "GEHTS",
    "SOWAS", "NIX", "EUR",
})

# Oblique/declined pronoun & determiner forms that read awkwardly standalone.
DECLINED_PRONOUNS = frozenset({
    "ALLEM", "ALLER", "ALLEN",
    "EURE", "EURER", "EUREN", "EUREM", "EURES",
    "MEINE", "MEINER", "MEINEN", "MEINEM", "MEINES",
    "DEINE", "DEINER", "DEINEN", "DEINEM", "DEINES",
    "SEINE", "SEINER", "SEINEN", "SEINEM", "SEINES",
    "IHRE", "IHRER", "IHREN", "IHREM", "IHRES",
    "UNSERE", "UNSERER", "UNSEREN", "UNSEREM", "UNSERES",
    "DIESE", "DIESER", "DIESEN", "DIESEM", "DIESES",
    "JENE", "JENER", "JENEN", "JENEM", "JENES",
    "WELCHE", "WELCHER", "WELCHEN", "WELCHEM", "WELCHES",
    "MANCHE", "MANCHER", "MANCHEN", "MANCHEM", "MANCHES",
    "SOLCHE", "SOLCHER", "SOLCHEN", "SOLCHEM", "SOLCHES",
    "JEDE", "JEDER", "JEDEN", "JEDEM", "JEDES",
    "KEINE", "KEINER", "KEINEN", "KEINEM", "KEINES",
    "EINE", "EINER", "EINEN", "EINEM", "EINES",
    "DENEN", "DEREN", "DESSEN", "WESSEN",
})

# Common loanword -s plurals ending in consonants + homograph base words
# (prepositions, modals, adverbs) that igerman98 generates via compression tricks.
GOOD_S_PLURALS = frozenset({
    "HOTELS", "PARKS", "CHEFS", "STREIKS", "SCHECKS", "TESTS", "TRICKS",
    "TRENDS", "CLUBS", "KLUBS", "TEAMS", "TANKS", "DECKS", "WRACKS",
    "SONGS", "CLIPS", "CHIPS", "FILMS", "GAGS", "TIPS", "TIPPS",
    "JEANS", "SHORTS", "SPECS", "BOOTS", "COCKTAILS", "DETAILS",
    "TICKETS", "ROBOTS", "PILOTS", "STANDARDS", "FANS", "JOBS",
    "OSCARS", "ORBITS", "OKAPIS", "OEFFIS", "OMEGAS", "OPAS", "OMAS",
    "ABOS", "AKKUS", "AUTOS", "FOTOS", "KINOS", "TAXIS", "RADIOS",
    "SOFAS", "ZOOS", "BUEROS", "HOBBYS", "BABYS", "PARTYS", "PONYS",
    "PROFIS", "PROMIS", "AZUBIS", "STUDIS", "KIDS", "EXPOS", "INFOS",
    "LOGOS", "MEMOS", "INTROS", "OUTROS", "SALDOS", "SOLOS", "TEMPOS",
    "TRIOS", "DUOS", "EGOS", "EUROS", "KILOS", "POLOS", "VIDEOS",
    "WAR", "SOLL", "SEIT", "NAHE", "MAIN", "ALLE", "ALLES", "BEST",
})

GOOD_CATS = frozenset({
    "lemma_noun", "lemma_other", "good_noun", "good_plural",
    "participle_base", "plural_s",
})
VERB_SOFT_CATS = frozenset({"verb_3sg", "verb_past"})

# Priority order when reporting the human-readable reason for an awkward form.
_REASON_PRIORITY = (
    ("genitive", "Genitiv"),
    ("dat_plural", "Dativ Plural"),
    ("oblique", "Deklinationsform"),
    ("adj_comp_sup", "Steigerungs-/Flexionsform"),
    ("adj_infl", "deklinierte Adjektivform"),
    ("verb_imp", "Imperativ"),
    ("verb_1sg", "ich-Form"),
    ("verb_2sg", "du-Form"),
    ("verb_2pl", "ihr-Form"),
    ("verb_2past", "Verb-Flexion"),
)


def _names() -> frozenset[str]:
    return frozenset({"OBAMA", "ALBA", "TRUMP", "MERKEL", "SCHOLZ", "BIDEN", "PUTIN"})


NAMES = _names()


def _parse_aff() -> dict[str, list[tuple[str, str, re.Pattern]]]:
    sfx: dict[str, list[tuple[str, str, re.Pattern]]] = defaultdict(list)
    with open(DATA / "hunspell" / "de.aff", encoding="utf-8") as f:
        for line in f:
            parts = line.strip().split()
            if len(parts) >= 5 and parts[0] == "SFX" and parts[2] not in ("Y", "N"):
                _, flag, strip, add, cond = parts[:5]
                if "/" in add:
                    add = add.split("/", 1)[0]
                strip = "" if strip == "0" else strip
                add = "" if add == "0" else add
                sfx[flag].append((strip, add, re.compile(cond + "$")))
    return dict(sfx)


def _apply_sfx(word: str, strip: str, add: str, rx: re.Pattern) -> str | None:
    if not rx.search(word):
        return None
    if strip and not word.endswith(strip):
        return None
    return (word[:-len(strip)] if strip else word) + add


@lru_cache(maxsize=1)
def _morphology():
    """Build exact morphological category tables from de.dic + de.aff.

    Returns (cat_of, noun_tail_cat, other_tail_cat, standalone_stems):
      * cat_of[ENTRY]           -> frozenset of morphological categories
      * noun_tail_cat[lower]    -> categories for capitalized compound tails
      * other_tail_cat[lower]   -> categories for lowercase compound tails
      * standalone_stems        -> frozenset of standalone lemma ENTRYs
    """
    sfx = _parse_aff()
    entries_dic: list[tuple[str, str]] = []
    all_raw_stems: set[str] = set()

    with open(DATA / "hunspell" / "de.dic", encoding="utf-8", errors="ignore") as f:
        next(f, None)
        for line in f:
            line = line.strip()
            if not line or line.startswith(("#", "\t")):
                continue
            stem, _, flags = line.partition("/")
            if not stem or not stem[0].isalpha():
                continue
            if any(fl in flags for fl in "hd"):   # NEEDAFFIX / FORBIDDENWORD
                continue
            entries_dic.append((stem, flags))
            if "o" not in flags:
                all_raw_stems.add(stem)

    def has_umlaut_singular(stem: str) -> bool:
        un = (stem.replace("Ä", "A").replace("Ö", "O").replace("Ü", "U")
                  .replace("ä", "a").replace("ö", "o").replace("ü", "u"))
        if un == stem:
            return False
        bases = {un}
        # Handle double-vowel umlaut plurals like Saal -> Säle (Sälen), Boot -> Böte
        for u_ch, dbl in (("Ä", "Aa"), ("Ö", "Oo"), ("Ü", "Uu"), ("ä", "aa"), ("ö", "oo"), ("ü", "uu")):
            if u_ch in stem:
                bases.add(stem.replace(u_ch, dbl))
        cands = set()
        for b in bases:
            cands.add(b)
            if b.endswith("e"):
                cands.add(b[:-1])
            if b.endswith("er"):
                cands.add(b[:-2])
        return any(c in all_raw_stems for c in cands)

    cat_of: dict[str, set[str]] = defaultdict(set)
    noun_tail: dict[str, set[str]] = defaultdict(set)
    other_tail: dict[str, set[str]] = defaultdict(set)
    standalone_stems: set[str] = set()

    def add_forms(stem: str, flags: str, target: dict[str, set[str]], as_entry: bool):
        key = to_entry if as_entry else (lambda w: w.lower())
        k = key(stem)
        if k:
            # Bare superlative stem like "best/A" is not standalone German
            if not (stem == "best" and flags == "A"):
                if not stem[0].isupper() and "Z" in flags:
                    # Lowercase /Z entries in igerman98 are strong-verb past stems
                    # (e.g. anhob/Z, umkam/Z, gab/Z, fror/Z)
                    target[k].add("verb_past")
                else:
                    target[k].add("lemma_noun" if stem[0].isupper() else "lemma_other")
                    if as_entry:
                        standalone_stems.add(k)
        for fl in flags:
            rules = sfx.get(fl)
            if not rules:
                continue
            for strip, add, rx in rules:
                w = _apply_sfx(stem, strip, add, rx)
                if not w or "-" in w:
                    continue
                kw = key(w)
                if not kw:
                    continue
                if fl in ("A", "O"):
                    target[kw].add("adj_infl")
                elif fl == "C":
                    target[kw].add("adj_comp_sup")
                elif fl == "B":
                    target[kw].add("lemma_other" if add == "bar" else "adj_infl")
                elif fl == "L":
                    target[kw].add("lemma_other" if add in ("lich", "tlich") else "adj_infl")
                elif fl == "D":
                    target[kw].add("participle_base" if add == "d" else "adj_infl")
                elif fl == "J":
                    target[kw].add("good_noun")
                elif fl == "F":
                    if "In" not in add:
                        target[kw].add("good_noun")
                elif fl == "M":
                    target[kw].add("genitive" if add.endswith("s") else "good_noun")
                elif fl in ("T", "Q"):
                    target[kw].add("genitive" if stem[0].isupper() else "lemma_other")
                elif fl == "S":
                    # Lowercase S (an/S -> ans, in/S -> ins, auf/S -> aufs, um/S -> ums) are contractions/prepositions
                    if not stem[0].isupper():
                        target[kw].add("lemma_other")
                    elif (any(x in flags for x in "ENPRpq")
                            or stem.endswith(("en", "er", "el", "chen", "lein", "ung",
                                              "heit", "keit", "schaft", "tum", "nis",
                                              "sal", "ling", "au", "eu"))):
                        target[kw].add("genitive")
                    elif stem[-1].lower() in "aiouyé":
                        target[kw].add("plural_s")
                    else:
                        target[kw].add("genitive")
                elif fl == "E":
                    target[kw].add("good_plural" if stem[0].isupper() else "lemma_other")
                elif fl in ("R", "p", "q"):
                    target[kw].add("dat_plural" if add.endswith("n") else "good_plural")
                elif fl == "P":
                    if not stem[0].isupper():
                        target[kw].add("lemma_other")
                    else:
                        # When a noun also takes -e plural (Pfad/EPST), -en (P) is dative plural.
                        target[kw].add("dat_plural" if "E" in flags else "good_plural")
                elif fl == "N":
                    # Lowercase N (den/NP -> denn, wen/N -> wenn) are conjunctions, not noun plurals
                    if not stem[0].isupper():
                        target[kw].add("lemma_other")
                    elif "S" in flags or has_umlaut_singular(stem):
                        target[kw].add("dat_plural")
                    elif stem.endswith(("e", "er", "el")):
                        target[kw].add("good_plural")
                    else:
                        target[kw].add("oblique")
                elif fl == "W":
                    # Capitalized W (Norden/SW -> Nord, Osten -> Ost) and -st/-t stripping
                    # (darfst -> darf, kannst -> kann, musst -> muss) produce clean base forms!
                    if stem[0].isupper() or strip in ("st", "t"):
                        target[kw].add("lemma_noun" if stem[0].isupper() else "lemma_other")
                    else:
                        target[kw].add("verb_imp")
                elif fl == "I":
                    if add in ("", "e", "le", "re"):
                        target[kw].add("verb_1sg")
                    elif "X" not in flags:
                        # Strong verbs with I but no X (lesen -> lest, essen -> esst) = 2nd pl only
                        target[kw].add("verb_2pl")
                    else:
                        target[kw].add("verb_3sg")
                elif fl == "X":
                    target[kw].add("verb_2sg" if add.endswith("st") else "verb_3sg")
                elif fl == "Y":
                    target[kw].add("verb_2past" if add.endswith(("test", "tet")) else "verb_past")
                elif fl == "Z":
                    target[kw].add("verb_2past" if add.endswith(("st", "t")) else "verb_past")

    for stem, flags in entries_dic:
        if "o" not in flags:
            add_forms(stem, flags, cat_of, as_entry=True)
            for pfl in ("U", "V"):
                if pfl in flags:
                    pre = "un" if pfl == "U" else "ver"
                    pstem = (pre.capitalize() + stem.lower()) if stem[0].isupper() else (pre + stem)
                    add_forms(pstem, flags, cat_of, as_entry=True)
        if "z" in flags or "o" not in flags:
            is_noun_like = stem[0].isupper() or any(f in flags for f in "ENPRSTpqQMJF")
            add_forms(stem, flags, noun_tail if is_noun_like else other_tail, as_entry=False)

    return (
        {k: frozenset(v) for k, v in cat_of.items()},
        {k: frozenset(v) for k, v in noun_tail.items()},
        {k: frozenset(v) for k, v in other_tail.items()},
        frozenset(standalone_stems),
    )


@lru_cache(maxsize=1)
def stems() -> frozenset[str]:
    return _morphology()[3]


def _compound_cats(display: str, noun_tail, other_tail) -> frozenset[str] | None:
    """Classify a compound word by its longest valid morphological tail."""
    if not display or len(display) < 6:
        return None
    is_noun = display[0].isupper()
    dl = display.lower()
    table = noun_tail if is_noun else other_tail
    # Match longest tail >= 4 chars leaving a prefix of >= 3 chars
    for i in range(3, len(dl) - 3):
        sub = dl[i:]
        cats = table.get(sub)
        if cats is not None:
            return cats
    return None


def classify(w: str, display: str | None = None) -> tuple[str, str | None]:
    """Classify an uppercase grid entry into ('clean' | 'soft' | 'hard', reason).

    * 'clean': lemma, normal plural, derived lemma, or curated proper noun
    * 'soft':  3rd-person singular or simple past non-separable verb (mild penalty)
    * 'hard':  genitive, dative plural, declined adjective/pronoun, awkward verb,
               unseparated separable verb, or colloquial contraction
    """
    if w in CONTRACTIONS:
        return "hard", "Umgangssprache"
    if w in DECLINED_PRONOUNS:
        return "hard", "deklinierte Pronomenform"
    if w in GOOD_S_PLURALS:
        return "clean", None
    # Proper-noun genitives like BERLINS, KENIAS, ADORNOS, CAESARS
    if len(w) >= 4 and w.endswith("S") and not w.endswith("SS") and w[:-1] in NAMES and w not in NAMES:
        return "hard", "Genitiv (Name)"

    cat_of, noun_tail, other_tail, _ = _morphology()
    cats = cat_of.get(w)

    if not cats and display:
        cats = _compound_cats(display, noun_tail, other_tail)

    if not cats:
        # Fallback for words not generated directly (e.g. country/place genitives like NAMIBIAS)
        if (len(w) >= 6 and w.endswith("IAS") and w[:-1] in cat_of):
            return "hard", "Genitiv (Land)"
        return "clean", None

    if cats & GOOD_CATS:
        # Special case: proper-noun + s where stem is in NAMES (already handled above)
        # or vowel-ending -s where stem is a known place/person (e.g. AFRIKAS, ALASKAS)
        if cats == frozenset({"plural_s"}) and display and display[0].isupper():
            base = w[:-1]
            if base in NAMES or base.endswith(("IKA", "IA", "LAND", "STADT", "BERG", "BURG")):
                return "hard", "Genitiv (Name)"
        return "clean", None

    if cats & VERB_SOFT_CATS:
        # Separable verb conjugated as one word (abbaut, abwirft, umkam, aufsteht)
        for pref in SEP_PREFIXES:
            if w.startswith(pref) and len(w) - len(pref) >= 3:
                return "hard", "unzertrenntes trennbares Verb"
        return "soft", "Verbform (3. Pers./Prät.)"

    for tag, label in _REASON_PRIORITY:
        if tag in cats:
            return "hard", label
    return "hard", "Flexionsform"


def awkward(w: str, display: str | None = None) -> str | None:
    """Return reason string if entry is a hard awkward inflected form, else None."""
    level, reason = classify(w, display)
    return reason if level == "hard" else None
