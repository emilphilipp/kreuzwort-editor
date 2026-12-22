"""Grid model, slot extraction, numbering and NYT-style rule checks.

Text format: one line per row. '#' = black square, '.' (or '?', ' ', '_')
= empty white square, A-Z = filled letter.
"""

from __future__ import annotations

from dataclasses import dataclass, field

BLACK = "#"
EMPTY = "."


@dataclass
class Slot:
    number: int
    direction: str  # "A" (across) or "D" (down)
    cells: list[tuple[int, int]]

    @property
    def key(self) -> str:
        return f"{self.number}{self.direction}"

    def __len__(self):
        return len(self.cells)


@dataclass
class Grid:
    cells: list[list[str]]
    slots: list[Slot] = field(default_factory=list)

    # ---------- construction ----------
    @classmethod
    def parse(cls, rows: list[str] | str) -> "Grid":
        if isinstance(rows, str):
            rows = [r for r in rows.splitlines() if r.strip()]
        width = max(len(r) for r in rows)
        cells = []
        for r in rows:
            row = []
            for ch in r.ljust(width, EMPTY):
                ch = ch.upper()
                if ch == BLACK:
                    row.append(BLACK)
                elif "A" <= ch <= "Z":
                    row.append(ch)
                else:
                    row.append(EMPTY)
            cells.append(row)
        g = cls(cells)
        g.compute_slots()
        return g

    @classmethod
    def blank(cls, rows: int, cols: int) -> "Grid":
        return cls.parse([EMPTY * cols] * rows)

    def copy(self) -> "Grid":
        g = Grid([row[:] for row in self.cells])
        g.compute_slots()
        return g

    @property
    def height(self):
        return len(self.cells)

    @property
    def width(self):
        return len(self.cells[0])

    def is_black(self, r, c):
        return self.cells[r][c] == BLACK

    def rows(self) -> list[str]:
        return ["".join(row) for row in self.cells]

    def __str__(self):
        return "\n".join(" ".join(row) for row in self.cells)

    # ---------- slots & numbering ----------
    def compute_slots(self, min_len: int = 2):
        """Find all runs of >= min_len white squares (NYT numbering order)."""
        H, W = self.height, self.width
        slots = []
        num = 0
        for r in range(H):
            for c in range(W):
                if self.is_black(r, c):
                    continue
                starts_a = (c == 0 or self.is_black(r, c - 1)) and c + 1 < W and not self.is_black(r, c + 1)
                starts_d = (r == 0 or self.is_black(r - 1, c)) and r + 1 < H and not self.is_black(r + 1, c)
                if not (starts_a or starts_d):
                    continue
                num += 1
                if starts_a:
                    cc = c
                    cells = []
                    while cc < W and not self.is_black(r, cc):
                        cells.append((r, cc))
                        cc += 1
                    slots.append(Slot(num, "A", cells))
                if starts_d:
                    rr = r
                    cells = []
                    while rr < H and not self.is_black(rr, c):
                        cells.append((rr, c))
                        rr += 1
                    slots.append(Slot(num, "D", cells))
        self.slots = [s for s in slots if len(s) >= min_len]
        return self.slots

    def slot_pattern(self, slot: Slot) -> str:
        return "".join(self.cells[r][c] for r, c in slot.cells)

    def slot_at(self, r: int, c: int, direction: str) -> Slot | None:
        for s in self.slots:
            if s.direction == direction and (r, c) in s.cells:
                return s
        return None

    def crossings(self) -> dict[tuple[int, int], list[tuple[int, int]]]:
        """cell -> list of (slot index, position in slot)."""
        out: dict[tuple[int, int], list[tuple[int, int]]] = {}
        for i, s in enumerate(self.slots):
            for p, cell in enumerate(s.cells):
                out.setdefault(cell, []).append((i, p))
        return out

    # ---------- NYT rule checks ----------
    def check(self, themeless: bool = False, symmetry: str = "rotational") -> list[dict]:
        """Return a list of {level: error|warning|info, rule, msg}."""
        H, W = self.height, self.width
        out = []

        def add(level, rule, msg):
            out.append({"level": level, "rule": rule, "msg": msg})

        whites = [(r, c) for r in range(H) for c in range(W) if not self.is_black(r, c)]
        blacks = H * W - len(whites)

        # size
        if H != W:
            add("info", "size", f"Das Gitter ist {H}×{W}. NYT-Gitter sind quadratisch (werktags 15×15, sonntags 21×21).")
        if H % 2 == 0 or W % 2 == 0:
            add("warning", "size", "Üblich sind ungerade Maße (z.B. 15×15), damit es ein Mittelfeld gibt.")

        # symmetry
        if symmetry != "none":
            bad = []
            for r in range(H):
                for c in range(W):
                    if symmetry == "rotational":
                        rr, cc = H - 1 - r, W - 1 - c
                    else:  # mirror (left-right)
                        rr, cc = r, W - 1 - c
                    if self.is_black(r, c) != self.is_black(rr, cc):
                        bad.append((r, c))
            if bad:
                add("error", "symmetry",
                    f"Schwarze Felder sind an {len(bad)} Stellen nicht symmetrisch, z.B. Zeile {bad[0][0]+1}, Spalte {bad[0][1]+1}.")

        # word length >= 3 and all squares checked
        across_of, down_of = {}, {}
        all_runs = self._runs()
        for d, run in all_runs:
            for cell in run:
                (across_of if d == "A" else down_of)[cell] = len(run)
        short = [(d, run) for d, run in all_runs if len(run) == 2]
        if short:
            d, run = short[0]
            add("error", "min-length",
                f"{len(short)} Wort/Wörter mit nur 2 Buchstaben, Minimum sind 3 (z.B. Zeile {run[0][0]+1}, Spalte {run[0][1]+1}).")
        unchecked = [cell for cell in whites if across_of.get(cell, 1) < 2 or down_of.get(cell, 1) < 2]
        if unchecked:
            r, c = unchecked[0]
            add("error", "unchecked",
                f"{len(unchecked)} Feld(er) ohne Kreuzung (gehören nur zu einem Wort), z.B. Zeile {r+1}, Spalte {c+1}.")

        # connectivity
        if whites:
            seen = {whites[0]}
            stack = [whites[0]]
            while stack:
                r, c = stack.pop()
                for nr, nc in ((r + 1, c), (r - 1, c), (r, c + 1), (r, c - 1)):
                    if 0 <= nr < H and 0 <= nc < W and not self.is_black(nr, nc) and (nr, nc) not in seen:
                        seen.add((nr, nc))
                        stack.append((nr, nc))
            if len(seen) != len(whites):
                add("error", "connectivity", "Das Gitter zerfällt in getrennte Teile.")

        # word count & black squares
        words = len([1 for _, run in all_runs if len(run) >= 2])
        if (H, W) == (15, 15):
            limit = 72 if themeless else 78
        elif (H, W) == (21, 21):
            limit = 140
        else:
            # scale the 15x15 limit by area as a rough guide
            limit = round((72 if themeless else 78) * H * W / 225)
        lvl = "error" if words > limit else "info"
        add(lvl, "word-count", f"{words} Wörter (NYT-Maximum {'ohne' if themeless else 'mit'} Thema: {limit}"
                               f"{'' if (H, W) in ((15, 15), (21, 21)) else ', auf die Gittergröße umgerechnet'}).")
        pct = 100 * blacks / (H * W)
        lvl = "warning" if pct > 17 else "info"
        add(lvl, "black-squares", f"{blacks} schwarze Felder ({pct:.1f} %). Richtwert: höchstens etwa 1/6 (≈ 16 %).")

        # duplicates among complete entries
        done = [self.slot_pattern(s) for s in self.slots if EMPTY not in self.slot_pattern(s)]
        dups = sorted({w for w in done if done.count(w) > 1})
        if dups:
            add("error", "duplicates", f"Doppelte Wörter: {', '.join(dups)}.")
        return out

    def _runs(self):
        H, W = self.height, self.width
        runs = []
        for r in range(H):
            c = 0
            while c < W:
                if self.is_black(r, c):
                    c += 1
                    continue
                run = []
                while c < W and not self.is_black(r, c):
                    run.append((r, c))
                    c += 1
                runs.append(("A", run))
        for c in range(W):
            r = 0
            while r < H:
                if self.is_black(r, c):
                    r += 1
                    continue
                run = []
                while r < H and not self.is_black(r, c):
                    run.append((r, c))
                    r += 1
                runs.append(("D", run))
        return runs
