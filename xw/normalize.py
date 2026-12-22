"""Turn German words into crossword grid entries.

German crossword convention (as in most German Kreuzworträtsel and in
transliteration generally): one letter per square, umlauts are written
out (Ä -> AE, Ö -> OE, Ü -> UE) and ß becomes SS. Spaces, hyphens and
apostrophes are dropped, so multi-word phrases run together like in the
NYT (e.g. "Frohe Weihnachten" -> FROHEWEIHNACHTEN).
"""

import re
import unicodedata

_MAP = {
    "Ä": "AE", "Ö": "OE", "Ü": "UE", "ẞ": "SS",
    "ä": "AE", "ö": "OE", "ü": "UE", "ß": "SS",
}
_DROP = re.compile(r"[\s\-'’.·]")
_VALID = re.compile(r"^[A-Z]+$")


def to_entry(word: str) -> str | None:
    """Return the grid form of ``word`` (A-Z only) or None if impossible."""
    w = _DROP.sub("", word.strip())
    w = "".join(_MAP.get(ch, ch) for ch in w)
    # strip remaining accents (é -> E, à -> A ...), e.g. for loanwords
    w = unicodedata.normalize("NFKD", w)
    w = "".join(ch for ch in w if not unicodedata.combining(ch)).upper()
    return w if _VALID.match(w) else None
