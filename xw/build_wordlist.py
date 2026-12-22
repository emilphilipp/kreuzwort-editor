"""Build the base German word list  data/wordlist_de.txt.

Sources
  * wordfreq (top 300k German word forms, incl. inflections) -> frequency
  * igerman98 hunspell dictionary (data/hunspell/de.*)        -> validity
    (yes/no check only: no words are copied from the dictionary, see NOTICE)

Output format (one entry per line, Spread-the-Wordlist style + display):
    ENTRY;SCORE;display forms
e.g.
    GLUEHWEIN;52;Glühwein

Scores are 0-100 like in Crossfire / Crossword Compiler / Crosshare:
  >= 60  common, lively words
  45-59  solid fill
  30-44  acceptable / rarer
  < 30   names, foreign words, junk (excluded from autofill by default)
  <= 12  English words that only show up in German text as quotes

Run:  uv run python -m xw.build_wordlist      (takes a few minutes, once)
"""

import os
import sys
import time
from multiprocessing import Pool
from pathlib import Path

from wordfreq import top_n_list, zipf_frequency

from .normalize import to_entry

ROOT = Path(__file__).resolve().parent.parent
HUNSPELL = ROOT / "data" / "hunspell" / "de"
OUT = ROOT / "data" / "wordlist_de.txt"
MIN_LEN, MAX_LEN = 3, 21
N_WORDS = 300_000

_dict = None


def _init():
    global _dict
    from spylls.hunspell import Dictionary
    _dict = Dictionary.from_files(str(HUNSPELL))


def _check(word: str):
    """Return the dictionary-valid spelling of word, or None."""
    for form in (word, word.capitalize()):
        try:
            if _dict.lookup(form):
                return form
        except Exception:
            pass
    return None


def score_for(zipf: float, valid: bool) -> int:
    if valid:
        s = 25 + 10 * zipf
        return int(round(min(max(s, 30), 80)))
    # Non-dictionary forms stay below default min_score=30 unless explicitly curated
    s = 10 * zipf - 5
    return int(round(min(max(s, 5), 25)))


def main():
    t0 = time.time()
    freq_words = [w for w in top_n_list("de", N_WORDS) if w.isalpha()]
    candidates = freq_words
    print(f"{len(freq_words)} wordfreq forms")

    with Pool(os.cpu_count(), initializer=_init) as pool:
        checked = pool.map(_check, candidates, chunksize=500)
    print(f"spell-checked in {time.time() - t0:.0f}s")

    entries: dict[str, tuple[int, list[str]]] = {}
    for word, valid_form in zip(candidates, checked):
        entry = to_entry(word)
        if not entry or not (MIN_LEN <= len(entry) <= MAX_LEN):
            continue
        z = zipf_frequency(word, "de")
        sc = score_for(z, valid_form is not None)
        if valid_form is None and zipf_frequency(word, "en") >= z - 0.5:
            sc = min(sc, 12)  # English word in German text (ONCE, GREET ...), not German fill
        display = valid_form or word
        old = entries.get(entry)
        if old is None:
            entries[entry] = (sc, [display])
        else:
            forms = old[1] if display in old[1] else old[1] + [display]
            entries[entry] = (max(old[0], sc), forms)

    with open(OUT, "w", encoding="utf-8") as f:
        for entry in sorted(entries):
            sc, forms = entries[entry]
            f.write(f"{entry};{sc};{'|'.join(forms[:3])}\n")
    good = sum(1 for s, _ in entries.values() if s >= 30)
    print(f"wrote {len(entries)} entries ({good} with score >= 30) to {OUT}")


if __name__ == "__main__":
    sys.exit(main())
