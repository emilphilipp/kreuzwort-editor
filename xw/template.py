"""Generate NYT-legal black-square patterns (rotationally symmetric, all
words >= 3 letters, every square checked, connected, word-count limit),
optionally around fixed theme entries.

  uv run xw template --size 15 --entry 2,0,A,15 --entry 12,0,A,15 --entry 7,2,A,11
  uv run xw template --size 15 --theme-words WEIHNACHTSMANN,LEBKUCHENHERZ
"""

from __future__ import annotations

import random

from .grid import BLACK, EMPTY, Grid


def _runs_too_long(cells, H, W, max_run, protected):
    """Yield (list of cells) for runs longer than max_run that contain at least
    one unprotected cell."""
    for horiz in (True, False):
        outer = range(H) if horiz else range(W)
        inner_len = W if horiz else H
        for a in outer:
            run = []
            for b in range(inner_len + 1):
                r, c = (a, b) if horiz else (b, a)
                if b < inner_len and cells[r][c] != BLACK:
                    run.append((r, c))
                    continue
                if len(run) > max_run and not all(x in protected for x in run):
                    yield run
                run = []


def _block_group(cells, H, W, r, c):
    """Black square at (r, c) plus any 1-2 square leftovers it would cut off
    against an edge/black square (otherwise those become illegal short words)."""
    group = {(r, c)}
    for dr, dc in ((0, 1), (0, -1), (1, 0), (-1, 0)):
        piece = []
        rr, cc = r + dr, c + dc
        while 0 <= rr < H and 0 <= cc < W and cells[rr][cc] != BLACK:
            piece.append((rr, cc))
            rr, cc = rr + dr, cc + dc
        if 0 < len(piece) <= 2:  # would become an illegal 1-2 letter word
            group.update(piece)
    return group


def _legal(g: Grid, symmetry: str = "rotational") -> bool:
    for ch in g.check(symmetry=symmetry):
        if ch["level"] == "error" and ch["rule"] in ("min-length", "unchecked", "connectivity", "symmetry"):
            return False
    return True


def _fillable(g: Grid, wl, min_score: int, min_options: int, max_run: int = 99) -> bool:
    """Every final-length slot that already contains letters must keep
    >= min_options words (longer slots will still be split)."""
    for s in g.slots:
        pat = g.slot_pattern(s)
        if len(pat) <= max_run and EMPTY in pat and pat != EMPTY * len(pat):
            if wl.mask(pat, min_score).bit_count() < min_options:
                return False
    return True


def generate(size: int = 15, entries=(), max_run: int = 8, max_words: int | None = None,
             seed: int | None = None, tries: int = 400, wl=None, min_score: int = 30,
             min_options: int = 5, probe_seconds: float = 0, deadline: float | None = None,
             black_ratio: float = 0.18, symmetry: str = "rotational",
             preset_black=()) -> Grid | None:
    """entries: list of (row, col, dir, length, word_or_None).
    With a word list, templates whose theme letters create (nearly) unfillable
    crossings are rejected."""
    rng = random.Random(seed)
    H = W = size

    def mate(a, b):
        return (a, W - 1 - b) if symmetry == "mirror" else (H - 1 - a, W - 1 - b)
    max_words = max_words or round(78 * size * size / 225)
    max_black = int(size * size * black_ratio)
    import time
    for _ in range(tries):
        if deadline and time.time() > deadline:
            return None
        cells = [[EMPTY] * W for _ in range(H)]
        protected = set()
        ok = True
        for a, b in preset_black:
            for x, y in ((a, b), mate(a, b)):
                cells[x][y] = BLACK
        for (r, c, d, L, word) in entries:
            dr, dc = (0, 1) if d == "A" else (1, 0)
            for i in range(L):
                rr, cc = r + dr * i, c + dc * i
                protected.add((rr, cc))
                protected.add(mate(rr, cc))
                if word:
                    cells[rr][cc] = word[i]
            # entries must be bounded by black squares / edges
            for rr, cc in ((r - dr, c - dc), (r + dr * L, c + dc * L)):
                if 0 <= rr < H and 0 <= cc < W:
                    if (rr, cc) in protected:
                        ok = False
                    for a, b in _block_group(cells, H, W, rr, cc):
                        if (a, b) in protected:
                            ok = False
                        cells[a][b] = BLACK
                        ma, mb = mate(a, b)
                        cells[ma][mb] = BLACK
        if not ok:
            raise ValueError("theme entries overlap their own end-caps")
        g = Grid.parse(["".join(row) for row in cells])
        while True:
            long_runs = list(_runs_too_long(g.cells, H, W, max_run, protected))
            if not long_runs:
                break
            # try every square of the long runs (random order) until one move is legal
            # prefer squares that split an across AND a down long run, near their middles
            value: dict[tuple[int, int], float] = {}
            for run in long_runs:
                n = len(run)
                for i, x in enumerate(run):
                    if x in protected:
                        continue
                    edge = min(i, n - 1 - i)  # letters left on the shorter side
                    if 0 < edge < 3:
                        v = -1.0  # would need an extra block group
                    else:
                        v = 1.0 + min(edge, 6) / 6
                    value[x] = value.get(x, 0) + v
            options = sorted(value, key=lambda x: -(value[x] + rng.random() * 1.2))
            moved = False
            nblack = sum(row.count(BLACK) for row in g.cells)
            for r, c in options:
                group = _block_group(g.cells, H, W, r, c)
                group |= {mate(a, b) for a, b in group}
                if group & protected or len(group) > 6 or nblack + len(group) > max_black:
                    continue
                old = {(a, b): g.cells[a][b] for a, b in group}
                for a, b in group:
                    g.cells[a][b] = BLACK
                g.compute_slots()
                if _legal(g, symmetry) and (wl is None or _fillable(g, wl, min_score, min_options, max_run)):
                    moved = True
                    break
                for (a, b), ch in old.items():
                    g.cells[a][b] = ch
            if not moved:
                break
        g.compute_slots()
        if _legal(g, symmetry) and len(g.slots) <= max_words and not list(_runs_too_long(g.cells, H, W, max_run, protected)):
            if wl is None:
                return g
            from .fill import Filler, consistent_domains
            _, failed = consistent_domains(wl, g, min_score)
            if failed is None and probe_seconds <= 0:
                return g
            if failed is None:
                res, _ = Filler(wl, g, min_score=min_score, seed=rng.randrange(1 << 30),
                                time_limit=probe_seconds).fill()
                if res is not None:
                    return g
    return None


def place_theme_words(size: int, words: list[str], rows: list[int] | None = None):
    """Default symmetric placement for 2-4 theme answers (across).
    `rows` (0-based) overrides the default rows; they must be symmetric."""
    n = len(words)
    if n == 0:
        return []
    if rows:
        if len(rows) != n:
            raise ValueError(f"{len(rows)} Zeilen angegeben, aber {n} Themenwörter")
        if any(a + b != size - 1 for a, b in zip(rows, reversed(rows))):
            raise ValueError("Die Zeilen müssen symmetrisch sein (z.B. 4,8,12 bei 15×15)")
    else:
        rows = {1: [7], 2: [3, 11], 3: [3, 7, 11], 4: [2, 5, 9, 12]}[n] if size == 15 else None
    if rows is None:
        mid = size // 2
        rows = {1: [mid], 2: [mid // 2, size - 1 - mid // 2], 3: [mid // 2, mid, size - 1 - mid // 2]}[n]
    entries = []
    for i, (w, r) in enumerate(zip(words, rows)):
        j = n - 1 - i  # symmetric partner
        if len(words[j]) != len(w):
            raise ValueError(f"symmetric theme answers need equal lengths: {w} vs {words[j]}")
        if i == j and len(w) % 2 != size % 2:
            raise ValueError(f"the center theme answer {w} needs odd length for an odd grid")
        c = (size - len(w)) // 2
        if i > j:  # mirror partner's column so the pair is symmetric
            c = size - entries[j][1] - len(w)
        entries.append((r, c, "A", len(w), w))
    return entries


# ---------------- simulated-annealing generator (robust for themed grids) ----------------

SHORT_PEN = 10
MAX_WORDS = None   # override the NYT word limit (e.g. for grid-art puzzles)
MAX_THREES = None  # optional cap on 3-letter slots (too many 3s = weak fill)


def _line_stats(cells, horiz: bool, a: int, inner: int, protected: set,
                max_run: int, word_count=None, tabu=None) -> tuple[float, int, int, int]:
    """Compute (cost, nwords, nthree, nblack) for a single row (horiz=True) or column."""
    cost = 0.0
    nwords = 0
    nthree = 0
    nblack = 0
    run = []
    prot = True
    for b in range(inner + 1):
        r, c = (a, b) if horiz else (b, a)
        if b < inner and cells[r][c] != BLACK:
            ch = cells[r][c]
            run.append(ch)
            prot = prot and (r, c) in protected
            continue
        if b < inner:
            nblack += 1
        n = len(run)
        if n:
            if tabu and n >= 3 and (horiz, a, b - n, n) in tabu:
                cost += 6.0
            if n >= 3:
                nwords += 1
                if n == 3:
                    nthree += 1
                if word_count and not prot and n <= max_run:
                    pat = "".join(run)
                    if pat.strip(EMPTY) and word_count(pat) == 0:
                        cost += 8.0
            elif n in (1, 2):
                cost += SHORT_PEN
            if n > max_run and not prot:
                cost += 3.0 * (n - max_run)
            run = []
            prot = True
    return cost, nwords, nthree, nblack


def _disconnected(white_mask: list[int], H: int, total_white: int) -> int:
    """Number of white cells unreachable from the first white cell (bitmask flood-fill)."""
    if total_white <= 1:
        return 0
    seen = [0] * H
    for r in range(H):
        w = white_mask[r]
        if w:
            seen[r] = w & -w
            break
    changed = True
    while changed:
        changed = False
        for r in range(H):
            s = seen[r]
            if not s:
                continue
            w = white_mask[r]
            ns = s | ((s << 1) & w) | ((s >> 1) & w)
            while ns != s:
                s = ns
                ns = s | ((s << 1) & w) | ((s >> 1) & w)
            if s != seen[r]:
                seen[r] = s
                changed = True
            if r > 0:
                up = (s & white_mask[r - 1]) | seen[r - 1]
                if up != seen[r - 1]:
                    seen[r - 1] = up
                    changed = True
            if r + 1 < H:
                dn = (s & white_mask[r + 1]) | seen[r + 1]
                if dn != seen[r + 1]:
                    seen[r + 1] = dn
                    changed = True
    reached = 0
    for x in seen:
        reached += x.bit_count()
    return total_white - reached


def _cost(cells, H, W, protected, max_run, target_black, word_count=None, tabu=None):
    """0 == legal pattern with no over-long non-theme runs.
    word_count(pattern) -> number of fitting words; slots holding theme letters
    that no word fits are penalised during the search (not discovered afterwards)."""
    cost = 0.0
    nblack = 0
    nwords = 0
    nthree = 0
    white_mask = [0] * H
    for r in range(H):
        lc, nw, n3, nb = _line_stats(cells, True, r, W, protected, max_run, word_count, tabu)
        cost += lc
        nwords += nw
        nthree += n3
        nblack += nb
        wm = 0
        row = cells[r]
        for c in range(W):
            if row[c] != BLACK:
                wm |= 1 << c
        white_mask[r] = wm
    for c in range(W):
        lc, nw, n3, _ = _line_stats(cells, False, c, H, protected, max_run, word_count, tabu)
        cost += lc
        nwords += nw
        nthree += n3
    missing = _disconnected(white_mask, H, H * W - nblack)
    if missing:
        cost += 15.0 + 0.5 * missing
    if nblack > target_black:
        cost += 1.5 * (nblack - target_black)
    max_words = MAX_WORDS or round(78 * H * W / 225)
    if nwords > max_words:
        cost += 2.0 * (nwords - max_words)
    if MAX_THREES is not None and nthree > MAX_THREES:
        cost += 1.5 * (nthree - MAX_THREES)
    return cost


def anneal(size: int = 15, entries=(), max_run: int = 8, seed: int | None = None,
           wl=None, min_score: int = 30, probe_seconds: float = 2, deadline: float | None = None,
           black_ratio: float = 0.17, symmetry: str = "rotational", preset_black=(),
           steps: int = 30000, keep_white=()) -> Grid | None:
    """Local search over symmetric black-square sets. Returns a legal grid that
    passes arc consistency (and a probe fill) with the word list, or None."""
    import math
    import time
    rng = random.Random(seed)
    H = W = size

    def mate(a, b):
        return (a, W - 1 - b) if symmetry == "mirror" else (H - 1 - a, W - 1 - b)

    target_black = int(H * W * black_ratio)
    cache: dict = {}

    def word_count(pat):
        k = cache.get(pat)
        if k is None:
            k = cache[pat] = min(wl.mask(pat, min_score).bit_count(), 3)
        return k
    wc = word_count if wl is not None else None
    base = [[EMPTY] * W for _ in range(H)]
    protected: set = set()
    fixed_black: set = set()
    for a, b in preset_black:
        fixed_black |= {(a, b), mate(a, b)}
    for (r, c, d, L, word) in entries:
        dr, dc = (0, 1) if d == "A" else (1, 0)
        for i in range(L):
            rr, cc = r + dr * i, c + dc * i
            protected |= {(rr, cc), mate(rr, cc)}
            if word:
                base[rr][cc] = word[i]
        for rr, cc in ((r - dr, c - dc), (r + dr * L, c + dc * L)):
            if 0 <= rr < H and 0 <= cc < W:
                fixed_black |= {(rr, cc), mate(rr, cc)}
    if fixed_black & protected:
        raise ValueError("theme entries overlap their own end-caps")
    for a, b in keep_white:   # e.g. keep grid-art shapes crisp
        protected |= {(a, b), mate(a, b)}
    for a, b in fixed_black:
        base[a][b] = BLACK
    free = sorted({min((r, c), mate(r, c)) for r in range(H) for c in range(W)
                   if (r, c) not in protected and (r, c) not in fixed_black})
    free_set = set(free)

    tabu: set = set()
    cells = None
    max_words = MAX_WORDS or round(78 * H * W / 225)
    total_cells = H * W

    def _total_cost(line_cost: float, nwords: int, nthree: int, nblack: int, white_mask: list[int]) -> float:
        c = line_cost
        missing = _disconnected(white_mask, H, total_cells - nblack)
        if missing:
            c += 15.0 + 0.5 * missing
        if nblack > target_black:
            c += 1.5 * (nblack - target_black)
        if nwords > max_words:
            c += 2.0 * (nwords - max_words)
        if MAX_THREES is not None and nthree > MAX_THREES:
            c += 1.5 * (nthree - MAX_THREES)
        return c

    while not deadline or time.time() < deadline:
        if cells is None or len(tabu) > 40:     # fresh start
            cells = [row[:] for row in base]
            tabu = set()
            T = 4.0
        else:                                   # continue from the near-solution
            T = 1.0
        # Build incremental row/column stats and white row bitmasks once per restart
        row_stats = [_line_stats(cells, True, r, W, protected, max_run, wc, tabu) for r in range(H)]
        col_stats = [_line_stats(cells, False, c, H, protected, max_run, wc, tabu) for c in range(W)]
        white_mask = [0] * H
        for r in range(H):
            wm = 0
            row = cells[r]
            for c in range(W):
                if row[c] != BLACK:
                    wm |= 1 << c
            white_mask[r] = wm
        line_cost = sum(x[0] for x in row_stats) + sum(x[0] for x in col_stats)
        nwords = sum(x[1] for x in row_stats) + sum(x[1] for x in col_stats)
        nthree = sum(x[2] for x in row_stats) + sum(x[2] for x in col_stats)
        nblack = sum(x[3] for x in row_stats)
        cost = _total_cost(line_cost, nwords, nthree, nblack, white_mask)

        for step in range(steps):
            if cost == 0:
                break
            if deadline and step % 500 == 0 and time.time() > deadline:
                return None
            r, c = free[rng.randrange(len(free))]
            changes = [(r, c, EMPTY if cells[r][c] == BLACK else BLACK)]
            if cells[r][c] == BLACK and rng.random() < 0.6:
                dr, dc = rng.choice(((0, 1), (0, -1), (1, 0), (-1, 0)))
                r2, c2 = r + dr, c + dc
                key = min((r2, c2), mate(r2, c2)) if 0 <= r2 < H and 0 <= c2 < W else None
                if key in free_set and cells[r2][c2] != BLACK:
                    changes.append((key[0], key[1], BLACK))
            olds = []
            dirty_r = set()
            dirty_c = set()
            for a, b, v in changes:
                for x, y in {(a, b), mate(a, b)}:
                    olds.append((x, y, cells[x][y]))
                    cells[x][y] = v
                    dirty_r.add(x)
                    dirty_c.add(y)
                    if v == BLACK:
                        white_mask[x] &= ~(1 << y)
                    else:
                        white_mask[x] |= 1 << y

            saved_r = [(x, row_stats[x]) for x in dirty_r]
            saved_c = [(y, col_stats[y]) for y in dirty_c]
            nlc, nnw, nn3, nnb = line_cost, nwords, nthree, nblack
            for x, old_s in saved_r:
                ns = _line_stats(cells, True, x, W, protected, max_run, wc, tabu)
                row_stats[x] = ns
                nlc += ns[0] - old_s[0]
                nnw += ns[1] - old_s[1]
                nn3 += ns[2] - old_s[2]
                nnb += ns[3] - old_s[3]
            for y, old_s in saved_c:
                ns = _line_stats(cells, False, y, H, protected, max_run, wc, tabu)
                col_stats[y] = ns
                nlc += ns[0] - old_s[0]
                nnw += ns[1] - old_s[1]
                nn3 += ns[2] - old_s[2]

            nc = _total_cost(nlc, nnw, nn3, nnb, white_mask)
            if nc <= cost or rng.random() < math.exp((cost - nc) / T):
                cost, line_cost, nwords, nthree, nblack = nc, nlc, nnw, nn3, nnb
            else:
                for x, y, v in reversed(olds):
                    cells[x][y] = v
                    if v == BLACK:
                        white_mask[x] &= ~(1 << y)
                    else:
                        white_mask[x] |= 1 << y
                for x, old_s in saved_r:
                    row_stats[x] = old_s
                for y, old_s in saved_c:
                    col_stats[y] = old_s
            T = max(0.15, T * 0.9997)
        if cost != 0:
            cells = None
            continue
        g = Grid.parse(["".join(row) for row in cells])
        if wl is None:
            return g
        from .fill import Filler, consistent_domains
        _, failed = consistent_domains(wl, g, min_score)
        if failed is not None:
            sl = g.slots[failed]
            (r0, c0), n = sl.cells[0], len(sl.cells)
            tabu.add((True, r0, c0, n) if sl.direction == "A" else (False, c0, r0, n))
            mr, mc = mate(*sl.cells[-1])
            tabu.add((True, mr, mc, n) if sl.direction == "A" else (False, mc, mr, n))
            continue
        if probe_seconds <= 0:
            return g
        res, _ = Filler(wl, g, min_score=min_score, seed=rng.randrange(1 << 30), time_limit=probe_seconds).fill()
        if res is not None:
            return g
        cells = None
    return None
