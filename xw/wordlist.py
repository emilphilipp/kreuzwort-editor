"""Load word lists and build a fast pattern index.

Files (all  ENTRY;score[;display]  or just  Word  per line, '#' comments):
  data/wordlist_de.txt     base list (built by xw.build_wordlist)
  data/custom/*.txt        your own words: theme entries, names, inside
                           jokes, phrases. Written in normal German spelling
                           ("Frohe Weihnachten;90") — converted automatically.
                           Default score 75. Custom scores override the base.
  data/blocklist*.txt      words that must never be used: blocklist_offensive.txt
                           (shipped), my_blocklist.txt (yours)

Index: for every length L and every (position, letter) we keep a Python
int used as a bitset over the words of length L. Matching a pattern is a
handful of big-int ANDs, which is fast enough for interactive use and for
autofill. Words of each length are sorted by descending score, so low
bit positions = best words.
"""

from __future__ import annotations

import re
from pathlib import Path

from .normalize import to_entry

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
BLOCKLISTS = ("blocklist_offensive.txt", "my_blocklist.txt")
LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"

# Topic word lists: data/custom/thema_<name>.txt is only loaded for puzzles that
# list <name> in their "themes" field or carry it in the file name.
TOPIC_PREFIX = "thema_"


def topic_lists() -> dict[str, Path]:
    return {p.stem[len(TOPIC_PREFIX):].lower(): p
            for p in sorted((DATA / "custom").glob(f"{TOPIC_PREFIX}*.txt"))}


def infer_themes(puzzle_name: str | None) -> tuple[str, ...]:
    """Topic lists whose name occurs in the puzzle name."""
    low = (puzzle_name or "").lower()
    return tuple(t for t in topic_lists() if t in low)


def read_list(path: Path, default_score: int) -> dict[str, tuple[int, str]]:
    out = {}
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.split("#", 1)[0].strip()
            if not line:
                continue
            parts = [p.strip() for p in line.split(";")]
            raw = parts[0]
            score = int(parts[1]) if len(parts) > 1 and parts[1].lstrip("-").isdigit() else default_score
            display = parts[2] if len(parts) > 2 else raw
            entry = to_entry(raw)
            if entry:
                out[entry] = (score, display)
    return out


class WordList:
    def __init__(self, words: dict[str, tuple[int, str]]):
        self.words = words  # entry -> (score, display)
        self.group_of: dict[str, frozenset] = {}
        self.by_len: dict[int, list[str]] = {}
        for w in words:
            self.by_len.setdefault(len(w), []).append(w)
        self.scores: dict[int, list[int]] = {}
        self.pos: dict[int, dict[int, list[int]]] = {}
        self.all: dict[int, int] = {}
        self.ids: dict[int, dict[str, int]] = {}
        self._sm_cache: dict[tuple[int, int], int] = {}
        self._wb_cache: dict[int, list[list[int]]] = {}
        for L, ws in self.by_len.items():
            ws.sort(key=lambda w: (-words[w][0], w))
            self.scores[L] = [words[w][0] for w in ws]
            self.ids[L] = {w: i for i, w in enumerate(ws)}
            # pos[L][p] = list of 26 bitsets
            nbytes = (len(ws) + 7) // 8
            raw = [[bytearray(nbytes) for _ in range(26)] for _ in range(L)]
            for i, w in enumerate(ws):
                byte, bit = i >> 3, 1 << (i & 7)
                for p, ch in enumerate(w):
                    raw[p][ord(ch) - 65][byte] |= bit
            self.pos[L] = [[int.from_bytes(b, "little") for b in row] for row in raw]
            self.all[L] = (1 << len(ws)) - 1

    # ---------- loading ----------
    @classmethod
    def load(
        cls,
        base: Path | None = None,
        use_custom: bool = True,
        themes: tuple[str, ...] | list[str] | None = None,
        puzzle_name: str | None = None,
    ) -> "WordList":
        """Load base German wordlist + your own lists + ONLY the active puzzle's theme lists.

        Topic lists (thema_*.txt) and per-puzzle files (puzzle_*.txt) stay isolated,
        so the vocabulary of one puzzle never leaks into another.
        """
        base = base or DATA / "wordlist_de.txt"
        words: dict[str, tuple[int, str]] = {}
        if base.exists():
            with open(base, encoding="utf-8") as f:
                for line in f:
                    e, s, *rest = line.rstrip("\n").split(";")
                    words[e] = (int(s), rest[0].split("|")[0] if rest else e)
        if use_custom:
            custom_dir = DATA / "custom"
            # The generated demotions come first, so your own lists always win.
            demoters = ("zz_formen.txt",)
            for name in demoters:
                p = custom_dir / name
                if p.exists():
                    for k, v in read_list(p, 20).items():
                        if k in words:
                            words[k] = (min(words[k][0], v[0]), words[k][1])
            # Systematic structural quality re-weighting (both demotions & clean-lemma lifts)
            qfile = custom_dir / "zz_quality.txt"
            if qfile.exists():
                for k, v in read_list(qfile, 45).items():
                    if k in words:
                        words[k] = (v[0], words[k][1])
            skip_names = set(demoters) | {"zz_quality.txt"}
            # 1. Your general lists (NEVER theme-scoped or other puzzles' puzzle_*.txt!)
            for p in sorted(custom_dir.glob("*.txt")):
                if p.name in skip_names or p.name.startswith(("puzzle_", TOPIC_PREFIX)):
                    continue
                for k, v in read_list(p, 75).items():
                    old = words.get(k)
                    if old is None or v[0] >= old[0]:
                        words[k] = v
            # 2. Active theme list(s) ONLY for this puzzle
            active_themes = tuple(themes) if themes is not None else infer_themes(puzzle_name)
            topics = topic_lists()
            for tname in active_themes:
                if tname in topics:
                    for k, v in read_list(topics[tname], 75).items():
                        old = words.get(k)
                        if old is None or v[0] >= old[0]:
                            words[k] = v
            # 3. Per-puzzle custom file ONLY for this exact puzzle_name
            if puzzle_name:
                safe = re.sub(r"[^a-zA-Z0-9_-]+", "_", puzzle_name).strip("_")
                pf = custom_dir / f"puzzle_{safe}.txt"
                if pf.exists():
                    for k, v in read_list(pf, 75).items():
                        old = words.get(k)
                        if old is None or v[0] >= old[0]:
                            words[k] = v
        # Blocklists always win, also over your own lists.
        for name in BLOCKLISTS:
            if (DATA / name).exists():
                for e in read_list(DATA / name, 0):
                    words.pop(e, None)
        wl = cls(words)
        wl.load_groups(DATA / "gruppen.txt")
        return wl

    def prefer_mask(self, L: int, words) -> int:
        """Bitset of the given words of length L (cached per word set)."""
        key = (L, id(words))
        cache = self.__dict__.setdefault("_pm_cache", {})
        if key not in cache:
            m = 0
            for w in words:
                i = self.ids.get(L, {}).get(w) if len(w) == L else None
                if i is not None:
                    m |= 1 << i
            cache[key] = m
        return cache[key]

    def load_groups(self, path: Path):
        """Mutually exclusive words (synonyms like NMC/NCM): one line per group,
        words separated by spaces or commas. At most one of each group per grid."""
        self.group_of: dict[str, frozenset] = {}
        if not path.exists():
            return
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.split("#")[0]
            g = frozenset(e for e in (to_entry(x) for x in line.replace(",", " ").split()) if e)
            if len(g) > 1:
                for e in g:
                    self.group_of[e] = g

    # ---------- matching ----------
    def mask(self, pattern: str, min_score: int = 0) -> int:
        """Bitset of words of len(pattern) matching it. '.' = any letter;
        '[AEIOU]' style classes are supported via match()."""
        L = len(pattern)
        if L not in self.pos:
            return 0
        m = self.all[L]
        table = self.pos[L]
        for p, ch in enumerate(pattern):
            if "A" <= ch <= "Z":
                m &= table[p][ord(ch) - 65]
                if not m:
                    return 0
        if min_score > 0:
            m &= self.score_mask(L, min_score)
        return m

    def score_mask(self, L: int, min_score: int) -> int:
        # words are sorted by score desc -> prefix of bits (cached)
        key = (L, min_score)
        m = self._sm_cache.get(key)
        if m is None:
            sc = self.scores.get(L, [])
            lo, hi = 0, len(sc)
            while lo < hi:
                mid = (lo + hi) // 2
                if sc[mid] >= min_score:
                    lo = mid + 1
                else:
                    hi = mid
            m = self._sm_cache[key] = (1 << lo) - 1
        return m

    def word_bits(self, L: int) -> list[list[int]]:
        """Per-position table word_bits(L)[p][wid] = 1 << (ord(w[p]) - 65), cached."""
        wb = self._wb_cache.get(L)
        if wb is None:
            ws = self.by_len.get(L, [])
            wb = [[1 << (ord(w[p]) - 65) for w in ws] for p in range(L)]
            self._wb_cache[L] = wb
        return wb

    def letter_mask(self, L: int, p: int, ch: str) -> int:
        return self.pos[L][p][ord(ch) - 65]

    def words_in(self, L: int, m: int, limit: int | None = None):
        ws = self.by_len.get(L, [])
        n = 0
        while m:
            low = m & -m
            i = low.bit_length() - 1
            yield ws[i]
            n += 1
            if limit and n >= limit:
                return
            m ^= low

    def match(self, pattern: str, min_score: int = 0, limit: int | None = None) -> list[str]:
        """Pattern: '?' or '.' = unknown letter, letters fixed, [ABC] class,
        '*' = any number of letters (searches all lengths)."""
        pattern = pattern.upper().replace("?", ".").replace("_", ".")
        pattern = (pattern.replace("Ä", "AE").replace("Ö", "OE")
                   .replace("Ü", "UE").replace("ß", "SS"))
        if "*" in pattern or "[" in pattern:
            rx = re.compile("^" + pattern.replace("*", ".*") + "$")
            res = [w for L in sorted(self.by_len) for w in self.by_len[L]
                   if self.words[w][0] >= min_score and rx.match(w)]
            res.sort(key=lambda w: -self.words[w][0])
            return res[:limit] if limit else res
        return list(self.words_in(len(pattern), self.mask(pattern, min_score), limit))

    def score(self, w: str) -> int:
        return self.words.get(w, (0, w))[0]

    def display(self, w: str) -> str:
        return self.words.get(w, (0, w))[1]
