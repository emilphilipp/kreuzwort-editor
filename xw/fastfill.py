"""Optional C99 accelerator bridge for xw.fill.Filler.

Compiles xw/_fastfill.c on-demand into xw/__pycache__/_fastfill.so if a C
compiler is available, and caches packed uint64_t bitset tables on WordList.
If compilation or loading fails for any reason, fast_fill() returns None and
Filler seamlessly falls back to pure Python.
"""

from __future__ import annotations

import ctypes
import os
import shutil
import subprocess
import threading
from pathlib import Path

MAX_LEN = 32
_DIR = Path(__file__).resolve().parent
_SRC = _DIR / "_fastfill.c"
_SO = _DIR / "__pycache__" / "_fastfill.so"

_LIB = None
_TRIED = False
_LOCK = threading.Lock()


class _LenData(ctypes.Structure):
    _fields_ = [
        ("n_words", ctypes.c_int),
        ("nw", ctypes.c_int),
        ("L", ctypes.c_int),
        ("pos_bits", ctypes.POINTER(ctypes.c_uint64)),
        ("wchars", ctypes.POINTER(ctypes.c_uint8)),
        ("scores", ctypes.POINTER(ctypes.c_int16)),
        ("prefer", ctypes.POINTER(ctypes.c_float)),
        ("pref_bits", ctypes.POINTER(ctypes.c_uint64)),
    ]


def _load_lib():
    global _LIB, _TRIED
    if _TRIED:
        return _LIB
    with _LOCK:
        if _TRIED:
            return _LIB
        _TRIED = True
        if not _SRC.exists():
            return None
        try:
            need_build = (not _SO.exists()) or (_SO.stat().st_mtime < _SRC.stat().st_mtime)
            if need_build:
                # On Windows clang builds for MSVC and rejects these flags; gcc (MinGW) works.
                names = ("gcc", "cc") if os.name == "nt" else ("cc", "clang", "gcc")
                cc = next(filter(None, map(shutil.which, names)), None)
                if not cc:
                    return None
                _SO.parent.mkdir(parents=True, exist_ok=True)
                tmp_so = _SO.with_suffix(f".{os.getpid()}.tmp.so")
                res = subprocess.run(
                    [cc, "-O3", "-shared", "-fPIC", str(_SRC), "-o", str(tmp_so), "-lm", *(["-static"] if os.name == "nt" else [])],
                    capture_output=True,
                    timeout=30,
                )
                if res.returncode != 0:
                    tmp_so.unlink(missing_ok=True)
                    return None
                tmp_so.replace(_SO)

            lib = ctypes.CDLL(str(_SO))
            fn = lib.fast_fill_c
            fn.restype = ctypes.c_int
            fn.argtypes = [
                ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                ctypes.c_int, ctypes.c_int, ctypes.c_double, ctypes.c_uint64,
                ctypes.c_int, ctypes.c_double, ctypes.c_double, ctypes.c_double, ctypes.c_double,
                ctypes.c_double, ctypes.c_double, ctypes.c_int, ctypes.c_double, ctypes.c_int,
                ctypes.POINTER(ctypes.c_int),
                ctypes.POINTER(ctypes.c_int),
                ctypes.POINTER(ctypes.c_uint8),
                ctypes.POINTER(ctypes.c_uint64),
                ctypes.POINTER(ctypes.c_size_t),
                ctypes.POINTER(_LenData),
                ctypes.POINTER(ctypes.c_int),
                ctypes.POINTER(ctypes.c_int),
                ctypes.POINTER(ctypes.c_int),
                ctypes.POINTER(ctypes.c_int),
                ctypes.POINTER(ctypes.c_int),
                ctypes.POINTER(ctypes.c_int),
                ctypes.POINTER(ctypes.c_int),
                ctypes.POINTER(ctypes.c_int),
                ctypes.c_int,
                ctypes.POINTER(ctypes.c_int),
                ctypes.POINTER(ctypes.c_int),
                ctypes.POINTER(ctypes.c_int),
                ctypes.POINTER(ctypes.POINTER(ctypes.c_int32)),
                ctypes.POINTER(ctypes.c_int),
                ctypes.POINTER(ctypes.c_int),
                ctypes.POINTER(ctypes.c_int),
                ctypes.POINTER(ctypes.c_int),
                ctypes.POINTER(ctypes.c_int32),
                ctypes.POINTER(ctypes.c_double),
                ctypes.POINTER(ctypes.c_int32),
                ctypes.POINTER(ctypes.c_int),
                ctypes.POINTER(ctypes.c_int),
                ctypes.POINTER(ctypes.c_int),
                ctypes.POINTER(ctypes.c_int),
            ]
            _LIB = lib
        except Exception:
            _LIB = None
        return _LIB


def _int_to_u64_bytes(val: int, nw: int) -> bytes:
    return val.to_bytes(nw * 8, "little")


def _pack_wordlist(wl, min_score: int):
    """Build and cache packed C tables for all active lengths of `wl` at `min_score`."""
    cache = wl.__dict__.setdefault("_c_packed", {})
    packed = cache.get(min_score)
    if packed is not None:
        return packed
    with _LOCK:
        packed = cache.get(min_score)
        if packed is not None:
            return packed
        packed = _pack_wordlist_unlocked(wl, min_score)
        cache[min_score] = packed
        return packed


def _pack_wordlist_unlocked(wl, min_score: int):

    len_arr = (_LenData * (MAX_LEN + 1))()
    keepalive = []
    word_group_ptrs = (ctypes.POINTER(ctypes.c_int32) * (MAX_LEN + 1))()

    # Build synonym exclusion groups restricted to words active at min_score
    seen_groups: dict[frozenset, int] = {}
    grp_members: list[list[tuple[int, int]]] = []
    n_active_by_len: dict[int, int] = {}
    for L in wl.by_len:
        if L > MAX_LEN:
            continue
        sm = wl.score_mask(L, min_score)
        n_active_by_len[L] = sm.bit_length()

    for g in set(wl.group_of.values()):
        members = []
        for w in g:
            L = len(w)
            if L > MAX_LEN:
                continue
            wid = wl.ids.get(L, {}).get(w)
            if wid is not None and wid < n_active_by_len.get(L, 0):
                members.append((L, wid))
        if len(members) > 1:
            gid = len(grp_members)
            seen_groups[g] = gid
            grp_members.append(members)

    grp_off = [0]
    grp_len = []
    grp_wid = []
    for members in grp_members:
        for L, wid in members:
            grp_len.append(L)
            grp_wid.append(wid)
        grp_off.append(len(grp_len))

    c_grp_off = (ctypes.c_int * len(grp_off))(*grp_off)
    c_grp_len = (ctypes.c_int * max(1, len(grp_len)))(*grp_len) if grp_len else (ctypes.c_int * 1)(0)
    c_grp_wid = (ctypes.c_int * max(1, len(grp_wid)))(*grp_wid) if grp_wid else (ctypes.c_int * 1)(0)
    keepalive.extend([c_grp_off, c_grp_len, c_grp_wid])

    for L, ws in wl.by_len.items():
        if L > MAX_LEN:
            continue
        n_words = n_active_by_len[L]
        if n_words == 0:
            continue
        nw = (n_words + 63) // 64
        sm = wl.score_mask(L, min_score)

        # Pack pos_bits [L * 26 * nw] uint64_t directly from Python ints
        buf = bytearray(L * 26 * nw * 8)
        stride = nw * 8
        table = wl.pos[L]
        off = 0
        for p in range(L):
            row = table[p]
            for ch in range(26):
                buf[off:off + stride] = (row[ch] & sm).to_bytes(stride, "little")
                off += stride
        c_pos = (ctypes.c_uint64 * (L * 26 * nw)).from_buffer(buf)

        # Pack word_chars [n_words * L] uint8_t
        wbytes = bytearray(n_words * L)
        idx = 0
        for wid in range(n_words):
            for ch in ws[wid].encode("ascii"):
                wbytes[idx] = ch - 65
                idx += 1
        c_wc = (ctypes.c_uint8 * (n_words * L)).from_buffer(wbytes)

        # Pack scores [n_words] int16_t
        c_sc = (ctypes.c_int16 * n_words)(*wl.scores[L][:n_words])

        # Pack word_group [n_words] int32_t (-1 if none)
        wg_list = [-1] * n_words
        has_grp = False
        for wid in range(n_words):
            g = wl.group_of.get(ws[wid])
            if g is not None and g in seen_groups:
                wg_list[wid] = seen_groups[g]
                has_grp = True
        if has_grp:
            c_wg = (ctypes.c_int32 * n_words)(*wg_list)
            word_group_ptrs[L] = c_wg
            keepalive.append(c_wg)

        len_arr[L].n_words = n_words
        len_arr[L].nw = nw
        len_arr[L].L = L
        len_arr[L].pos_bits = c_pos
        len_arr[L].wchars = c_wc
        len_arr[L].scores = c_sc
        len_arr[L].prefer = None
        len_arr[L].pref_bits = None
        keepalive.extend([buf, c_pos, wbytes, c_wc, c_sc])

    packed = (len_arr, n_active_by_len, len(grp_members), c_grp_off, c_grp_len, c_grp_wid, word_group_ptrs, keepalive)
    return packed


def fast_fill(filler):
    """Run C99 solver on `filler` after `filler._init_domains()` has populated domains.

    Returns (Grid | None, message) or None if C accelerator is unavailable/inapplicable.
    """
    lib = _load_lib()
    if lib is None:
        return None
    if any(L > MAX_LEN for L in filler.L):
        return None

    wl = filler.wl
    packed = _pack_wordlist(wl, filler.min_score)
    len_arr, n_active_by_len, n_groups, c_grp_off, c_grp_len, c_grp_wid, word_group_ptrs, _ = packed

    n = filler.n
    # Optional prefer bonuses per length
    pref_keepalive = []
    if filler.prefer:
        len_arr_use = (_LenData * (MAX_LEN + 1))()
        ctypes.memmove(len_arr_use, len_arr, ctypes.sizeof(len_arr_use))
        by_len_pref: dict[int, list[tuple[int, float]]] = {}
        for w, bonus in filler.prefer.items():
            L = len(w)
            if L > MAX_LEN or not bonus:
                continue
            wid = wl.ids.get(L, {}).get(w)
            if wid is not None and wid < n_active_by_len.get(L, 0):
                by_len_pref.setdefault(L, []).append((wid, float(bonus)))
        for L, pairs in by_len_pref.items():
            n_words = len_arr_use[L].n_words
            nw = len_arr_use[L].nw
            c_pf = (ctypes.c_float * n_words)()
            pm = 0
            for wid, bonus in pairs:
                c_pf[wid] = bonus
                pm |= 1 << wid
            pbuf = bytearray(pm.to_bytes(nw * 8, "little"))
            c_pb = (ctypes.c_uint64 * nw).from_buffer(pbuf)
            len_arr_use[L].prefer = c_pf
            len_arr_use[L].pref_bits = c_pb
            pref_keepalive.extend([c_pf, pbuf, c_pb])
    else:
        len_arr_use = len_arr

    # Optional native paired-slot constraints: list of (slot_i, slot_j, [(wa, wb), ...])
    pair_constraints = getattr(filler, "pair_constraints", None) or []
    c_pair_partner = None
    c_pair_off = None
    c_pair_wa = None
    c_pair_wb = None
    pair_keepalive = []
    if pair_constraints:
        partner_arr = [-1] * n
        entries_by_slot: list[list[tuple[int, int]]] = [[] for _ in range(n)]
        has_active_pair = False
        for slot_i, slot_j, pairs in pair_constraints:
            Li, Lj = filler.L[slot_i], filler.L[slot_j]
            ids_i = wl.ids.get(Li, {})
            ids_j = wl.ids.get(Lj, {})
            ni = n_active_by_len.get(Li, 0)
            nj = n_active_by_len.get(Lj, 0)
            # If either slot is already completely filled, restrict the other directly
            if filler.assigned[slot_i] and filler.assigned[slot_j]:
                wi = filler._pattern(slot_i)
                wj = filler._pattern(slot_j)
                if (wi, wj) not in pairs:
                    return None, f"Pre-filled pair ({filler.slots[slot_i].key}, {filler.slots[slot_j].key}) violates pair constraint."
                continue
            if filler.assigned[slot_i] and not filler.assigned[slot_j]:
                wi = filler._pattern(slot_i)
                mask_j = 0
                for wa, wb in pairs:
                    if wa == wi:
                        wid_b = ids_j.get(wb)
                        if wid_b is not None and wid_b < nj:
                            mask_j |= 1 << wid_b
                filler.dom[slot_j] &= mask_j
                if not filler.dom[slot_j]:
                    return None, f"Pair constraint leaves no valid partner for {filler.slots[slot_j].key}."
                continue
            if filler.assigned[slot_j] and not filler.assigned[slot_i]:
                wj = filler._pattern(slot_j)
                mask_i = 0
                for wa, wb in pairs:
                    if wb == wj:
                        wid_a = ids_i.get(wa)
                        if wid_a is not None and wid_a < ni:
                            mask_i |= 1 << wid_a
                filler.dom[slot_i] &= mask_i
                if not filler.dom[slot_i]:
                    return None, f"Pair constraint leaves no valid partner for {filler.slots[slot_i].key}."
                continue

            # Both unassigned: register native bidirectional pair constraint
            if partner_arr[slot_i] != -1 or partner_arr[slot_j] != -1:
                raise ValueError(f"Slot {slot_i} or {slot_j} already participates in another pair constraint.")
            seen_ij: set[tuple[int, int]] = set()
            for wa, wb in pairs:
                wid_a = ids_i.get(wa)
                wid_b = ids_j.get(wb)
                if wid_a is not None and wid_a < ni and wid_b is not None and wid_b < nj:
                    if (wid_a, wid_b) not in seen_ij:
                        seen_ij.add((wid_a, wid_b))
                        entries_by_slot[slot_i].append((wid_a, wid_b))
                        entries_by_slot[slot_j].append((wid_b, wid_a))
            if not entries_by_slot[slot_i]:
                return None, f"No active dictionary pairs fit ({filler.slots[slot_i].key}, {filler.slots[slot_j].key}) at min_score={filler.min_score}."
            partner_arr[slot_i] = slot_j
            partner_arr[slot_j] = slot_i
            has_active_pair = True

        if has_active_pair:
            p_off = [0]
            p_wa = []
            p_wb = []
            for i in range(n):
                for wa, wb in entries_by_slot[i]:
                    p_wa.append(wa)
                    p_wb.append(wb)
                p_off.append(len(p_wa))
            c_pair_partner = (ctypes.c_int * n)(*partner_arr)
            c_pair_off = (ctypes.c_int * (n + 1))(*p_off)
            c_pair_wa = (ctypes.c_int * max(1, len(p_wa)))(*p_wa) if p_wa else (ctypes.c_int * 1)(0)
            c_pair_wb = (ctypes.c_int * max(1, len(p_wb)))(*p_wb) if p_wb else (ctypes.c_int * 1)(0)
            pair_keepalive.extend([c_pair_partner, c_pair_off, c_pair_wa, c_pair_wb])

    # Pack initial domains from filler.dom (respects custom _init_domains overrides!)
    init_dom_off = [0]
    total_nw = 0
    for i in range(n):
        L = filler.L[i]
        nw = len_arr_use[L].nw
        total_nw += nw
        init_dom_off.append(total_nw)

    dom_bytes = bytearray(max(1, total_nw) * 8)
    for i in range(n):
        if filler.assigned[i]:
            continue
        L = filler.L[i]
        nw = len_arr_use[L].nw
        if nw == 0:
            continue
        sm = wl.score_mask(L, filler.min_score)
        d = filler.dom[i] & sm
        off_b = init_dom_off[i] * 8
        dom_bytes[off_b:off_b + nw * 8] = d.to_bytes(nw * 8, "little")

    c_dom_flat = (ctypes.c_uint64 * max(1, total_nw)).from_buffer(dom_bytes)
    c_dom_off = (ctypes.c_size_t * (n + 1))(*init_dom_off)
    c_slot_len = (ctypes.c_int * n)(*filler.L)
    c_slot_off = (ctypes.c_int * n)(*filler._off)
    c_init_assigned = (ctypes.c_uint8 * n)(*(1 if a else 0 for a in filler.assigned))

    # CSR crossings
    cross_off = [0]
    cross_p, cross_j, cross_q, cross_ip, cross_jq = [], [], [], [], []
    for i in range(n):
        for p, idx_ip, j, q, idx_jq in filler.crossing[i]:
            cross_p.append(p)
            cross_j.append(j)
            cross_q.append(q)
            cross_ip.append(idx_ip)
            cross_jq.append(idx_jq)
        cross_off.append(len(cross_p))
    nc = max(1, len(cross_p))
    c_cross_off = (ctypes.c_int * (n + 1))(*cross_off)
    c_cross_p = (ctypes.c_int * nc)(*cross_p) if cross_p else (ctypes.c_int * 1)(0)
    c_cross_j = (ctypes.c_int * nc)(*cross_j) if cross_j else (ctypes.c_int * 1)(0)
    c_cross_q = (ctypes.c_int * nc)(*cross_q) if cross_q else (ctypes.c_int * 1)(0)
    c_cross_ip = (ctypes.c_int * nc)(*cross_ip) if cross_ip else (ctypes.c_int * 1)(0)
    c_cross_jq = (ctypes.c_int * nc)(*cross_jq) if cross_jq else (ctypes.c_int * 1)(0)

    # CSR slots by length
    sbl_off = [0] * (MAX_LEN + 2)
    sbl_slots = []
    for L in range(MAX_LEN + 1):
        sbl_off[L] = len(sbl_slots)
        sbl_slots.extend(filler._slots_by_len.get(L, ()))
    sbl_off[MAX_LEN + 1] = len(sbl_slots)
    c_sbl_off = (ctypes.c_int * (MAX_LEN + 2))(*sbl_off)
    c_sbl_slots = (ctypes.c_int * max(1, len(sbl_slots)))(*sbl_slots) if sbl_slots else (ctypes.c_int * 1)(0)

    out_chosen = (ctypes.c_int32 * n)()
    inout_weight = (ctypes.c_double * n)(*filler.weight)
    out_fails = (ctypes.c_int32 * n)()
    out_restarts = ctypes.c_int(0)
    out_nodes = ctypes.c_int(0)
    out_proved_opt = ctypes.c_int(0)
    out_dual_prunes = ctypes.c_int(0)

    seed64 = filler.rng.getrandbits(64)
    budget0 = int(getattr(filler, "BUDGET0", 2000))
    optimize = 1 if getattr(filler, "optimize", False) else 0
    look_weight = float(getattr(filler, "look_weight", 3.0))
    noise_scale = float(getattr(filler, "noise_scale", 2.5))
    pref_obj_weight = float(getattr(filler, "pref_obj_weight", 10.0))
    init_lb = getattr(filler, "init_lower_bound", None)
    init_lower_bound = float(init_lb) if init_lb is not None else -1e30
    concave_alpha = float(getattr(filler, "concave_alpha", 0.0))
    concave_pivot = float(getattr(filler, "concave_pivot", 58.0))
    use_dual_bound = 1 if getattr(filler, "use_dual_bound", True) else 0
    regret_weight = float(getattr(filler, "regret_weight", 0.0))
    lds_mode = 1 if getattr(filler, "lds_mode", False) else 0

    rc = lib.fast_fill_c(
        n, filler._total_pos,
        1 if filler.allow_dupes else 0,
        1 if filler.propagate else 0,
        int(filler.beam),
        budget0,
        float(filler.time_limit),
        seed64,
        optimize,
        look_weight,
        noise_scale,
        pref_obj_weight,
        init_lower_bound,
        concave_alpha,
        concave_pivot,
        use_dual_bound,
        regret_weight,
        lds_mode,
        c_slot_len, c_slot_off, c_init_assigned,
        c_dom_flat, c_dom_off, len_arr_use,
        c_cross_off, c_cross_p, c_cross_j, c_cross_q, c_cross_ip, c_cross_jq,
        c_sbl_off, c_sbl_slots,
        n_groups, c_grp_off, c_grp_len, c_grp_wid, word_group_ptrs,
        c_pair_partner, c_pair_off, c_pair_wa, c_pair_wb,
        out_chosen, inout_weight, out_fails,
        ctypes.byref(out_restarts), ctypes.byref(out_nodes),
        ctypes.byref(out_proved_opt), ctypes.byref(out_dual_prunes),
    )

    for i in range(n):
        filler.weight[i] = inout_weight[i]
        if out_fails[i]:
            filler.fails[i] = filler.fails.get(i, 0) + int(out_fails[i])
    filler.nodes = int(out_nodes.value)
    filler.proved_opt = bool(out_proved_opt.value)
    filler.dual_prunes = int(out_dual_prunes.value)

    if rc == 1:
        filler.chosen = [None] * n
        for i in range(n):
            wid = int(out_chosen[i])
            if wid >= 0:
                filler.chosen[i] = filler._ws_of[i][wid]
        filler._apply_chosen()
        tag = " (proved optimal)" if filler.proved_opt else (" (B&B)" if optimize else "")
        return filler.grid, f"filled{tag} after {out_restarts.value} restart(s), {out_nodes.value} nodes"
    if rc == -2:
        bad = [filler.slots[i].key for i in range(n) if int(out_chosen[i]) == -2]
        return None, ("Unfillable as is: crossing constraints leave no word for " + ", ".join(bad[:4])
                      + ". Change black squares near it, lower min score or add words.")
    if rc == -1:
        return None, f"Gave up after {filler.time_limit:.0f}s ({out_restarts.value} restarts)." + filler.bottlenecks()
    return None, ("No fill found (search exhausted). Try a lower min score, different black squares or other theme letters."
                  + filler.bottlenecks())
