"""Constraint-based autofill + interactive helpers (candidates, dead cells).

How it works (the same idea as Crossfire / Crosshare / GNOME Crosswords):
  * every slot has a domain = set of words that fit its current letters
    (kept as a bitset, see wordlist.py)
  * repeatedly pick the most constrained open slot (fewest candidates /
    dom/wdeg heuristic), try its candidates best-first, where "best" mixes
    the word score with a look-ahead: how many options the crossing
    slots keep after placing the word
  * placing a word prunes the domains of all crossing slots (forward
    checking) and runs arc consistency (AC-3) transitively
  * randomised restarts with a node budget avoid getting stuck in one
    hopeless corner of the search space
Slots that are completely filled when you start (e.g. your theme answers)
are taken as given, even if they are not in the word list.
"""

from __future__ import annotations

from collections import deque
from concurrent.futures import ThreadPoolExecutor, as_completed
import math
import os
import random
import time

from .grid import EMPTY, Grid
from .wordlist import WordList

_ALL26 = (1 << 26) - 1

# Precomputed 13-bit half-mask -> tuple of (letter_index, bit) tables.
# Eliminates bit_length() / bit-twiddling loops over 26-bit letter masks.
_BITS_LO: tuple[tuple[tuple[int, int], ...], ...] = tuple(
    tuple((ch, 1 << ch) for ch in range(13) if m & (1 << ch))
    for m in range(1 << 13)
)
_BITS_HI: tuple[tuple[tuple[int, int], ...], ...] = tuple(
    tuple((ch + 13, 1 << (ch + 13)) for ch in range(13) if m & (1 << ch))
    for m in range(1 << 13)
)


class Timeout(Exception):
    pass


class _Budget(Exception):
    pass


class Filler:
    def __init__(self, wl: WordList, grid: Grid, min_score: int = 30,
                 seed: int | None = None, time_limit: float = 30.0,
                 beam: int = 12, allow_dupes: bool = False, propagate: bool = True,
                 optimize: bool = False, look_weight: float = 3.0,
                 noise_scale: float = 2.5, pref_obj_weight: float = 10.0,
                 init_lower_bound: float | None = None,
                 pair_constraints: list[tuple[int, int, list[tuple[str, str]]]] | None = None,
                 concave_alpha: float = 0.0, concave_pivot: float = 58.0,
                 use_dual_bound: bool = True, regret_weight: float = 0.0,
                 lds_mode: bool = False):
        self.wl = wl
        self.grid = grid.copy()
        self.min_score = min_score
        self.rng = random.Random(seed)
        self.time_limit = time_limit
        self.beam = beam
        self.allow_dupes = allow_dupes
        self.propagate = propagate
        self.optimize = optimize
        self.look_weight = look_weight
        self.noise_scale = noise_scale
        self.pref_obj_weight = pref_obj_weight
        self.init_lower_bound = init_lower_bound
        self.pair_constraints: list[tuple[int, int, list[tuple[str, str]]]] = list(pair_constraints or [])
        self.concave_alpha = concave_alpha
        self.concave_pivot = concave_pivot
        self.use_dual_bound = use_dual_bound
        self.regret_weight = regret_weight
        self.lds_mode = lds_mode
        self.proved_opt = False
        self.dual_prunes = 0
        self.slots = self.grid.slots
        self.n = len(self.slots)
        self.L = [len(sl.cells) for sl in self.slots]

        # Flat index per (slot, position) for zero-allocation letter-mask tracking
        off = []
        total_pos = 0
        for L in self.L:
            off.append(total_pos)
            total_pos += L
        self._off = off
        self._total_pos = total_pos
        # Invariant during search:
        #   _lmask[idx] is ALWAYS a superset of the true allowed letters in dom[slot] at pos,
        #   and is EXACT whenever _c_dom[idx] is dom[slot].
        # Restoring (_lmask, _c_dom) on backtrack keeps parent caches 100% warm!
        self._c_dom: list[int | None] = [None] * total_pos
        self._lmask: list[int] = [_ALL26] * total_pos

        cross = self.grid.crossings()
        # crossing[i] = list of (p, idx_ip, j, q, idx_jq)
        self.crossing: list[list[tuple[int, int, int, int, int]]] = [[] for _ in range(self.n)]
        for lst in cross.values():
            if len(lst) == 2:
                (i, p), (j, q) = lst
                idx_ip = off[i] + p
                idx_jq = off[j] + q
                self.crossing[i].append((p, idx_ip, j, q, idx_jq))
                self.crossing[j].append((q, idx_jq, i, p, idx_ip))

        # Pre-indexed per-slot wordlist tables to eliminate dict/method/len overhead in hot loops
        self._pos_of = [wl.pos.get(L) for L in self.L]
        self._wb_of = [wl.word_bits(L) for L in self.L]
        self._ws_of = [wl.by_len.get(L, []) for L in self.L]
        self._sc_of = [wl.scores.get(L, []) for L in self.L]
        self._slots_by_len: dict[int, list[int]] = {}
        for i, L in enumerate(self.L):
            self._slots_by_len.setdefault(L, []).append(i)

        self.nodes = 0
        self.fails: dict[int, int] = {}
        self.prefer: dict[str, float] = {}   # word -> ordering bonus (e.g. theme vocabulary)
        # dom/wdeg: slots that keep causing wipe-outs get tackled earlier (kept across restarts)
        self.weight = [1.0] * self.n
        self.chosen: list[str | None] = [None] * self.n
        self._beam_clipped = False

    def add_pair_constraint(self, slot_i: int, slot_j: int,
                            pairs: list[tuple[str, str]] | set[tuple[str, str]],
                            symmetric: bool = True):
        """Constrain (slot_i, slot_j) to take a coupled word pair (w_a, w_b).

        When symmetric=True, both (w_a, w_b) and (w_b, w_a) are permitted.
        Enforced natively with bidirectional AC-3 propagation in the C99 solver.
        """
        expanded: list[tuple[str, str]] = []
        seen: set[tuple[str, str]] = set()
        for a, b in pairs:
            if (a, b) not in seen:
                seen.add((a, b))
                expanded.append((a, b))
            if symmetric and (b, a) not in seen:
                seen.add((b, a))
                expanded.append((b, a))
        self.pair_constraints.append((slot_i, slot_j, expanded))

    # ----- state helpers -----
    def _pattern(self, i):
        return self.grid.slot_pattern(self.slots[i])

    def _init_domains(self):
        self.assigned = [False] * self.n
        self.dom = [0] * self.n
        self.chosen = [None] * self.n
        self.used: dict[int, int] = {}  # length -> bitset of used words
        problems = []
        for i, s in enumerate(self.slots):
            pat = self._pattern(i)
            if EMPTY not in pat:
                self.assigned[i] = True
                for w2 in self.wl.group_of.get(pat, (pat,)):
                    L2 = len(w2)
                    wid = self.wl.ids.get(L2, {}).get(w2)
                    if wid is not None:
                        self.used[L2] = self.used.get(L2, 0) | (1 << wid)
        for i, s in enumerate(self.slots):
            if self.assigned[i]:
                continue
            L = self.L[i]
            m = self.wl.mask(self._pattern(i), self.min_score)
            if not self.allow_dupes:
                m &= ~self.used.get(L, 0)
            self.dom[i] = m
            if not m:
                problems.append(s.key)
        self._c_dom = [None] * self._total_pos
        self._lmask = [_ALL26] * self._total_pos
        return problems

    def _propagate(self, queue, undo_dom, max_steps=100000, undo_lmask=None):
        """Arc consistency (AC-3): transitively prune crossing slot domains.

        Maintains monotonic per-(slot, pos) letter masks with undo support so:
          * forced 1-letter cells are skipped in O(1)
          * only previously-possible letters are tested when recomputing masks
          * small domains scan word bits directly instead of bigint ANDs
          * backtracking restores parent letter caches with zero recomputation
        """
        dom = self.dom
        assigned = self.assigned
        crossing = self.crossing
        pos_of = self._pos_of
        wb_of = self._wb_of
        c_dom = self._c_dom
        lmask = self._lmask
        weight = self.weight
        bits_lo = _BITS_LO
        bits_hi = _BITS_HI
        track_lm = undo_lmask is not None

        steps = 0
        q_deq = deque(dict.fromkeys(queue))
        inq = set(q_deq)
        while q_deq and steps < max_steps:
            j = q_deq.popleft()
            inq.discard(j)
            steps += 1
            dj = dom[j]
            # Pre-check if dj is singleton or small once per popped slot
            dj_single = not (dj & (dj - 1))
            dj_cnt = 1 if dj_single else dj.bit_count()

            for q, idx_jq, k, r, idx_kr in crossing[j]:
                if assigned[k]:
                    continue

                # --- compute exact letter mask lj for (j, q) ---
                lj = lmask[idx_jq]
                if c_dom[idx_jq] is not dj:
                    if not (lj & (lj - 1)):
                        # Single letter was possible and dj is non-empty -> still exact!
                        if track_lm:
                            undo_lmask.append((idx_jq, lj, c_dom[idx_jq]))
                        c_dom[idx_jq] = dj
                    else:
                        if dj_single:
                            nlj = wb_of[j][q][dj.bit_length() - 1]
                        elif dj_cnt <= 20:
                            wb = wb_of[j][q]
                            nlj = 0
                            x = dj
                            while x:
                                low = x & -x
                                nlj |= wb[low.bit_length() - 1]
                                x ^= low
                        else:
                            t = pos_of[j][q]
                            nlj = 0
                            lo = lj & 0x1FFF
                            if lo:
                                for ch, bit in bits_lo[lo]:
                                    if dj & t[ch]:
                                        nlj |= bit
                            hi = lj >> 13
                            if hi:
                                for ch, bit in bits_hi[hi]:
                                    if dj & t[ch]:
                                        nlj |= bit
                        if track_lm:
                            undo_lmask.append((idx_jq, lj, c_dom[idx_jq]))
                        lmask[idx_jq] = nlj
                        c_dom[idx_jq] = dj
                        lj = nlj

                if lj == _ALL26:
                    continue

                # --- compute exact letter mask lk for (k, r) ---
                dk = dom[k]
                lk = lmask[idx_kr]
                if c_dom[idx_kr] is not dk:
                    if not (lk & (lk - 1)):
                        if track_lm:
                            undo_lmask.append((idx_kr, lk, c_dom[idx_kr]))
                        c_dom[idx_kr] = dk
                    else:
                        if not (dk & (dk - 1)):
                            nlk = wb_of[k][r][dk.bit_length() - 1]
                        else:
                            dk_cnt = dk.bit_count()
                            if dk_cnt <= 20:
                                wb = wb_of[k][r]
                                nlk = 0
                                x = dk
                                while x:
                                    low = x & -x
                                    nlk |= wb[low.bit_length() - 1]
                                    x ^= low
                            else:
                                t = pos_of[k][r]
                                nlk = 0
                                lo = lk & 0x1FFF
                                if lo:
                                    for ch, bit in bits_lo[lo]:
                                        if dk & t[ch]:
                                            nlk |= bit
                                hi = lk >> 13
                                if hi:
                                    for ch, bit in bits_hi[hi]:
                                        if dk & t[ch]:
                                            nlk |= bit
                        if track_lm:
                            undo_lmask.append((idx_kr, lk, c_dom[idx_kr]))
                        lmask[idx_kr] = nlk
                        c_dom[idx_kr] = dk
                        lk = nlk

                gone = lk & ~lj
                if not gone:
                    continue
                keep = lk & lj
                if not keep:
                    weight[k] += 1.0
                    weight[j] += 1.0
                    return False

                tk = pos_of[k][r]
                if not (keep & (keep - 1)):
                    nd = dk & tk[keep.bit_length() - 1]
                elif keep.bit_count() < gone.bit_count():
                    u = 0
                    lo = keep & 0x1FFF
                    if lo:
                        for ch, _ in bits_lo[lo]:
                            u |= tk[ch]
                    hi = keep >> 13
                    if hi:
                        for ch, _ in bits_hi[hi]:
                            u |= tk[ch]
                    nd = dk & u
                else:
                    u = 0
                    lo = gone & 0x1FFF
                    if lo:
                        for ch, _ in bits_lo[lo]:
                            u |= tk[ch]
                    hi = gone >> 13
                    if hi:
                        for ch, _ in bits_hi[hi]:
                            u |= tk[ch]
                    nd = dk ^ (dk & u)

                undo_dom.append((k, dk))
                dom[k] = nd
                if track_lm:
                    undo_lmask.append((idx_kr, lk, dk))
                lmask[idx_kr] = keep
                c_dom[idx_kr] = nd
                if not nd:
                    weight[k] += 1.0
                    weight[j] += 1.0
                    return False
                if k not in inq:
                    q_deq.append(k)
                    inq.add(k)
        return True

    def _place(self, i: int, wid: int, word: str):
        """Assign word to slot i, prune crossing domains and duplicates. Returns (ok, undo_info)."""
        dom = self.dom
        assigned = self.assigned
        pos_of = self._pos_of
        c_dom = self._c_dom
        lmask = self._lmask
        undo_dom = []
        undo_lmask = []
        changed = []
        ok = True

        self.chosen[i] = word
        assigned[i] = True

        for p, _, j, q, idx_jq in self.crossing[i]:
            if assigned[j]:
                continue
            ch_idx = ord(word[p]) - 65
            dj = dom[j]
            nd = dj & pos_of[j][q][ch_idx]
            if nd != dj:
                undo_dom.append((j, dj))
                dom[j] = nd
                if not nd:
                    ok = False
                    self.weight[j] += 1.0
                    break
                undo_lmask.append((idx_jq, lmask[idx_jq], c_dom[idx_jq]))
                lmask[idx_jq] = 1 << ch_idx
                c_dom[idx_jq] = nd
                changed.append(j)

        if ok and not self.allow_dupes:
            grp = self.wl.group_of.get(word)
            if grp is None:
                bit = 1 << wid
                for j in self._slots_by_len[self.L[i]]:
                    if not assigned[j]:
                        dj = dom[j]
                        if dj & bit:
                            nd = dj ^ bit
                            undo_dom.append((j, dj))
                            dom[j] = nd
                            if not nd:
                                ok = False
                                self.weight[j] += 1.0
                                break
                            changed.append(j)
            else:
                for w2 in grp:
                    L2 = len(w2)
                    js = self._slots_by_len.get(L2)
                    if not js:
                        continue
                    wid2 = self.wl.ids.get(L2, {}).get(w2)
                    if wid2 is None:
                        continue
                    bit = 1 << wid2
                    for j in js:
                        if not assigned[j]:
                            dj = dom[j]
                            if dj & bit:
                                nd = dj ^ bit
                                undo_dom.append((j, dj))
                                dom[j] = nd
                                if not nd:
                                    ok = False
                                    self.weight[j] += 1.0
                                    break
                                changed.append(j)
                    if not ok:
                        break

        if ok and self.propagate and changed:
            ok = self._propagate(changed, undo_dom, undo_lmask=undo_lmask)
        return ok, (i, undo_dom, undo_lmask)

    def _undo(self, info):
        i, undo_dom, undo_lmask = info
        dom = self.dom
        for j, d in reversed(undo_dom):
            dom[j] = d
        lmask = self._lmask
        c_dom = self._c_dom
        for idx, lm, cd in reversed(undo_lmask):
            lmask[idx] = lm
            c_dom[idx] = cd
        self.assigned[i] = False
        self.chosen[i] = None

    def _ordered_candidates(self, i: int) -> list[tuple[int, str]]:
        """Select up to `self.beam` best (wid, word) candidates with cached crossing look-ahead."""
        L = self.L[i]
        di = self.dom[i]
        ws = self._ws_of[i]
        sc = self._sc_of[i]
        limit = self.beam * 4

        cand_ids: list[int] = []
        m = di
        while m and len(cand_ids) < limit:
            low = m & -m
            cand_ids.append(low.bit_length() - 1)
            m ^= low
        if m:
            self._beam_clipped = True

        if self.prefer:
            pm = self.wl.prefer_mask(L, self.prefer) & di
            if pm:
                pref_ids: list[int] = []
                while pm and len(pref_ids) < self.beam:
                    low = pm & -pm
                    pref_ids.append(low.bit_length() - 1)
                    pm ^= low
                if pref_ids:
                    cand_ids = list(dict.fromkeys(pref_ids + cand_ids))

        active = [(p, j, q, self.dom[j], self._pos_of[j][q])
                  for p, _, j, q, _ in self.crossing[i] if not self.assigned[j]]
        n_cross = max(1, len(self.crossing[i]))
        scale = 3.0 / n_cross
        lcache: list[dict[int, float]] = [{} for _ in active]
        log = math.log
        rand = self.rng.random
        prefer = self.prefer

        scored: list[tuple[float, int, str]] = []
        for wid in cand_ids:
            w = ws[wid]
            look = 0.0
            dead = False
            for ci, (p, _, _, dj, tj) in enumerate(active):
                ch_idx = ord(w[p]) - 65
                cache_c = lcache[ci]
                val = cache_c.get(ch_idx)
                if val is None:
                    cnt = (dj & tj[ch_idx]).bit_count()
                    val = -1.0 if cnt == 0 else log(cnt + 1)
                    cache_c[ch_idx] = val
                if val < 0.0:
                    dead = True
                    break
                look += val
            if dead:
                continue
            q_score = sc[wid] * 0.1 + look * scale + rand() * 2.5
            if prefer:
                q_score += prefer.get(w, 0.0)
            scored.append((q_score, wid, w))

        if len(scored) > self.beam:
            self._beam_clipped = True
            scored.sort(reverse=True)
            return [(wid, w) for _, wid, w in scored[: self.beam]]
        scored.sort(reverse=True)
        return [(wid, w) for _, wid, w in scored]

    def _search(self, deadline: float, budget: int) -> bool:
        self.nodes += 1
        if self.nodes > budget:
            raise _Budget
        if (self.nodes & 255) == 0 and time.time() > deadline:
            raise Timeout

        assigned = self.assigned
        dom = self.dom
        weight = self.weight
        best = -1
        best_v = 1e30
        singleton = False

        for i in range(self.n):
            if assigned[i]:
                continue
            d = dom[i]
            if not d:
                return False
            if not (d & (d - 1)):
                best = i
                singleton = True
                break
            v = d.bit_count() / weight[i]
            if v < best_v:
                best = i
                best_v = v

        if best < 0:
            return True

        # Fast path for forced single-candidate slots (skip look-ahead & sorting)
        if singleton:
            wid = dom[best].bit_length() - 1
            w = self._ws_of[best][wid]
            ok, info = self._place(best, wid, w)
            if ok and self._search(deadline, budget):
                return True
            self._undo(info)
            return False

        cands = self._ordered_candidates(best)
        if not cands:
            self.fails[best] = self.fails.get(best, 0) + 1
            return False
        for wid, w in cands:
            ok, info = self._place(best, wid, w)
            if ok and self._search(deadline, budget):
                return True
            self._undo(info)
        return False

    def _apply_chosen(self):
        """Materialize chosen words into self.grid.cells once a full fill is found."""
        cells = self.grid.cells
        for i, word in enumerate(self.chosen):
            if word is None:
                continue
            for p, (r, c) in enumerate(self.slots[i].cells):
                if cells[r][c] == EMPTY:
                    cells[r][c] = word[p]

    def bottlenecks(self, n: int = 4) -> str:
        top = sorted(self.fails.items(), key=lambda x: -x[1])[:n]
        if not top:
            return ""
        return " Engpässe: " + ", ".join(f"{self.slots[i].key} ({self._pattern(i)})" for i, _ in top)

    def fill(self) -> tuple[Grid | None, str]:
        problems = self._init_domains()
        if problems:
            return None, "No word fits slot(s): " + ", ".join(problems)

        # Use C99 accelerator when available (falls back cleanly to pure Python)
        from .fastfill import fast_fill
        fast_res = fast_fill(self)
        if fast_res is not None:
            return fast_res

        if self.propagate and not self._propagate([i for i in range(self.n) if not self.assigned[i]], [], 5000):
            bad = [self.slots[i].key for i in range(self.n) if not self.assigned[i] and not self.dom[i]]
            return None, ("Unfillable as is: crossing constraints leave no word for " + ", ".join(bad[:4])
                          + ". Change black squares near it, lower min score or add words.")

        # Snapshot post-AC initial state (including warm exact letter masks!)
        base_dom = self.dom[:]
        base_assigned = self.assigned[:]
        base_lmask = self._lmask[:]
        base_cdom = self._c_dom[:]

        deadline = time.time() + self.time_limit
        budget = getattr(self, "BUDGET0", 2000)
        restarts = 0
        while True:
            self.dom = base_dom[:]
            self.assigned = base_assigned[:]
            self._lmask = base_lmask[:]
            self._c_dom = base_cdom[:]
            self.chosen = [None] * self.n
            self._beam_clipped = False
            self.nodes = 0
            try:
                if self._search(deadline, budget):
                    self._apply_chosen()
                    return self.grid, f"filled after {restarts} restart(s), {self.nodes} nodes"
                # If no slot was truncated by beam, False is an exact UNSAT proof
                if not self._beam_clipped or self.beam >= 400:
                    return None, ("No fill found (search exhausted). Try a lower min score, different black squares or other theme letters."
                                  + self.bottlenecks())
                self.beam *= 2
                restarts += 1
            except _Budget:
                restarts += 1
                budget = int(budget * 1.5)
                if time.time() > deadline:
                    return None, f"Gave up after {self.time_limit:.0f}s ({restarts} restarts)." + self.bottlenecks()
            except Timeout:
                return None, f"Gave up after {self.time_limit:.0f}s ({restarts} restarts)." + self.bottlenecks()


# ---------------- optimization: portfolio, crossover & micro/macro LNS ----------------

def concave_score(raw_score: float, alpha: float = 0.0, pivot: float = 58.0) -> float:
    """Monotone concave word score matching C99 score_lut[s].

    Strictly increasing in `raw_score` for alpha >= 0, so descending word-ID order
    still yields an exact O(1) upper bound while heavily penalizing weak (< pivot) words.
    """
    v = float(max(0, min(127, int(raw_score))))
    if alpha > 0.0 and v < pivot:
        diff = pivot - v
        v -= alpha * diff * diff
    return v


def score_fill(wl: WordList, grid: Grid, prefer: dict[str, float] | None = None,
               pref_obj_weight: float = 10.0,
               concave_alpha: float = 0.0,
               concave_pivot: float = 58.0) -> tuple[float, float, float, int]:
    """Evaluate a filled grid.

    Returns (total_obj, base_score_sum, avg_base_score, min_base_score).
    """
    pref = prefer or {}
    base_sum = 0.0
    total_obj = 0.0
    min_sc = 10**9
    n = len(grid.slots)
    for s in grid.slots:
        w = grid.slot_pattern(s)
        sc = wl.score(w)
        base_sum += sc
        obj_s = concave_score(sc, concave_alpha, concave_pivot) if concave_alpha > 0.0 else float(sc)
        total_obj += obj_s + (pref_obj_weight * pref.get(w, 0.0) if pref else 0.0)
        if sc < min_sc:
            min_sc = sc
    avg = base_sum / n if n else 0.0
    return total_obj, base_sum, avg, (min_sc if n else 0)


def fill_portfolio(
    wl: WordList,
    grid: Grid,
    min_score: int = 30,
    workers: int | None = None,
    time_limit: float = 10.0,
    seed: int = 42,
    prefer: dict[str, float] | None = None,
    pair_constraints: list[tuple[int, int, list[tuple[str, str]]]] | None = None,
    optimize: bool = True,
    pref_obj_weight: float = 10.0,
    beam: int = 12,
    allow_dupes: bool = False,
    diversify: bool = True,
    concave_alpha: float = 0.0,
    concave_pivot: float = 58.0,
    use_dual_bound: bool = True,
    return_elites: bool = False,
) -> tuple[Grid | None, dict]:
    """Parallel multi-start portfolio solver across CPU cores.

    Spawns `workers` independent C99 solver threads (ctypes releases the GIL)
    with diversified search profiles (LDS, Max-Regret, Dual-Bound B&B, look-ahead,
    noise, beam) and returns the highest-scoring valid fill along with summary stats.
    """
    t0 = time.time()
    n_workers = workers or min(8, max(2, os.cpu_count() or 4))

    # Pre-warm C99 shared library and packed wordlist tables once on main thread
    try:
        from .fastfill import _load_lib, _pack_wordlist
        if _load_lib() is not None:
            _pack_wordlist(wl, min_score)
    except Exception:
        pass

    # (look_weight, noise_scale, beam, optimize, regret_weight, lds_mode)
    profiles = [
        (2.5, 0.8, max(beam, 20), optimize, 0.15, True),   # Dr.Fill LDS + Max-Regret + Dual-Bound
        (1.5, 0.4, max(beam, 24), optimize, 0.20, True),   # Quality-first LDS + strong Regret
        (3.0, 1.5, max(beam, 16), optimize, 0.10, False),  # Standard B&B + Regret + Dual-Bound
        (1.5, 0.8, max(beam, 20), optimize, 0.0,  False),  # Classic high-quality B&B
        (4.0, 1.2, max(beam, 16), optimize, 0.15, True),   # High look-ahead LDS + Regret
        (2.0, 2.5, max(beam, 16), optimize, 0.08, False),  # High-exploration noisy B&B
        (3.5, 2.0, beam,          False,    0.0,  False),  # Fast feasibility / diverse seed
        (1.0, 1.2, max(beam, 24), optimize, 0.25, True),   # Aggressive Regret LDS
    ]

    def _run_one(idx: int):
        if diversify:
            lw, ns, bm, opt, rw, lds = profiles[idx % len(profiles)]
        else:
            lw, ns, bm, opt, rw, lds = (3.0, 2.5, beam, optimize, 0.0, False)
        f = Filler(
            wl, grid, min_score=min_score,
            seed=seed + idx * 10007,
            time_limit=time_limit,
            beam=bm,
            allow_dupes=allow_dupes,
            optimize=opt,
            look_weight=lw,
            noise_scale=ns,
            pref_obj_weight=pref_obj_weight,
            pair_constraints=pair_constraints,
            concave_alpha=concave_alpha,
            concave_pivot=concave_pivot,
            use_dual_bound=use_dual_bound,
            regret_weight=rw,
            lds_mode=lds,
        )
        if prefer:
            f.prefer = dict(prefer)
        res, msg = f.fill()
        if res is None:
            return None
        obj, base_sum, avg, min_sc = score_fill(
            wl, res, prefer=prefer, pref_obj_weight=pref_obj_weight,
            concave_alpha=concave_alpha, concave_pivot=concave_pivot,
        )
        return (obj, base_sum, avg, min_sc, idx, res, msg, f.nodes, f.dual_prunes)

    results = []
    with ThreadPoolExecutor(max_workers=n_workers) as pool:
        futs = [pool.submit(_run_one, idx) for idx in range(n_workers)]
        for fut in as_completed(futs):
            item = fut.result()
            if item is not None:
                results.append(item)

    elapsed = time.time() - t0
    if not results:
        return None, {
            "workers": n_workers, "succeeded": 0, "elapsed": elapsed,
            "message": f"All {n_workers} portfolio workers failed in {elapsed:.2f}s",
        }

    results.sort(key=lambda x: x[0], reverse=True)
    best_item = results[0]
    obj, base_sum, avg, min_sc, win_idx, best_grid, msg, nodes, _ = best_item
    total_dual_prunes = sum(x[8] for x in results)
    scores_found = [x[0] for x in results]

    info = {
        "workers": n_workers,
        "succeeded": len(results),
        "winner": win_idx,
        "obj": obj,
        "base_sum": base_sum,
        "avg_score": avg,
        "min_score": min_sc,
        "worst_obj": min(scores_found),
        "best_obj": max(scores_found),
        "dual_prunes": total_dual_prunes,
        "elapsed": elapsed,
        "message": f"worker {win_idx}/{n_workers} ({len(results)} solved, {elapsed:.2f}s): avg={avg:.2f}, min={min_sc} | {msg}",
    }
    if return_elites:
        seen_sigs: set[str] = set()
        elites: list[tuple[float, Grid]] = []
        for item in results:
            sig = "".join("".join(row) for row in item[5].cells)
            if sig not in seen_sigs:
                seen_sigs.add(sig)
                elites.append((item[0], item[5]))
        info["elites"] = elites
    return best_grid, info


def crossover_fills(
    wl: WordList,
    grid_a: Grid,
    grid_b: Grid,
    min_score: int = 30,
    locked_cells: set[tuple[int, int]] | None = None,
    locked_slots: set[int] | None = None,
    prefer: dict[str, float] | None = None,
    pref_obj_weight: float = 10.0,
    pair_constraints: list[tuple[int, int, list[tuple[str, str]]]] | None = None,
    concave_alpha: float = 0.0,
    concave_pivot: float = 58.0,
    use_dual_bound: bool = True,
    seam_time: float = 0.8,
    band: int = 1,
    beam: int = 48,
    seed: int = 42,
    allow_dupes: bool = False,
) -> tuple[Grid | None, dict]:
    """Spatial seam crossover between two filled grids A and B.

    Tries 4 half-grid splices (Top-A/Bot-B, Top-B/Bot-A, Left-A/Right-B,
    Left-B/Right-A), leaves a thin `(2*band + 1)`-row/col open seam (plus any
    duplicate-conflicting slots), and re-solves ONLY the seam via exact C99 B&B
    with `init_lower_bound = max(obj_A, obj_B) - kept_obj`.
    Returns `(best_child_or_None, stats)` only if a strictly superior child is found.
    """
    t0 = time.time()
    pref = prefer or {}
    slots = grid_a.slots
    H, W = grid_a.height, grid_a.width

    locked: set[tuple[int, int]] = set(locked_cells or ())
    if locked_slots:
        for si in locked_slots:
            for cell in slots[si].cells:
                locked.add(cell)

    def _slot_obj(w: str) -> float:
        sc = wl.score(w)
        base = concave_score(sc, concave_alpha, concave_pivot) if concave_alpha > 0.0 else float(sc)
        return base + (pref_obj_weight * pref.get(w, 0.0) if pref else 0.0)

    obj_a, _, _, _ = score_fill(
        wl, grid_a, prefer=pref, pref_obj_weight=pref_obj_weight,
        concave_alpha=concave_alpha, concave_pivot=concave_pivot,
    )
    obj_b, _, _, _ = score_fill(
        wl, grid_b, prefer=pref, pref_obj_weight=pref_obj_weight,
        concave_alpha=concave_alpha, concave_pivot=concave_pivot,
    )
    best_obj = max(obj_a, obj_b)
    best_child: Grid | None = None

    mid_r = H // 2
    mid_c = W // 2
    cuts = [
        ("H_AB", grid_a, grid_b, lambda r, c: r < mid_r - band, lambda r, c: r > mid_r + band),
        ("H_BA", grid_b, grid_a, lambda r, c: r < mid_r - band, lambda r, c: r > mid_r + band),
        ("V_AB", grid_a, grid_b, lambda r, c: c < mid_c - band, lambda r, c: c > mid_c + band),
        ("V_BA", grid_b, grid_a, lambda r, c: c < mid_c - band, lambda r, c: c > mid_c + band),
    ]

    # Map pair partners so paired slots never split across incompatible halves
    pair_map: dict[int, int] = {}
    for si, sj, _ in (pair_constraints or ()):
        pair_map[si] = sj
        pair_map[sj] = si

    def _eval_cut(args):
        idx, label, ga, gb, in_s1, in_s2 = args
        s1_slots: set[int] = set()
        s2_slots: set[int] = set()
        for si, sl in enumerate(slots):
            if all(in_s1(r, c) for r, c in sl.cells):
                s1_slots.add(si)
            elif all(in_s2(r, c) for r, c in sl.cells):
                s2_slots.add(si)

        # Keep paired slots consistent: if partner is not on the same side, push both into seam
        for si in list(s1_slots):
            pj = pair_map.get(si)
            if pj is not None and pj not in s1_slots:
                s1_slots.discard(si)
                s2_slots.discard(pj)
        for si in list(s2_slots):
            pj = pair_map.get(si)
            if pj is not None and pj not in s2_slots:
                s2_slots.discard(si)
                s1_slots.discard(pj)

        # Resolve any duplicate-word / synonym-group clash between kept halves by dropping from s2
        if not allow_dupes:
            used_keys: set = set()
            for si in s1_slots:
                w = ga.slot_pattern(slots[si])
                used_keys.add(wl.group_of.get(w, w))
            for si in list(s2_slots):
                w = gb.slot_pattern(slots[si])
                key = wl.group_of.get(w, w)
                if key in used_keys:
                    s2_slots.discard(si)
                    pj = pair_map.get(si)
                    if pj is not None:
                        s2_slots.discard(pj)
                else:
                    used_keys.add(key)

        if not s1_slots or not s2_slots:
            return None, 0.0, 0

        # Construct spliced grid: clear all non-locked cells, then copy kept halves
        work = ga.copy()
        for r in range(H):
            for c in range(W):
                if work.cells[r][c] != "#" and (r, c) not in locked:
                    work.cells[r][c] = EMPTY
        for si in s1_slots:
            for r, c in slots[si].cells:
                if (r, c) not in locked:
                    work.cells[r][c] = ga.cells[r][c]
        for si in s2_slots:
            for r, c in slots[si].cells:
                if (r, c) not in locked:
                    work.cells[r][c] = gb.cells[r][c]

        # Compute exact objective of slots that are completely filled in `work`
        kept_obj = 0.0
        n_open = 0
        for si, sl in enumerate(slots):
            pat = work.slot_pattern(sl)
            if EMPTY not in pat:
                kept_obj += _slot_obj(pat)
            else:
                n_open += 1
        if n_open == 0:
            return None, 0.0, 0

        target_open_lb = best_obj - kept_obj
        f = Filler(
            wl, work,
            min_score=min_score,
            seed=seed + idx * 997,
            time_limit=seam_time,
            beam=beam,
            allow_dupes=allow_dupes,
            optimize=True,
            look_weight=2.0,
            noise_scale=0.3,
            pref_obj_weight=pref_obj_weight,
            init_lower_bound=target_open_lb,
            pair_constraints=pair_constraints,
            concave_alpha=concave_alpha,
            concave_pivot=concave_pivot,
            use_dual_bound=use_dual_bound,
            regret_weight=0.15,
            lds_mode=(n_open >= 28),
        )
        f.BUDGET0 = 0
        if pref:
            f.prefer = dict(pref)

        res, _ = f.fill()
        if res is None:
            return None, 0.0, 1
        cand_obj, _, _, _ = score_fill(
            wl, res, prefer=pref, pref_obj_weight=pref_obj_weight,
            concave_alpha=concave_alpha, concave_pivot=concave_pivot,
        )
        return res, cand_obj, 1

    tried = 0
    improved = 0
    cut_args = [(idx, *c) for idx, c in enumerate(cuts)]
    with ThreadPoolExecutor(max_workers=min(4, len(cut_args))) as pool:
        for res, cand_obj, did_try in pool.map(_eval_cut, cut_args):
            tried += did_try
            if res is not None and cand_obj > best_obj + 1e-6:
                best_obj = cand_obj
                best_child = res
                improved += 1

    return best_child, {
        "parent_best": max(obj_a, obj_b),
        "child_obj": best_obj,
        "gain": best_obj - max(obj_a, obj_b),
        "cuts_tried": tried,
        "improved": improved,
        "elapsed": time.time() - t0,
    }


def lns_polish(
    wl: WordList,
    grid: Grid,
    time_limit: float = 10.0,
    min_score: int = 30,
    locked_cells: set[tuple[int, int]] | None = None,
    locked_slots: set[int] | None = None,
    prefer: dict[str, float] | None = None,
    pref_obj_weight: float = 10.0,
    hops: int = 2,
    max_pocket_slots: int = 16,
    pocket_time: float = 0.25,
    beam: int = 64,
    seed: int = 42,
    allow_dupes: bool = False,
    concave_alpha: float = 0.0,
    concave_pivot: float = 58.0,
    use_dual_bound: bool = True,
    regret_weight: float = 0.12,
    macro_ruin: bool = False,
    macro_time: float = 1.2,
    macro_workers: int = 4,
) -> tuple[Grid, dict]:
    """Large Neighborhood Search (LNS) pocket polishing with exact C99 B&B.

    Repeatedly selects the weakest non-locked slot(s), extracts a compact
    high-closure 2D crossing neighborhood, clears ONLY interior cells (so outside
    slots remain 100% intact and pre-existing words are excluded from duplicates),
    and re-solves the pocket via exact C99 Branch-and-Bound (with Dual Bounds +
    Max-Regret + optional Concave LUT) starting from the current pocket's score
    as a lower bound.

    When `macro_ruin=True`, once micro-pockets saturate a local optimum, destroys
    full quadrants / center boxes (30-50% of the grid) and re-solves via a
    parallel mini B&B+LDS portfolio to escape local plateaus.
    """
    t0 = time.time()
    deadline = t0 + time_limit
    rng = random.Random(seed)
    pref = prefer or {}

    cur = grid.copy()
    slots = cur.slots
    n = len(slots)
    H, W = cur.height, cur.width
    cross = cur.crossings()

    # Pre-warm packed wordlist once
    try:
        from .fastfill import _load_lib, _pack_wordlist
        if _load_lib() is not None:
            _pack_wordlist(wl, min_score)
    except Exception:
        pass

    # Build locked cell set
    locked: set[tuple[int, int]] = set(locked_cells or ())
    if locked_slots:
        for si in locked_slots:
            for cell in slots[si].cells:
                locked.add(cell)

    # Cell -> list of slot indices passing through it; slot -> adjacent slot indices
    cell_slots: dict[tuple[int, int], list[int]] = {
        cell: [si for si, _ in lst] for cell, lst in cross.items()
    }
    adj: list[list[int]] = [[] for _ in range(n)]
    for lst in cross.values():
        if len(lst) == 2:
            i, j = lst[0][0], lst[1][0]
            adj[i].append(j)
            adj[j].append(i)
    adj = [list(dict.fromkeys(nb)) for nb in adj]

    def _slot_obj(w: str) -> float:
        sc = wl.score(w)
        base = concave_score(sc, concave_alpha, concave_pivot) if concave_alpha > 0.0 else float(sc)
        return base + (pref_obj_weight * pref.get(w, 0.0) if pref else 0.0)

    cur_words = [cur.slot_pattern(s) for s in slots]
    slot_vals = [_slot_obj(w) for w in cur_words]
    init_obj, init_base, init_avg, init_min = score_fill(
        wl, cur, prefer=pref, pref_obj_weight=pref_obj_weight,
        concave_alpha=concave_alpha, concave_pivot=concave_pivot,
    )

    # Identify slots that have at least one non-locked cell
    tunable = [
        i for i in range(n)
        if any(cell not in locked for cell in slots[i].cells)
    ]

    # Precompute spatial macro-ruin regions (quadrants + center box)
    mr_h, mr_w = H // 2, W // 2
    cb_r0, cb_r1 = H // 5, H - 1 - H // 5
    cb_c0, cb_c1 = W // 5, W - 1 - W // 5
    macro_predicates = [
        ("TL", lambda r, c: r <= mr_h + 1 and c <= mr_w + 1),
        ("TR", lambda r, c: r <= mr_h + 1 and c >= mr_w - 1),
        ("BL", lambda r, c: r >= mr_h - 1 and c <= mr_w + 1),
        ("BR", lambda r, c: r >= mr_h - 1 and c >= mr_w - 1),
        ("CENTER", lambda r, c: cb_r0 <= r <= cb_r1 and cb_c0 <= c <= cb_c1),
        ("TOP", lambda r, c: r <= mr_h),
        ("BOT", lambda r, c: r >= mr_h),
        ("LEFT", lambda r, c: c <= mr_w),
        ("RIGHT", lambda r, c: c >= mr_w),
    ]

    pockets_tried = 0
    improvements = 0
    proved_opt_pockets = 0
    macro_tried = 0
    macro_improvements = 0
    dual_prunes_total = 0

    stale_version = [0] * n
    slot_version = [1] * n
    cur_hops = hops
    cur_max_pocket = max_pocket_slots
    macro_cursor = 0
    no_improve_streak = 0
    macro_trigger_streak = 18

    def _build_high_closure_pocket(center: int, target_size: int) -> set[int]:
        pocket: set[int] = {center}
        direct_nb = [
            v for v in adj[center]
            if any(cell not in locked for cell in slots[v].cells)
        ]
        direct_nb.sort(key=lambda v: (slot_vals[v], rng.random()))
        for v in direct_nb:
            if len(pocket) >= target_size:
                break
            pocket.add(v)

        while len(pocket) < target_size:
            best_v = -1
            best_key = None
            seen_cand: set[int] = set()
            for u in pocket:
                for v in adj[u]:
                    if v in pocket or v in seen_cand:
                        continue
                    seen_cand.add(v)
                    unlock = 0
                    for cell in slots[v].cells:
                        if cell in locked:
                            continue
                        others = [sj for sj in cell_slots.get(cell, ()) if sj != v]
                        if all(sj in pocket for sj in others):
                            unlock += 1
                    if unlock == 0:
                        continue
                    key = (unlock, -slot_vals[v], rng.random())
                    if best_key is None or key > best_key:
                        best_key = key
                        best_v = v
            if best_v < 0:
                break
            pocket.add(best_v)
        return pocket

    def _apply_improvement(res: Grid, open_slots: list[int]) -> bool:
        nonlocal cur, no_improve_streak
        new_words = [res.slot_pattern(slots[si]) for si in open_slots]
        old_obj = sum(slot_vals[si] for si in open_slots)
        new_obj = sum(_slot_obj(w) for w in new_words)
        if new_obj <= old_obj + 1e-6:
            return False
        cur = res
        no_improve_streak = 0
        changed_slots = set()
        for si, nw in zip(open_slots, new_words):
            if nw != cur_words[si]:
                cur_words[si] = nw
                slot_vals[si] = _slot_obj(nw)
                changed_slots.add(si)
        bump = set(changed_slots)
        for u in changed_slots:
            for v in adj[u]:
                bump.add(v)
                for w in adj[v]:
                    bump.add(w)
        for u in bump:
            slot_version[u] += 1
        return True

    def _run_macro_ruin(rem_sec: float) -> bool:
        nonlocal macro_cursor, macro_tried, macro_improvements, dual_prunes_total, no_improve_streak
        if rem_sec < 0.2:
            return False
        no_improve_streak = 0

        # Alternate between a weakest-slot 36-slot high-closure macro-pocket and
        # spatial quadrant/center/half-grid regions sorted by worst average score
        mode_idx = macro_cursor
        macro_cursor += 1
        if mode_idx % 3 == 0:
            worst_slots = sorted(tunable, key=lambda i: (slot_vals[i], rng.random()))
            center = worst_slots[min((mode_idx // 3) % max(1, len(worst_slots)), min(5, len(worst_slots) - 1))]
            region_slots = _build_high_closure_pocket(center, min(max(34, n // 3), max(42, n // 2)))
        else:
            # Rank spatial predicates by weakest average score of their contained tunable slots
            scored_preds = []
            for p_idx, (_, pred) in enumerate(macro_predicates):
                rs = {si for si in tunable if all(pred(r, c) for r, c in slots[si].cells)}
                if len(rs) >= 12:
                    avg_s = sum(slot_vals[si] for si in rs) / len(rs)
                    scored_preds.append((avg_s, p_idx, rs))
            if not scored_preds:
                return False
            scored_preds.sort(key=lambda x: x[0])
            pick = ((mode_idx - 1) - (mode_idx // 3)) % len(scored_preds)
            region_slots = scored_preds[pick][2]

        clear_cells = []
        for si in region_slots:
            for cell in slots[si].cells:
                if cell in locked:
                    continue
                if all(sj in region_slots for sj in cell_slots.get(cell, ())):
                    clear_cells.append(cell)
        clear_cells = list(dict.fromkeys(clear_cells))
        if len(clear_cells) < 12:
            return False
        clear_set = set(clear_cells)
        open_slots = [si for si in region_slots if any(cell in clear_set for cell in slots[si].cells)]
        if not open_slots:
            return False

        old_obj = sum(slot_vals[si] for si in open_slots)
        work = cur.copy()
        for r, c in clear_cells:
            work.cells[r][c] = EMPTY

        t_budget = min(macro_time, rem_sec)
        n_w = max(1, min(macro_workers, os.cpu_count() or 4))
        sub_profiles = [
            (1.5, 0.3, 48, 0.15, True),
            (2.5, 0.8, 36, 0.20, True),
            (1.5, 0.0, 64, 0.12, False),
            (3.0, 1.5, 32, 0.10, False),
        ]

        def _macro_worker(wi: int):
            lw, ns, bm, rw, lds = sub_profiles[wi % len(sub_profiles)]
            f = Filler(
                wl, work,
                min_score=min_score,
                seed=rng.randrange(1 << 30) + wi * 7919,
                time_limit=t_budget,
                beam=bm,
                allow_dupes=allow_dupes,
                optimize=True,
                look_weight=lw,
                noise_scale=ns,
                pref_obj_weight=pref_obj_weight,
                init_lower_bound=old_obj,
                concave_alpha=concave_alpha,
                concave_pivot=concave_pivot,
                use_dual_bound=use_dual_bound,
                regret_weight=rw,
                lds_mode=lds,
            )
            f.BUDGET0 = 0
            if pref:
                f.prefer = dict(pref)
            res, _ = f.fill()
            if res is None:
                return None, 0.0, f.dual_prunes
            sc = sum(_slot_obj(res.slot_pattern(slots[si])) for si in open_slots)
            return res, sc, f.dual_prunes

        macro_tried += 1
        best_res = None
        best_sc = old_obj
        with ThreadPoolExecutor(max_workers=n_w) as pool:
            futs = [pool.submit(_macro_worker, wi) for wi in range(n_w)]
            for fut in as_completed(futs):
                res, sc, dp = fut.result()
                dual_prunes_total += dp
                if res is not None and sc > best_sc + 1e-6:
                    best_sc = sc
                    best_res = res

        if best_res is not None and _apply_improvement(best_res, open_slots):
            macro_improvements += 1
            return True
        return False

    while time.time() < deadline and tunable:
        # Fire a macro-ruin step early whenever micro-pockets hit a stagnation streak!
        if macro_ruin and no_improve_streak >= macro_trigger_streak and macro_cursor < len(macro_predicates) * 2:
            rem = deadline - time.time()
            if rem >= 0.25:
                if _run_macro_ruin(rem):
                    cur_hops = hops
                    cur_max_pocket = max_pocket_slots
                    continue

        candidates_c = [i for i in tunable if stale_version[i] < slot_version[i]]
        if not candidates_c:
            # First widen micro-pocket once; then fire macro-ruin steps if enabled!
            if cur_hops < hops + 1 and cur_max_pocket < max_pocket_slots + 8:
                cur_hops += 1
                cur_max_pocket += 6
                stale_version = [0] * n
                continue
            if macro_ruin and macro_cursor < len(macro_predicates) * 2:
                rem = deadline - time.time()
                if rem < 0.2:
                    break
                if _run_macro_ruin(rem):
                    cur_hops = hops
                    cur_max_pocket = max_pocket_slots
                    continue
                else:
                    continue
            break

        candidates_c.sort(key=lambda i: (slot_vals[i], rng.random()))
        pick_k = 0 if (pockets_tried % 3 != 2 or len(candidates_c) < 3) else rng.randrange(min(4, len(candidates_c)))
        center = candidates_c[pick_k]

        pocket = _build_high_closure_pocket(center, cur_max_pocket)

        clear_cells = []
        for si in pocket:
            for cell in slots[si].cells:
                if cell in locked:
                    continue
                if all(sj in pocket for sj in cell_slots.get(cell, ())):
                    clear_cells.append(cell)
        clear_cells = list(dict.fromkeys(clear_cells))
        if not clear_cells:
            stale_version[center] = slot_version[center]
            continue

        clear_set = set(clear_cells)
        open_slots = [si for si in pocket if any(cell in clear_set for cell in slots[si].cells)]
        if not open_slots:
            stale_version[center] = slot_version[center]
            continue

        old_pocket_obj = sum(slot_vals[si] for si in open_slots)
        work = cur.copy()
        for r, c in clear_cells:
            work.cells[r][c] = EMPTY

        rem = deadline - time.time()
        if rem <= 0.01:
            break

        f = Filler(
            wl, work,
            min_score=min_score,
            seed=rng.randrange(1 << 30),
            time_limit=min(pocket_time, rem),
            beam=beam,
            allow_dupes=allow_dupes,
            optimize=True,
            look_weight=1.5,
            noise_scale=0.0,
            pref_obj_weight=pref_obj_weight,
            init_lower_bound=old_pocket_obj,
            concave_alpha=concave_alpha,
            concave_pivot=concave_pivot,
            use_dual_bound=use_dual_bound,
            regret_weight=regret_weight,
            lds_mode=False,
        )
        f.BUDGET0 = 0
        if pref:
            f.prefer = dict(pref)

        res, _ = f.fill()
        pockets_tried += 1
        dual_prunes_total += f.dual_prunes
        if f.proved_opt:
            proved_opt_pockets += 1

        if res is not None and _apply_improvement(res, open_slots):
            improvements += 1
            continue

        no_improve_streak += 1
        stale_version[center] = slot_version[center]

    final_obj, final_base, final_avg, final_min = score_fill(
        wl, cur, prefer=pref, pref_obj_weight=pref_obj_weight,
        concave_alpha=concave_alpha, concave_pivot=concave_pivot,
    )
    return cur, {
        "init_obj": init_obj,
        "final_obj": final_obj,
        "gain": final_obj - init_obj,
        "init_base": init_base,
        "final_base": final_base,
        "init_avg": init_avg,
        "final_avg": final_avg,
        "init_min": init_min,
        "final_min": final_min,
        "improvements": improvements,
        "pockets_tried": pockets_tried,
        "proved_opt_pockets": proved_opt_pockets,
        "macro_tried": macro_tried,
        "macro_improvements": macro_improvements,
        "dual_prunes": dual_prunes_total,
        "elapsed": time.time() - t0,
    }


def optimize_fill(
    wl: WordList,
    grid: Grid,
    time_limit: float = 20.0,
    min_score: int = 30,
    locked_cells: set[tuple[int, int]] | None = None,
    locked_slots: set[int] | None = None,
    prefer: dict[str, float] | None = None,
    pref_obj_weight: float = 10.0,
    pair_constraints: list[tuple[int, int, list[tuple[str, str]]]] | None = None,
    workers: int | None = None,
    seed: int = 42,
    allow_dupes: bool = False,
    concave_alpha: float = 0.0,
    concave_pivot: float = 58.0,
    use_dual_bound: bool = True,
    max_pocket_slots: int = 18,
    pocket_time: float = 0.30,
    macro_ruin: bool = True,
    macro_time: float = 1.5,
) -> tuple[Grid | None, dict]:
    """End-to-end 3-phase crossword quality optimizer:

    1. **Diversified Portfolio** (LDS + Max-Regret + Pairwise Crossing Dual Bounds
       + Sparse Bitset Ranges) -> generates top-K diverse elite fills.
    2. **Elite Seam Crossover** -> splices halves of the top 4 elites and re-solves
       only the thin seam with exact C99 B&B to combine the strongest regions.
    3. **Hybrid Micro + Macro-Ruin LNS** -> polishes compact 2D pockets to exact
       optimality, then fires parallel quadrant/center macro-ruins to escape plateaus.
    """
    t0 = time.time()
    deadline = t0 + time_limit

    # Auto-detect locked cells from pre-filled letters in `grid` if not provided
    locked: set[tuple[int, int]] = set(locked_cells or ())
    if locked_cells is None:
        for r in range(grid.height):
            for c in range(grid.width):
                ch = grid.cells[r][c]
                if ch != EMPTY and ch != "#":
                    locked.add((r, c))

    # Phase 1: Portfolio (~35% of budget)
    p1_time = max(1.5, time_limit * 0.35)
    best_grid, p1 = fill_portfolio(
        wl, grid,
        min_score=min_score,
        workers=workers,
        time_limit=p1_time,
        seed=seed,
        prefer=prefer,
        pair_constraints=pair_constraints,
        optimize=True,
        pref_obj_weight=pref_obj_weight,
        allow_dupes=allow_dupes,
        diversify=True,
        concave_alpha=concave_alpha,
        concave_pivot=concave_pivot,
        use_dual_bound=use_dual_bound,
        return_elites=True,
    )
    if best_grid is None:
        return None, {"phase1": p1, "elapsed": time.time() - t0}

    elites = p1.get("elites", [(p1["obj"], best_grid)])
    cur = best_grid
    cur_obj = p1["obj"]

    # Phase 2: Elite Seam Crossover (~15% of budget, only if >= 2 distinct elites)
    p2_gains = 0.0
    p2_improved = 0
    p2_tried = 0
    p2_t0 = time.time()
    p2_deadline = min(deadline - 1.0, p2_t0 + max(1.0, time_limit * 0.15))
    top_elites = [g for _, g in elites[:4]]
    if len(top_elites) >= 2 and time.time() < p2_deadline:
        # Pair best current against each diverse elite (and top pairs)
        pairs_to_try = [(0, j) for j in range(1, len(top_elites))]
        if len(top_elites) >= 3:
            pairs_to_try.append((1, 2))
        for k_idx, (ia, ib) in enumerate(pairs_to_try):
            rem_p2 = p2_deadline - time.time()
            if rem_p2 < 0.25:
                break
            ga = cur if ia == 0 else top_elites[ia]
            gb = top_elites[ib]
            child, cinfo = crossover_fills(
                wl, ga, gb,
                min_score=min_score,
                locked_cells=locked,
                locked_slots=locked_slots,
                prefer=prefer,
                pref_obj_weight=pref_obj_weight,
                pair_constraints=pair_constraints,
                concave_alpha=concave_alpha,
                concave_pivot=concave_pivot,
                use_dual_bound=use_dual_bound,
                seam_time=min(0.8, rem_p2 / max(1, len(pairs_to_try) - k_idx)),
                seed=seed + 5000 + k_idx * 131,
                allow_dupes=allow_dupes,
            )
            p2_tried += cinfo["cuts_tried"]
            if child is not None and cinfo["child_obj"] > cur_obj + 1e-6:
                p2_gains += cinfo["child_obj"] - cur_obj
                cur = child
                cur_obj = cinfo["child_obj"]
                p2_improved += 1

    # Phase 3: Hybrid Micro + Macro-Ruin LNS (remaining ~50% of budget)
    rem_p3 = max(0.5, deadline - time.time())
    cur, p3 = lns_polish(
        wl, cur,
        time_limit=rem_p3,
        min_score=min_score,
        locked_cells=locked,
        locked_slots=locked_slots,
        prefer=prefer,
        pref_obj_weight=pref_obj_weight,
        max_pocket_slots=max_pocket_slots,
        pocket_time=pocket_time,
        seed=seed + 9001,
        allow_dupes=allow_dupes,
        concave_alpha=concave_alpha,
        concave_pivot=concave_pivot,
        use_dual_bound=use_dual_bound,
        regret_weight=0.12,
        macro_ruin=macro_ruin,
        macro_time=macro_time,
    )

    final_obj, final_base, final_avg, final_min = score_fill(
        wl, cur, prefer=prefer, pref_obj_weight=pref_obj_weight,
        concave_alpha=concave_alpha, concave_pivot=concave_pivot,
    )
    return cur, {
        "final_obj": final_obj,
        "final_base": final_base,
        "final_avg": final_avg,
        "final_min": final_min,
        "phase1": {k: v for k, v in p1.items() if k != "elites"},
        "phase2": {
            "elites_count": len(top_elites),
            "cuts_tried": p2_tried,
            "improved": p2_improved,
            "gain": p2_gains,
            "elapsed": time.time() - p2_t0,
        },
        "phase3": p3,
        "elapsed": time.time() - t0,
    }


# ---------------- interactive helpers ----------------

def consistent_domains(wl: WordList, grid: Grid, min_score: int = 0, max_steps: int = 2000):
    """Domains of all slots after arc consistency (filled-in complete slots
    are treated as given). Returns (domains, failed_slot_index_or_None)."""
    f = Filler(wl, grid, min_score=min_score, allow_dupes=True)
    f._init_domains()
    queue = [i for i in range(f.n) if not f.assigned[i]]
    undo = []
    ok = f._propagate(queue, undo, max_steps=max_steps)
    failed = None
    if not ok:
        failed = next((i for i in range(f.n) if not f.assigned[i] and not f.dom[i]), None)
    for i in range(f.n):
        if f.assigned[i]:
            f.dom[i] = wl.mask(grid.slot_pattern(grid.slots[i]))
    return f.dom, failed if not ok else next((i for i in range(f.n) if not f.dom[i] and not f.assigned[i]), None)


def slot_domains(wl: WordList, grid: Grid, min_score: int = 0) -> list[int]:
    return [wl.mask(grid.slot_pattern(s), min_score) for s in grid.slots]


def candidates(wl: WordList, grid: Grid, slot_index: int, min_score: int = 0,
               limit: int = 150, scan: int = 4000) -> list[dict]:
    """Words for one slot, each tagged with whether all crossings stay fillable
    (Crossfire-style look-ahead)."""
    s = grid.slots[slot_index]
    L = len(s)
    doms = slot_domains(wl, grid, min_score)
    cross = grid.crossings()
    checks = []  # (p, j, q) for empty cells
    for p, cell in enumerate(s.cells):
        if grid.cells[cell[0]][cell[1]] != EMPTY:
            continue
        for j, q in cross[cell]:
            if j != slot_index:
                checks.append((p, j, q))
    filled = {grid.slot_pattern(t) for k, t in enumerate(grid.slots)
              if k != slot_index and EMPTY not in grid.slot_pattern(t)}
    ccache: list[dict[int, int]] = [{} for _ in checks]
    pos_j = [wl.pos[len(grid.slots[j])][q] for _, j, q in checks]
    out = []
    for w in wl.words_in(L, doms[slot_index], limit=scan):
        mins = None
        for ci, (p, j, q) in enumerate(checks):
            ch_idx = ord(w[p]) - 65
            c = ccache[ci].get(ch_idx)
            if c is None:
                c = (doms[j] & pos_j[ci][ch_idx]).bit_count()
                ccache[ci][ch_idx] = c
            mins = c if mins is None else (c if c < mins else mins)
        out.append({
            "word": w, "display": wl.display(w), "score": wl.score(w),
            "viable": mins is None or mins > 0, "min_cross": mins,
            "dupe": w in filled,
        })
    out.sort(key=lambda d: (not d["viable"], d["dupe"], -d["score"], -(d["min_cross"] or 0)))
    return out[:limit]


def cell_options(wl: WordList, grid: Grid, min_score: int = 0) -> list[list[int]]:
    """For each empty white cell, how many letters are still possible after
    arc consistency (0 = dead square: no fill exists that uses only words
    with score >= min_score). -1 for black/filled cells."""
    H, W = grid.height, grid.width
    doms, failed = consistent_domains(wl, grid, min_score)
    allowed = [[None] * W for _ in range(H)]
    for s, dom in zip(grid.slots, doms):
        pat = grid.slot_pattern(s)
        L = len(s)
        for p, (r, c) in enumerate(s.cells):
            if pat[p] != EMPTY:
                continue
            letters = 0
            if dom:
                for k in range(26):
                    if dom & wl.pos[L][p][k]:
                        letters |= 1 << k
            allowed[r][c] = letters if allowed[r][c] is None else allowed[r][c] & letters
    out = []
    for r in range(H):
        row = []
        for c in range(W):
            if grid.cells[r][c] != EMPTY:
                row.append(-1)
            elif allowed[r][c] is None:
                row.append(26)
            else:
                row.append(allowed[r][c].bit_count())
        out.append(row)
    return out
