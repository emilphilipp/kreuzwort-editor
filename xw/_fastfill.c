/* Fast C99 AC-3 + dom/wdeg backtracking crossword filler.
 *
 * Compiled on-demand by xw/fastfill.py via `cc -O3 -shared -fPIC`.
 * Pure-Python fallback in xw/fill.py is used automatically if unavailable.
 */

#include <math.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#define ALL26 ((1u << 26) - 1u)
#define MAX_LEN 32

typedef struct {
    int n_words;
    int nw;
    int L;
    const uint64_t *pos_bits;   /* [L * 26 * nw] */
    const uint8_t  *wchars;     /* [n_words * L] values 0..25 */
    const int16_t  *scores;     /* [n_words] */
    const float    *prefer;     /* [n_words] or NULL */
    const uint64_t *pref_bits;  /* [nw] or NULL */
} LenData;

typedef struct {
    int slot;
    int prev_cnt;
    int prev_lo;
    int prev_hi;
    uint32_t prev_ver;
    size_t word_off;
} UndoDom;

typedef struct {
    int idx;
    uint32_t prev_mask;
    uint32_t prev_ver;
} UndoLmask;

typedef struct {
    int n_slots;
    int total_pos;
    int allow_dupes;
    int do_propagate;
    int beam;
    int beam_clipped;

    const int *slot_len;
    const int *slot_off;
    const LenData *len_tables;  /* indexed by length L (0..MAX_LEN) */

    /* CSR crossings */
    const int *cross_off;
    const int *cross_p;
    const int *cross_j;
    const int *cross_q;
    const int *cross_idx_ip;
    const int *cross_idx_jq;

    /* Slots grouped by length (CSR) */
    const int *sbl_off;         /* [MAX_LEN + 2] */
    const int *sbl_slots;

    /* Synonym exclusion groups (CSR over (len, wid) pairs) */
    int n_groups;
    const int *grp_off;         /* [n_groups + 1] */
    const int *grp_len;
    const int *grp_wid;
    /* Mapping (L, wid) -> group_id (-1 if none), per length */
    const int32_t *const *word_group; /* [MAX_LEN + 1] */

    /* Paired-slot constraints (optional: pair_partner == NULL if unused).
     * If pair_partner[i] = k >= 0, slot i and slot k are mutually constrained
     * so that (wid_i, wid_k) must appear in pair_off[i]..pair_off[i+1]. */
    const int *pair_partner;    /* [n_slots] or NULL */
    const int *pair_off;        /* [n_slots + 1] or NULL */
    const int *pair_wid_a;      /* allowed wid for slot i */
    const int *pair_wid_b;      /* corresponding wid for partner[i] */
    uint64_t *pair_tmp;         /* scratch bitset [max_nw] */

    /* Mutable search state */
    uint64_t **dom;             /* [n_slots] -> uint64_t[nw] */
    int *dom_cnt;               /* [n_slots] */
    int *dom_lo;                /* [n_slots] first active uint64_t word */
    int *dom_hi;                /* [n_slots] last active uint64_t word (inclusive) */
    uint32_t *dom_ver;          /* [n_slots] */
    uint8_t *assigned;          /* [n_slots] */
    int32_t *chosen;            /* [n_slots] */
    double *weight;             /* [n_slots] */
    int32_t *fails;             /* [n_slots] */
    uint8_t *dual_used;         /* [n_slots] scratch for disjoint pairwise dual bound */
    double *ub_cache;           /* [n_slots] scratch for per-slot UB in search() */

    uint32_t *lmask;            /* [total_pos] */
    uint32_t *lmask_ver;        /* [total_pos] */

    /* Undo trails (dynamically grown) */
    UndoDom *ud;
    size_t ud_len, ud_cap;
    uint64_t *ud_words;
    size_t udw_len, udw_cap;

    UndoLmask *ul;
    size_t ul_len, ul_cap;

    /* Propagation queue (circular buffer) */
    int *queue;
    uint8_t *inq;

    /* Shared scratch buffers for search() candidate selection (keeps recursion stack tiny!) */
    int *cand_ids_tmp;
    void *scored_tmp;

    /* Search control & anytime branch-and-bound */
    int optimize;               /* 0 = first solution, 1 = anytime B&B maximize score */
    double look_weight;         /* default 3.0 */
    double noise_scale;         /* default 2.5 */
    double pref_obj_weight;     /* prefer weight in B&B objective (default 10.0) */
    double score_lut[128];      /* monotone concave score lookup table */
    int use_dual_bound;         /* 1 = enable disjoint pairwise crossing dual bound */
    double regret_weight;       /* >0 = boost high-regret slots during B&B */
    int lds_mode;               /* 1 = iterative Limited Discrepancy Search in B&B */
    int lds_clipped;            /* 1 if current LDS wave pruned any k>=1 branch */
    int dual_prunes;            /* count of subtrees pruned by crossing dual bound */
    double cur_score;
    double best_score;
    int has_bound;              /* 1 once best_score holds an active lower bound */
    int has_best;               /* 1 once best_chosen holds an actual found solution */
    int32_t *best_chosen;       /* [n_slots] when optimize == 1 */

    int nodes;
    int total_nodes;
    int budget;                 /* <= 0 means unlimited (time-bounded only) */
    double deadline;
    int status;                 /* 0=running/false, 1=solved, 2=budget, 3=timeout */
    uint64_t rng_state;
} Solver;

static inline double now_sec(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec * 1e-9;
}

static inline double rng_next_double(Solver *S) {
    /* splitmix64 */
    uint64_t z = (S->rng_state += 0x9e3779b97f4a7c15ULL);
    z = (z ^ (z >> 30)) * 0xbf58476d1ce4e5b9ULL;
    z = (z ^ (z >> 27)) * 0x94d049bb133111ebULL;
    z = z ^ (z >> 31);
    return (double)(z >> 11) * (1.0 / 9007199254740992.0);
}

static inline int push_undo_dom(Solver *S, int slot, int nw) {
    (void)nw;
    int lo = S->dom_lo[slot];
    int hi = S->dom_hi[slot];
    int span = (hi >= lo) ? (hi - lo + 1) : 0;
    if (S->ud_len >= S->ud_cap) {
        size_t ncap = S->ud_cap ? S->ud_cap * 2 : 4096;
        UndoDom *p = (UndoDom *)realloc(S->ud, ncap * sizeof(UndoDom));
        if (!p) return 0;
        S->ud = p;
        S->ud_cap = ncap;
    }
    if (S->udw_len + (size_t)span > S->udw_cap) {
        size_t ncap = S->udw_cap ? S->udw_cap * 2 : 65536;
        while (ncap < S->udw_len + (size_t)span) ncap *= 2;
        uint64_t *p = (uint64_t *)realloc(S->ud_words, ncap * sizeof(uint64_t));
        if (!p) return 0;
        S->ud_words = p;
        S->udw_cap = ncap;
    }
    UndoDom *u = &S->ud[S->ud_len++];
    u->slot = slot;
    u->prev_cnt = S->dom_cnt[slot];
    u->prev_lo = lo;
    u->prev_hi = hi;
    u->prev_ver = S->dom_ver[slot];
    u->word_off = S->udw_len;
    if (span > 0) {
        memcpy(S->ud_words + S->udw_len, S->dom[slot] + lo, (size_t)span * sizeof(uint64_t));
        S->udw_len += (size_t)span;
    }
    return 1;
}

static inline int push_undo_lmask(Solver *S, int idx) {
    if (S->ul_len >= S->ul_cap) {
        size_t ncap = S->ul_cap ? S->ul_cap * 2 : 8192;
        UndoLmask *p = (UndoLmask *)realloc(S->ul, ncap * sizeof(UndoLmask));
        if (!p) return 0;
        S->ul = p;
        S->ul_cap = ncap;
    }
    UndoLmask *u = &S->ul[S->ul_len++];
    u->idx = idx;
    u->prev_mask = S->lmask[idx];
    u->prev_ver = S->lmask_ver[idx];
    return 1;
}

static inline void rollback(Solver *S, size_t ud_mark, size_t udw_mark, size_t ul_mark) {
    while (S->ud_len > ud_mark) {
        UndoDom *u = &S->ud[--S->ud_len];
        int slot = u->slot;
        int lo = u->prev_lo;
        int hi = u->prev_hi;
        int span = (hi >= lo) ? (hi - lo + 1) : 0;
        if (span > 0) {
            memcpy(S->dom[slot] + lo, S->ud_words + u->word_off, (size_t)span * sizeof(uint64_t));
        }
        S->dom_cnt[slot] = u->prev_cnt;
        S->dom_lo[slot] = lo;
        S->dom_hi[slot] = hi;
        S->dom_ver[slot] = u->prev_ver;
    }
    S->udw_len = udw_mark;
    while (S->ul_len > ul_mark) {
        UndoLmask *u = &S->ul[--S->ul_len];
        S->lmask[u->idx] = u->prev_mask;
        S->lmask_ver[u->idx] = u->prev_ver;
    }
}

static inline uint32_t get_lmask(Solver *S, int slot, int pos, int idx, int track_undo) {
    uint32_t cur_ver = S->dom_ver[slot];
    if (S->lmask_ver[idx] == cur_ver) {
        return S->lmask[idx];
    }
    uint32_t old_mask = S->lmask[idx];
    if ((old_mask & (old_mask - 1u)) == 0u) {
        if (track_undo) push_undo_lmask(S, idx);
        S->lmask_ver[idx] = cur_ver;
        return old_mask;
    }
    const LenData *ld = &S->len_tables[S->slot_len[slot]];
    const uint64_t *d = S->dom[slot];
    int nw = ld->nw;
    int lo = S->dom_lo[slot];
    int hi = S->dom_hi[slot];
    int cnt = S->dom_cnt[slot];
    uint32_t m = 0;

    if (cnt <= 24) {
        const uint8_t *wc = ld->wchars;
        int L = ld->L;
        for (int w = lo; w <= hi; w++) {
            uint64_t x = d[w];
            while (x) {
                int b = __builtin_ctzll(x);
                int wid = (w << 6) + b;
                m |= 1u << wc[(size_t)wid * L + pos];
                x &= x - 1;
            }
        }
    } else {
        const uint64_t *pos_p = ld->pos_bits + (size_t)pos * 26 * nw;
        uint32_t x = old_mask;
        while (x) {
            int ch = __builtin_ctz(x);
            const uint64_t *t = pos_p + (size_t)ch * nw;
            for (int w = lo; w <= hi; w++) {
                if (d[w] & t[w]) {
                    m |= 1u << ch;
                    break;
                }
            }
            x &= x - 1;
        }
    }
    if (track_undo) push_undo_lmask(S, idx);
    S->lmask[idx] = m;
    S->lmask_ver[idx] = cur_ver;
    return m;
}

static int propagate(Solver *S, int q_len, int max_steps, int track_undo) {
    int qcap = S->n_slots + 1;
    int head = 0, tail = q_len;
    int steps = 0;
    while (head != tail && steps < max_steps) {
        int j = S->queue[head++];
        if (head == qcap) head = 0;
        S->inq[j] = 0;
        steps++;

        int cs = S->cross_off[j];
        int ce = S->cross_off[j + 1];
        for (int ci = cs; ci < ce; ci++) {
            int k = S->cross_j[ci];
            if (S->assigned[k]) continue;
            int q = S->cross_p[ci];
            int r = S->cross_q[ci];
            int idx_jq = S->cross_idx_ip[ci];
            int idx_kr = S->cross_idx_jq[ci];

            uint32_t lj = get_lmask(S, j, q, idx_jq, track_undo);
            if (lj == ALL26) continue;

            uint32_t lk = get_lmask(S, k, r, idx_kr, track_undo);
            uint32_t gone = lk & ~lj;
            if (!gone) continue;

            uint32_t keep = lk & lj;
            if (!keep) {
                S->weight[k] += 1.0;
                S->weight[j] += 1.0;
                goto fail;
            }

            const LenData *ldk = &S->len_tables[S->slot_len[k]];
            int nw = ldk->nw;
            const uint64_t *pos_k_r = ldk->pos_bits + (size_t)r * 26 * nw;
            uint64_t *dk = S->dom[k];
            int lo = S->dom_lo[k];
            int hi = S->dom_hi[k];

            if (track_undo) {
                if (!push_undo_dom(S, k, nw)) goto fail;
            }
            int ncnt = 0;
            int nlo = hi + 1;
            int nhi = -1;
            if ((keep & (keep - 1u)) == 0u) {
                int ch = __builtin_ctz(keep);
                const uint64_t *t = pos_k_r + (size_t)ch * nw;
                for (int w = lo; w <= hi; w++) {
                    uint64_t v = dk[w] & t[w];
                    dk[w] = v;
                    if (v) {
                        if (nlo > w) nlo = w;
                        nhi = w;
                        ncnt += __builtin_popcountll(v);
                    }
                }
            } else if (__builtin_popcount(keep) < __builtin_popcount(gone)) {
                int klist[26], nk = 0;
                for (uint32_t x = keep; x; x &= x - 1) klist[nk++] = __builtin_ctz(x);
                for (int w = lo; w <= hi; w++) {
                    uint64_t dw = dk[w];
                    if (!dw) continue;
                    uint64_t u = 0;
                    for (int a = 0; a < nk; a++) u |= pos_k_r[(size_t)klist[a] * nw + w];
                    uint64_t v = dw & u;
                    dk[w] = v;
                    if (v) {
                        if (nlo > w) nlo = w;
                        nhi = w;
                        ncnt += __builtin_popcountll(v);
                    }
                }
            } else {
                int glist[26], ng = 0;
                for (uint32_t x = gone; x; x &= x - 1) glist[ng++] = __builtin_ctz(x);
                for (int w = lo; w <= hi; w++) {
                    uint64_t dw = dk[w];
                    if (!dw) continue;
                    uint64_t u = 0;
                    for (int a = 0; a < ng; a++) u |= pos_k_r[(size_t)glist[a] * nw + w];
                    uint64_t v = dw & ~u;
                    dk[w] = v;
                    if (v) {
                        if (nlo > w) nlo = w;
                        nhi = w;
                        ncnt += __builtin_popcountll(v);
                    }
                }
            }

            S->dom_cnt[k] = ncnt;
            S->dom_lo[k] = (ncnt > 0) ? nlo : 0;
            S->dom_hi[k] = (ncnt > 0) ? nhi : -1;
            S->dom_ver[k]++;
            if (track_undo) push_undo_lmask(S, idx_kr);
            S->lmask[idx_kr] = keep;
            S->lmask_ver[idx_kr] = S->dom_ver[k];

            if (ncnt == 0) {
                S->weight[k] += 1.0;
                S->weight[j] += 1.0;
                goto fail;
            }
            if (!S->inq[k]) {
                S->inq[k] = 1;
                S->queue[tail++] = k;
                if (tail == qcap) tail = 0;
            }
        }

        /* Bidirectional paired-slot AC-3 propagation */
        if (S->pair_partner && S->pair_partner[j] >= 0) {
            int k = S->pair_partner[j];
            if (!S->assigned[k]) {
                const LenData *ldk = &S->len_tables[S->slot_len[k]];
                int nwk = ldk->nw;
                int lo = S->dom_lo[k];
                int hi = S->dom_hi[k];
                int jlo = S->dom_lo[j];
                int jhi = S->dom_hi[j];
                uint64_t *tmp = S->pair_tmp;
                if (hi >= lo) {
                    memset(tmp + lo, 0, (size_t)(hi - lo + 1) * sizeof(uint64_t));
                }
                const uint64_t *dj = S->dom[j];
                int p0 = S->pair_off[j];
                int p1 = S->pair_off[j + 1];
                for (int e = p0; e < p1; e++) {
                    int wa = S->pair_wid_a[e];
                    int wj = wa >> 6;
                    if (wj >= jlo && wj <= jhi && ((dj[wj] >> (wa & 63)) & 1ULL)) {
                        int wb = S->pair_wid_b[e];
                        int wk = wb >> 6;
                        if (wk >= lo && wk <= hi) {
                            tmp[wk] |= 1ULL << (wb & 63);
                        }
                    }
                }
                uint64_t *dk = S->dom[k];
                int changed = 0;
                for (int w = lo; w <= hi; w++) {
                    if ((dk[w] & tmp[w]) != dk[w]) { changed = 1; break; }
                }
                if (changed) {
                    if (track_undo) {
                        if (!push_undo_dom(S, k, nwk)) goto fail;
                    }
                    int ncnt = 0;
                    int nlo = hi + 1;
                    int nhi = -1;
                    for (int w = lo; w <= hi; w++) {
                        uint64_t v = dk[w] & tmp[w];
                        dk[w] = v;
                        if (v) {
                            if (nlo > w) nlo = w;
                            nhi = w;
                            ncnt += __builtin_popcountll(v);
                        }
                    }
                    S->dom_cnt[k] = ncnt;
                    S->dom_lo[k] = (ncnt > 0) ? nlo : 0;
                    S->dom_hi[k] = (ncnt > 0) ? nhi : -1;
                    S->dom_ver[k]++;
                    if (ncnt == 0) {
                        S->weight[k] += 1.0;
                        S->weight[j] += 1.0;
                        goto fail;
                    }
                    if (!S->inq[k]) {
                        S->inq[k] = 1;
                        S->queue[tail++] = k;
                        if (tail == qcap) tail = 0;
                    }
                }
            }
        }
    }
    return 1;

fail:
    while (head != tail) {
        int j = S->queue[head++];
        if (head == qcap) head = 0;
        S->inq[j] = 0;
    }
    return 0;
}

static inline int exclude_word_from_len(Solver *S, int L2, int wid2, int *q_len) {
    int s0 = S->sbl_off[L2];
    int s1 = S->sbl_off[L2 + 1];
    int word_i = wid2 >> 6;
    uint64_t bit = 1ULL << (wid2 & 63);
    int nw2 = S->len_tables[L2].nw;
    for (int si = s0; si < s1; si++) {
        int j = S->sbl_slots[si];
        if (S->assigned[j]) continue;
        if (word_i < S->dom_lo[j] || word_i > S->dom_hi[j]) continue;
        uint64_t *dj = S->dom[j];
        if (dj[word_i] & bit) {
            if (!push_undo_dom(S, j, nw2)) return 0;
            dj[word_i] ^= bit;
            S->dom_cnt[j]--;
            S->dom_ver[j]++;
            if (S->dom_cnt[j] == 0) {
                S->dom_lo[j] = 0;
                S->dom_hi[j] = -1;
                S->weight[j] += 1.0;
                return 0;
            }
            if (dj[word_i] == 0) {
                if (word_i == S->dom_lo[j]) {
                    int lo = word_i + 1;
                    int hi = S->dom_hi[j];
                    while (lo <= hi && !dj[lo]) lo++;
                    S->dom_lo[j] = lo;
                }
                if (word_i == S->dom_hi[j]) {
                    int hi = word_i - 1;
                    int lo = S->dom_lo[j];
                    while (hi >= lo && !dj[hi]) hi--;
                    S->dom_hi[j] = hi;
                }
            }
            if (!S->inq[j]) {
                S->inq[j] = 1;
                S->queue[(*q_len)++] = j;
            }
        }
    }
    return 1;
}

static int place_and_propagate(Solver *S, int slot, int wid) {
    int n = S->n_slots;
    int L = S->slot_len[slot];
    const LenData *ld = &S->len_tables[L];
    const uint8_t *wch = ld->wchars + (size_t)wid * L;
    int q_len = 0;

    S->assigned[slot] = 1;
    S->chosen[slot] = wid;

    int cs = S->cross_off[slot];
    int ce = S->cross_off[slot + 1];
    for (int ci = cs; ci < ce; ci++) {
        int j = S->cross_j[ci];
        if (S->assigned[j]) continue;
        int p = S->cross_p[ci];
        int q = S->cross_q[ci];
        int idx_jq = S->cross_idx_jq[ci];
        int ch = wch[p];

        const LenData *ldj = &S->len_tables[S->slot_len[j]];
        int nw = ldj->nw;
        const uint64_t *t = ldj->pos_bits + ((size_t)q * 26 + ch) * nw;
        uint64_t *dj = S->dom[j];
        int lo = S->dom_lo[j];
        int hi = S->dom_hi[j];

        /* Quick check if already exact or changed */
        int changed = 0;
        for (int w = lo; w <= hi; w++) {
            if ((dj[w] & t[w]) != dj[w]) { changed = 1; break; }
        }
        if (changed) {
            if (!push_undo_dom(S, j, nw)) goto fail;
            int ncnt = 0;
            int nlo = hi + 1;
            int nhi = -1;
            for (int w = lo; w <= hi; w++) {
                uint64_t v = dj[w] & t[w];
                dj[w] = v;
                if (v) {
                    if (nlo > w) nlo = w;
                    nhi = w;
                    ncnt += __builtin_popcountll(v);
                }
            }
            S->dom_cnt[j] = ncnt;
            S->dom_lo[j] = (ncnt > 0) ? nlo : 0;
            S->dom_hi[j] = (ncnt > 0) ? nhi : -1;
            S->dom_ver[j]++;
            if (ncnt == 0) {
                S->weight[j] += 1.0;
                goto fail;
            }
            push_undo_lmask(S, idx_jq);
            S->lmask[idx_jq] = 1u << ch;
            S->lmask_ver[idx_jq] = S->dom_ver[j];
            if (!S->inq[j]) {
                S->inq[j] = 1;
                S->queue[q_len++] = j;
            }
        }
    }

    /* Paired-slot immediate partner restriction */
    if (S->pair_partner && S->pair_partner[slot] >= 0) {
        int k = S->pair_partner[slot];
        if (!S->assigned[k]) {
            const LenData *ldk = &S->len_tables[S->slot_len[k]];
            int nwk = ldk->nw;
            int lo = S->dom_lo[k];
            int hi = S->dom_hi[k];
            uint64_t *tmp = S->pair_tmp;
            if (hi >= lo) {
                memset(tmp + lo, 0, (size_t)(hi - lo + 1) * sizeof(uint64_t));
            }
            int p0 = S->pair_off[slot];
            int p1 = S->pair_off[slot + 1];
            for (int e = p0; e < p1; e++) {
                if (S->pair_wid_a[e] == wid) {
                    int wb = S->pair_wid_b[e];
                    int wk = wb >> 6;
                    if (wk >= lo && wk <= hi) {
                        tmp[wk] |= 1ULL << (wb & 63);
                    }
                }
            }
            uint64_t *dk = S->dom[k];
            int changed = 0;
            for (int w = lo; w <= hi; w++) {
                if ((dk[w] & tmp[w]) != dk[w]) { changed = 1; break; }
            }
            if (changed) {
                if (!push_undo_dom(S, k, nwk)) goto fail;
                int ncnt = 0;
                int nlo = hi + 1;
                int nhi = -1;
                for (int w = lo; w <= hi; w++) {
                    uint64_t v = dk[w] & tmp[w];
                    dk[w] = v;
                    if (v) {
                        if (nlo > w) nlo = w;
                        nhi = w;
                        ncnt += __builtin_popcountll(v);
                    }
                }
                S->dom_cnt[k] = ncnt;
                S->dom_lo[k] = (ncnt > 0) ? nlo : 0;
                S->dom_hi[k] = (ncnt > 0) ? nhi : -1;
                S->dom_ver[k]++;
                if (ncnt == 0) {
                    S->weight[k] += 1.0;
                    goto fail;
                }
                if (!S->inq[k]) {
                    S->inq[k] = 1;
                    S->queue[q_len++] = k;
                }
            }
        }
    }

    if (!S->allow_dupes) {
        int gid = -1;
        if (S->word_group[L]) gid = S->word_group[L][wid];
        if (gid < 0) {
            if (!exclude_word_from_len(S, L, wid, &q_len)) goto fail;
        } else {
            int g0 = S->grp_off[gid];
            int g1 = S->grp_off[gid + 1];
            for (int gi = g0; gi < g1; gi++) {
                if (!exclude_word_from_len(S, S->grp_len[gi], S->grp_wid[gi], &q_len)) goto fail;
            }
        }
    }

    if (S->do_propagate && q_len > 0) {
        return propagate(S, q_len, 100000, 1);
    }
    /* Clear inq if propagate disabled */
    for (int qi = 0; qi < q_len; qi++) S->inq[S->queue[qi]] = 0;
    return 1;

fail:
    for (int qi = 0; qi < q_len; qi++) S->inq[S->queue[qi]] = 0;
    (void)n;
    return 0;
}

typedef struct {
    double score;
    int wid;
} Cand;

static int cmp_cand_desc(const void *a, const void *b) {
    double da = ((const Cand *)a)->score;
    double db = ((const Cand *)b)->score;
    return (db > da) - (db < da);
}

static inline double lut_score(const Solver *S, int16_t raw_s) {
    int s = (int)raw_s;
    if (s < 0) s = 0;
    else if (s > 127) s = 127;
    return S->score_lut[s];
}

static inline int first_wid(const uint64_t *d, int lo, int hi) {
    for (int w = lo; w <= hi; w++) {
        if (d[w]) return (w << 6) + __builtin_ctzll(d[w]);
    }
    return -1;
}

static inline double slot_obj(const Solver *S, int slot, int wid) {
    const LenData *ld = &S->len_tables[S->slot_len[slot]];
    double s = lut_score(S, ld->scores[wid]);
    if (ld->prefer && S->pref_obj_weight > 0.0) {
        s += S->pref_obj_weight * (double)ld->prefer[wid];
    }
    return s;
}

/* Exact O(1) admissible upper bound on slot's maximum achievable objective
 * (since word IDs are sorted descending by base score and score_lut is strictly increasing). */
static inline double slot_ub(const Solver *S, int slot) {
    const LenData *ld = &S->len_tables[S->slot_len[slot]];
    const uint64_t *d = S->dom[slot];
    int lo = S->dom_lo[slot];
    int hi = S->dom_hi[slot];
    int fw = first_wid(d, lo, hi);
    if (fw < 0) return -1e30;
    double ub = lut_score(S, ld->scores[fw]);
    if (ld->pref_bits && S->pref_obj_weight > 0.0) {
        const uint64_t *pb = ld->pref_bits;
        const int16_t *sc = ld->scores;
        const float *pf = ld->prefer;
        double pw = S->pref_obj_weight;
        for (int w = lo; w <= hi; w++) {
            uint64_t x = d[w] & pb[w];
            while (x) {
                int wid = (w << 6) + __builtin_ctzll(x);
                double cand = lut_score(S, sc[wid]) + pw * (double)pf[wid];
                if (cand > ub) ub = cand;
                x &= x - 1;
            }
        }
    }
    return ub;
}

/* Fast O(1) regret = gap between best and second-best word score in dom[slot]. */
static inline double slot_regret(const Solver *S, int slot) {
    const LenData *ld = &S->len_tables[S->slot_len[slot]];
    const uint64_t *d = S->dom[slot];
    int lo = S->dom_lo[slot];
    int hi = S->dom_hi[slot];
    if (lo > hi) return 0.0;
    uint64_t x = d[lo];
    if (!x) return 0.0;
    int w1 = (lo << 6) + __builtin_ctzll(x);
    x &= x - 1;
    int w2 = -1;
    if (x) {
        w2 = (lo << 6) + __builtin_ctzll(x);
    } else {
        for (int w = lo + 1; w <= hi; w++) {
            if (d[w]) {
                w2 = (w << 6) + __builtin_ctzll(d[w]);
                break;
            }
        }
    }
    if (w2 < 0) return 0.0;
    double s1 = lut_score(S, ld->scores[w1]);
    double s2 = lut_score(S, ld->scores[w2]);
    return (s1 > s2) ? (s1 - s2) : 0.0;
}

/* Side-effect-free read of lmask for dual bound tightening (never mutates undo trail). */
static inline uint32_t peek_lmask(const Solver *S, int slot, int pos, int idx) {
    if (S->lmask_ver[idx] == S->dom_ver[slot]) {
        return S->lmask[idx];
    }
    uint32_t old_mask = S->lmask[idx];
    if ((old_mask & (old_mask - 1u)) == 0u) {
        return old_mask;
    }
    const LenData *ld = &S->len_tables[S->slot_len[slot]];
    const uint64_t *d = S->dom[slot];
    int nw = ld->nw;
    int lo = S->dom_lo[slot];
    int hi = S->dom_hi[slot];
    int cnt = S->dom_cnt[slot];
    uint32_t m = 0;
    if (cnt <= 24) {
        const uint8_t *wc = ld->wchars;
        int L = ld->L;
        for (int w = lo; w <= hi; w++) {
            uint64_t x = d[w];
            while (x) {
                int wid = (w << 6) + __builtin_ctzll(x);
                m |= 1u << wc[(size_t)wid * L + pos];
                x &= x - 1;
            }
        }
    } else {
        const uint64_t *pos_p = ld->pos_bits + (size_t)pos * 26 * nw;
        uint32_t x = old_mask;
        while (x) {
            int ch = __builtin_ctz(x);
            const uint64_t *t = pos_p + (size_t)ch * nw;
            for (int w = lo; w <= hi; w++) {
                if (d[w] & t[w]) {
                    m |= 1u << ch;
                    break;
                }
            }
            x &= x - 1;
        }
    }
    return m;
}

/* Exact best objective in dom[slot] among words with letter `ch` at `pos`. */
static inline double best_score_for_char(const Solver *S, int slot, int pos, int ch) {
    const LenData *ld = &S->len_tables[S->slot_len[slot]];
    const uint64_t *d = S->dom[slot];
    int nw = ld->nw;
    int lo = S->dom_lo[slot];
    int hi = S->dom_hi[slot];
    const uint64_t *t = ld->pos_bits + ((size_t)pos * 26 + ch) * nw;
    double best = -1e30;
    for (int w = lo; w <= hi; w++) {
        uint64_t v = d[w] & t[w];
        if (v) {
            int fw = (w << 6) + __builtin_ctzll(v);
            best = lut_score(S, ld->scores[fw]);
            break;
        }
    }
    if (best < -1e29) return best;
    if (ld->pref_bits && S->pref_obj_weight > 0.0) {
        const uint64_t *pb = ld->pref_bits;
        const int16_t *sc = ld->scores;
        const float *pf = ld->prefer;
        double pw = S->pref_obj_weight;
        for (int w = lo; w <= hi; w++) {
            uint64_t x = d[w] & t[w] & pb[w];
            while (x) {
                int wid = (w << 6) + __builtin_ctzll(x);
                double cand = lut_score(S, sc[wid]) + pw * (double)pf[wid];
                if (cand > best) best = cand;
                x &= x - 1;
            }
        }
    }
    return best;
}

/* Disjoint pairwise crossing-consistent dual upper bound (Larrosa & Schiex / Dr.Fill Soft-AC).
 * 100% admissible: matches vertex-disjoint unassigned crossing slot pairs (i, j) whose top words
 * conflict at the intersection and subtracts (ub_i + ub_j) - max_{ch in M} (best_i(p,ch)+best_j(q,ch)). */
static double dual_bound_tighten(Solver *S, double ub) {
    int n = S->n_slots;
    memset(S->dual_used, 0, (size_t)n);
    double cur_ub = ub;
    double target = S->best_score + 1e-9;

    for (int i = 0; i < n; i++) {
        if (S->assigned[i] || S->dual_used[i] || S->dom_cnt[i] <= 1) continue;
        const LenData *ldi = &S->len_tables[S->slot_len[i]];
        int wi = first_wid(S->dom[i], S->dom_lo[i], S->dom_hi[i]);
        if (wi < 0) { S->dual_prunes++; return -1e30; }
        int i_pref = (ldi->pref_bits && S->pref_obj_weight > 0.0);

        int cs = S->cross_off[i];
        int ce = S->cross_off[i + 1];
        for (int ci = cs; ci < ce; ci++) {
            int j = S->cross_j[ci];
            if (j <= i || S->assigned[j] || S->dual_used[j] || S->dom_cnt[j] <= 1) continue;
            int p = S->cross_p[ci];
            int q = S->cross_q[ci];
            const LenData *ldj = &S->len_tables[S->slot_len[j]];
            int j_pref = (ldj->pref_bits && S->pref_obj_weight > 0.0);

            /* O(1) conflict check: if both top words already agree on the crossing letter, gap == 0 */
            if (!i_pref && !j_pref) {
                int wj = first_wid(S->dom[j], S->dom_lo[j], S->dom_hi[j]);
                if (wj < 0) { S->dual_prunes++; return -1e30; }
                if (ldi->wchars[(size_t)wi * ldi->L + p] == ldj->wchars[(size_t)wj * ldj->L + q]) {
                    continue;
                }
            }

            uint32_t li = peek_lmask(S, i, p, S->cross_idx_ip[ci]);
            uint32_t lj = peek_lmask(S, j, q, S->cross_idx_jq[ci]);
            uint32_t M = li & lj;
            if (!M) {
                S->dual_prunes++;
                return -1e30;
            }
            if (__builtin_popcount(M) > 10) continue;

            double best_pair = -1e30;
            for (uint32_t x = M; x; x &= x - 1) {
                int ch = __builtin_ctz(x);
                double bi = best_score_for_char(S, i, p, ch);
                if (bi < -1e29) continue;
                double bj = best_score_for_char(S, j, q, ch);
                if (bj < -1e29) continue;
                if (bi + bj > best_pair) best_pair = bi + bj;
            }
            if (best_pair < -1e29) {
                S->dual_prunes++;
                return -1e30;
            }
            double sum_ub = S->ub_cache[i] + S->ub_cache[j];
            if (best_pair < sum_ub - 1e-9) {
                cur_ub -= (sum_ub - best_pair);
                S->dual_used[i] = 1;
                S->dual_used[j] = 1;
                if (cur_ub <= target) {
                    S->dual_prunes++;
                    return cur_ub;
                }
                break;
            }
        }
    }
    return cur_ub;
}

static int search(Solver *S, int disc_rem) {
    S->nodes++;
    S->total_nodes++;
    if (S->budget > 0 && S->nodes > S->budget) {
        S->status = 2;
        return 0;
    }
    if ((S->nodes & 255) == 0 && now_sec() > S->deadline) {
        S->status = 3;
        return 0;
    }

    int n = S->n_slots;
    int best = -1;
    double best_v = 1e30;
    int singleton = 0;
    int check_ub = (S->optimize && S->has_bound);
    double ub = S->cur_score;
    double best_slot_ub = 0.0;

    for (int i = 0; i < n; i++) {
        if (S->assigned[i]) continue;
        int cnt = S->dom_cnt[i];
        if (cnt == 0) return 0;
        double sui = 0.0;
        if (check_ub) {
            sui = slot_ub(S, i);
            S->ub_cache[i] = sui;
            ub += sui;
        }
        if (!singleton) {
            if (cnt == 1) {
                best = i;
                best_slot_ub = sui;
                singleton = 1;
                if (!check_ub) break;
            } else {
                double v = (double)cnt / S->weight[i];
                if (check_ub && S->regret_weight > 0.0) {
                    double reg = slot_regret(S, i);
                    if (reg > 0.0) v /= (1.0 + S->regret_weight * reg);
                }
                if (v < best_v) {
                    best_v = v;
                    best = i;
                    best_slot_ub = sui;
                }
            }
        }
    }
    if (best < 0) {
        if (!S->optimize) {
            S->status = 1;
            return 1;
        }
        if (!S->has_bound || S->cur_score > S->best_score + 1e-9) {
            int first_sol = !S->has_best;
            S->has_bound = 1;
            S->has_best = 1;
            S->best_score = S->cur_score;
            memcpy(S->best_chosen, S->chosen, (size_t)n * sizeof(int32_t));
            /* Give B&B breathing room around a newly found incumbent before restarting */
            if (first_sol && S->budget > 0 && S->budget < S->nodes + 25000) {
                S->budget = S->nodes + 25000;
            }
        }
        return 0;
    }
    if (check_ub) {
        if (ub <= S->best_score + 1e-9) {
            return 0; /* Pruned by exact additive upper bound */
        }
        if (S->use_dual_bound && (ub - S->best_score) < 250.0) {
            double dual_ub = dual_bound_tighten(S, ub);
            if (dual_ub <= S->best_score + 1e-9) {
                return 0; /* Pruned by disjoint pairwise crossing dual bound */
            }
        }
    }

    size_t ud_mark = S->ud_len;
    size_t udw_mark = S->udw_len;
    size_t ul_mark = S->ul_len;
    double prev_score = S->cur_score;

    if (singleton) {
        int wid = first_wid(S->dom[best], S->dom_lo[best], S->dom_hi[best]);
        if (S->optimize) S->cur_score = prev_score + slot_obj(S, best, wid);
        int ok = place_and_propagate(S, best, wid);
        if (ok && search(S, disc_rem)) return 1;
        S->cur_score = prev_score;
        S->assigned[best] = 0;
        S->chosen[best] = -1;
        rollback(S, ud_mark, udw_mark, ul_mark);
        return 0;
    }

    /* Extract up to beam*4 candidates (+ up to beam preferred) */
    int L = S->slot_len[best];
    const LenData *ld = &S->len_tables[L];
    const uint64_t *di = S->dom[best];
    int lo = S->dom_lo[best];
    int hi = S->dom_hi[best];
    int limit = S->beam * 4;
    if (limit > 2048) limit = 2048;

    int *cand_ids = S->cand_ids_tmp;
    int n_cands = 0;

    if (ld->pref_bits) {
        int plim = S->beam < 512 ? S->beam : 512;
        for (int w = lo; w <= hi && n_cands < plim; w++) {
            uint64_t x = di[w] & ld->pref_bits[w];
            while (x && n_cands < plim) {
                cand_ids[n_cands++] = (w << 6) + __builtin_ctzll(x);
                x &= x - 1;
            }
        }
    }
    int n_pref = n_cands;
    int extracted = 0;
    int clipped = 0;
    for (int w = lo; w <= hi; w++) {
        uint64_t x = di[w];
        while (x) {
            if (extracted >= limit) { clipped = 1; break; }
            int wid = (w << 6) + __builtin_ctzll(x);
            x &= x - 1;
            extracted++;
            /* Deduplicate against small preferred prefix */
            int dup = 0;
            for (int k = 0; k < n_pref; k++) {
                if (cand_ids[k] == wid) { dup = 1; break; }
            }
            if (!dup) cand_ids[n_cands++] = wid;
        }
        if (clipped) break;
    }
    if (clipped) S->beam_clipped = 1;

    /* Active crossings + stack-allocated letter-count cache */
    int cs = S->cross_off[best];
    int ce = S->cross_off[best + 1];
    int act_p[MAX_LEN], act_j[MAX_LEN], act_q[MAX_LEN];
    int n_act = 0;
    int total_cross = ce - cs;
    for (int ci = cs; ci < ce; ci++) {
        int j = S->cross_j[ci];
        if (!S->assigned[j]) {
            act_p[n_act] = S->cross_p[ci];
            act_j[n_act] = j;
            act_q[n_act] = S->cross_q[ci];
            n_act++;
        }
    }
    double lcache[MAX_LEN][26];
    for (int a = 0; a < n_act; a++) {
        for (int c = 0; c < 26; c++) lcache[a][c] = -2.0;
    }

    double scale = S->look_weight / (double)(total_cross > 0 ? total_cross : 1);
    double noise = S->noise_scale;
    Cand *scored = (Cand *)S->scored_tmp;
    int n_scored = 0;
    const uint8_t *wchars = ld->wchars;
    const int16_t *scores = ld->scores;
    const float *prefer = ld->prefer;
    int partner = (S->pair_partner) ? S->pair_partner[best] : -1;
    int check_partner = (partner >= 0 && !S->assigned[partner]);

    for (int ci = 0; ci < n_cands; ci++) {
        int wid = cand_ids[ci];
        if (check_partner) {
            /* Ensure at least one valid partner word is still alive in dom[partner] */
            const uint64_t *dp = S->dom[partner];
            int plo = S->dom_lo[partner];
            int phi = S->dom_hi[partner];
            int p0 = S->pair_off[best];
            int p1 = S->pair_off[best + 1];
            int alive = 0;
            for (int e = p0; e < p1; e++) {
                if (S->pair_wid_a[e] == wid) {
                    int wb = S->pair_wid_b[e];
                    int wp = wb >> 6;
                    if (wp >= plo && wp <= phi && ((dp[wp] >> (wb & 63)) & 1ULL)) {
                        alive = 1;
                        break;
                    }
                }
            }
            if (!alive) continue;
        }
        const uint8_t *wch = wchars + (size_t)wid * L;
        double look = 0.0;
        int dead = 0;
        for (int a = 0; a < n_act; a++) {
            int ch = wch[act_p[a]];
            double val = lcache[a][ch];
            if (val == -2.0) {
                int j = act_j[a];
                int q = act_q[a];
                const LenData *ldj = &S->len_tables[S->slot_len[j]];
                int nwj = ldj->nw;
                const uint64_t *dj = S->dom[j];
                const uint64_t *tj = ldj->pos_bits + ((size_t)q * 26 + ch) * nwj;
                int jlo = S->dom_lo[j];
                int jhi = S->dom_hi[j];
                int cnt = 0;
                for (int w = jlo; w <= jhi; w++) {
                    cnt += __builtin_popcountll(dj[w] & tj[w]);
                }
                val = (cnt == 0) ? -1.0 : log((double)(cnt + 1));
                lcache[a][ch] = val;
            }
            if (val < 0.0) { dead = 1; break; }
            look += val;
        }
        if (dead) continue;
        double qv = lut_score(S, scores[wid]) * 0.1 + look * scale;
        if (noise > 0.0) qv += rng_next_double(S) * noise;
        if (prefer) qv += (double)prefer[wid];
        scored[n_scored].score = qv;
        scored[n_scored].wid = wid;
        n_scored++;
    }

    if (n_scored == 0) {
        S->fails[best]++;
        return 0;
    }
    qsort(scored, (size_t)n_scored, sizeof(Cand), cmp_cand_desc);
    int take = n_scored;
    if (take > S->beam) {
        take = S->beam;
        S->beam_clipped = 1;
    }
    if (take > 512) take = 512;
    /* Copy only the selected `take` word IDs to a tiny stack buffer before recursing,
     * since S->scored_tmp is reused by child frames! */
    int top_wids[512];
    for (int k = 0; k < take; k++) top_wids[k] = scored[k].wid;

    double ub_rest = check_ub ? (ub - best_slot_ub) : 0.0;
    int ub_rest_ready = check_ub;

    for (int k = 0; k < take; k++) {
        int next_disc = disc_rem;
        if (k >= 1 && disc_rem >= 0) {
            if (disc_rem == 0) {
                S->lds_clipped = 1;
                break;
            }
            next_disc = disc_rem - 1;
        }
        int wid = top_wids[k];
        if (S->optimize) {
            double obj_k = slot_obj(S, best, wid);
            if (S->has_bound) {
                if (!ub_rest_ready) {
                    /* Compute exact upper bound of all unassigned slots except `best` once */
                    ub_rest = prev_score;
                    for (int i = 0; i < n; i++) {
                        if (i != best && !S->assigned[i]) ub_rest += slot_ub(S, i);
                    }
                    ub_rest_ready = 1;
                }
                if (ub_rest + obj_k <= S->best_score + 1e-9) {
                    continue; /* Exact candidate-level B&B prune */
                }
            }
            S->cur_score = prev_score + obj_k;
        }
        int ok = place_and_propagate(S, best, wid);
        if (ok && search(S, next_disc)) return 1;
        S->cur_score = prev_score;
        S->assigned[best] = 0;
        S->chosen[best] = -1;
        rollback(S, ud_mark, udw_mark, ul_mark);
        if (S->status >= 2) return 0;
    }
    return 0;
}

/* Entry point called from Python via ctypes.
 *
 * Returns:
 *   1 = solved (out_chosen filled with wid for unassigned slots)
 *   0 = unfillable / exhausted
 *  -1 = timeout
 *  -2 = initial AC failed (out_chosen[i] = -2 for wiped-out slots)
 */
int fast_fill_c(
    int n_slots,
    int total_pos,
    int allow_dupes,
    int do_propagate,
    int init_beam,
    int budget0,
    double time_limit,
    uint64_t seed,
    int optimize,
    double look_weight,
    double noise_scale,
    double pref_obj_weight,
    double init_lower_bound,
    double concave_alpha,
    double concave_pivot,
    int use_dual_bound,
    double regret_weight,
    int lds_mode,
    const int *slot_len,
    const int *slot_off,
    const uint8_t *init_assigned,
    const uint64_t *init_dom_flat,
    const size_t *init_dom_off,
    const LenData *len_tables,
    const int *cross_off,
    const int *cross_p,
    const int *cross_j,
    const int *cross_q,
    const int *cross_idx_ip,
    const int *cross_idx_jq,
    const int *sbl_off,
    const int *sbl_slots,
    int n_groups,
    const int *grp_off,
    const int *grp_len,
    const int *grp_wid,
    const int32_t *const *word_group,
    const int *pair_partner,
    const int *pair_off,
    const int *pair_wid_a,
    const int *pair_wid_b,
    int32_t *out_chosen,
    double *inout_weight,
    int32_t *out_fails,
    int *out_restarts,
    int *out_nodes,
    int *out_proved_opt,
    int *out_dual_prunes
) {
    Solver S;
    memset(&S, 0, sizeof(S));
    S.n_slots = n_slots;
    S.total_pos = total_pos;
    S.allow_dupes = allow_dupes;
    S.do_propagate = do_propagate;
    S.beam = init_beam;
    S.optimize = optimize;
    S.look_weight = look_weight;
    S.noise_scale = noise_scale;
    S.pref_obj_weight = pref_obj_weight;
    S.use_dual_bound = use_dual_bound;
    S.regret_weight = regret_weight;
    S.lds_mode = lds_mode;
    for (int s = 0; s < 128; s++) {
        double v = (double)s;
        if (concave_alpha > 0.0 && v < concave_pivot) {
            double diff = concave_pivot - v;
            v -= concave_alpha * diff * diff;
        }
        S.score_lut[s] = v;
    }
    if (optimize && init_lower_bound > -1e29) {
        S.has_bound = 1;
        S.best_score = init_lower_bound;
    }
    S.slot_len = slot_len;
    S.slot_off = slot_off;
    S.len_tables = len_tables;
    S.cross_off = cross_off;
    S.cross_p = cross_p;
    S.cross_j = cross_j;
    S.cross_q = cross_q;
    S.cross_idx_ip = cross_idx_ip;
    S.cross_idx_jq = cross_idx_jq;
    S.sbl_off = sbl_off;
    S.sbl_slots = sbl_slots;
    S.n_groups = n_groups;
    S.grp_off = grp_off;
    S.grp_len = grp_len;
    S.grp_wid = grp_wid;
    S.word_group = word_group;
    S.pair_partner = pair_partner;
    S.pair_off = pair_off;
    S.pair_wid_a = pair_wid_a;
    S.pair_wid_b = pair_wid_b;
    S.weight = inout_weight;
    S.fails = out_fails;
    S.chosen = out_chosen;
    S.rng_state = seed ? seed : 0x123456789abcdef0ULL;

    int max_nw = 1;
    for (int i = 0; i < n_slots; i++) {
        int nw = len_tables[slot_len[i]].nw;
        if (nw > max_nw) max_nw = nw;
    }

    size_t total_nw = init_dom_off[n_slots];
    uint64_t *dom_buf = (uint64_t *)malloc((total_nw ? total_nw : 1) * sizeof(uint64_t));
    uint64_t *base_dom_buf = (uint64_t *)malloc((total_nw ? total_nw : 1) * sizeof(uint64_t));
    S.dom = (uint64_t **)malloc((size_t)n_slots * sizeof(uint64_t *));
    S.dom_cnt = (int *)malloc((size_t)n_slots * sizeof(int));
    int *base_dom_cnt = (int *)malloc((size_t)n_slots * sizeof(int));
    S.dom_lo = (int *)malloc((size_t)n_slots * sizeof(int));
    int *base_dom_lo = (int *)malloc((size_t)n_slots * sizeof(int));
    S.dom_hi = (int *)malloc((size_t)n_slots * sizeof(int));
    int *base_dom_hi = (int *)malloc((size_t)n_slots * sizeof(int));
    S.dom_ver = (uint32_t *)calloc((size_t)n_slots, sizeof(uint32_t));
    uint32_t *base_dom_ver = (uint32_t *)malloc((size_t)n_slots * sizeof(uint32_t));
    S.assigned = (uint8_t *)malloc((size_t)n_slots);
    S.dual_used = (uint8_t *)malloc((size_t)(n_slots ? n_slots : 1));
    S.ub_cache = (double *)malloc((size_t)(n_slots ? n_slots : 1) * sizeof(double));
    S.lmask = (uint32_t *)malloc((size_t)(total_pos ? total_pos : 1) * sizeof(uint32_t));
    uint32_t *base_lmask = (uint32_t *)malloc((size_t)(total_pos ? total_pos : 1) * sizeof(uint32_t));
    S.lmask_ver = (uint32_t *)malloc((size_t)(total_pos ? total_pos : 1) * sizeof(uint32_t));
    uint32_t *base_lmask_ver = (uint32_t *)malloc((size_t)(total_pos ? total_pos : 1) * sizeof(uint32_t));
    S.queue = (int *)malloc((size_t)(n_slots + 1) * sizeof(int));
    S.inq = (uint8_t *)calloc((size_t)n_slots, 1);
    S.cand_ids_tmp = (int *)malloc(2560 * sizeof(int));
    S.scored_tmp = malloc(2560 * sizeof(Cand));
    S.pair_tmp = pair_partner ? (uint64_t *)malloc((size_t)max_nw * sizeof(uint64_t)) : NULL;
    S.best_chosen = optimize ? (int32_t *)malloc((size_t)n_slots * sizeof(int32_t)) : NULL;

    if (out_proved_opt) *out_proved_opt = 0;
    if (out_dual_prunes) *out_dual_prunes = 0;

    memcpy(dom_buf, init_dom_flat, total_nw * sizeof(uint64_t));
    memcpy(S.assigned, init_assigned, (size_t)n_slots);
    for (int i = 0; i < n_slots; i++) {
        S.dom[i] = dom_buf + init_dom_off[i];
        S.chosen[i] = -1;
        S.dom_ver[i] = 1;
        int nw = len_tables[slot_len[i]].nw;
        int cnt = 0;
        int lo = nw, hi = -1;
        if (!S.assigned[i]) {
            for (int w = 0; w < nw; w++) {
                uint64_t v = S.dom[i][w];
                if (v) {
                    if (lo > w) lo = w;
                    hi = w;
                    cnt += __builtin_popcountll(v);
                }
            }
        }
        S.dom_cnt[i] = cnt;
        S.dom_lo[i] = (cnt > 0) ? lo : 0;
        S.dom_hi[i] = (cnt > 0) ? hi : -1;
    }
    for (int idx = 0; idx < total_pos; idx++) {
        S.lmask[idx] = ALL26;
        S.lmask_ver[idx] = 0;
    }

    int ret = 0;
    /* Restrict paired slots to valid pair-member words before initial AC-3 */
    if (S.pair_partner) {
        int pair_wipe = 0;
        for (int i = 0; i < n_slots; i++) {
            int k = S.pair_partner[i];
            if (k < 0 || S.assigned[i]) continue;
            int nw = len_tables[slot_len[i]].nw;
            memset(S.pair_tmp, 0, (size_t)nw * sizeof(uint64_t));
            int p0 = S.pair_off[i];
            int p1 = S.pair_off[i + 1];
            for (int e = p0; e < p1; e++) {
                int wa = S.pair_wid_a[e];
                S.pair_tmp[wa >> 6] |= 1ULL << (wa & 63);
            }
            int ncnt = 0;
            int nlo = nw, nhi = -1;
            for (int w = 0; w < nw; w++) {
                uint64_t v = S.dom[i][w] & S.pair_tmp[w];
                S.dom[i][w] = v;
                if (v) {
                    if (nlo > w) nlo = w;
                    nhi = w;
                    ncnt += __builtin_popcountll(v);
                }
            }
            S.dom_cnt[i] = ncnt;
            S.dom_lo[i] = (ncnt > 0) ? nlo : 0;
            S.dom_hi[i] = (ncnt > 0) ? nhi : -1;
            S.dom_ver[i]++;
            if (ncnt == 0) {
                out_chosen[i] = -2;
                pair_wipe = 1;
            }
        }
        if (pair_wipe) {
            ret = -2;
            goto cleanup;
        }
    }

    /* Initial arc consistency */
    if (do_propagate) {
        int q_len = 0;
        for (int i = 0; i < n_slots; i++) {
            if (!S.assigned[i]) {
                S.queue[q_len++] = i;
                S.inq[i] = 1;
            }
        }
        if (!propagate(&S, q_len, 5000, 0)) {
            for (int i = 0; i < n_slots; i++) {
                if (!S.assigned[i] && S.dom_cnt[i] == 0) out_chosen[i] = -2;
            }
            ret = -2;
            goto cleanup;
        }
    }

    /* Snapshot post-AC state */
    memcpy(base_dom_buf, dom_buf, total_nw * sizeof(uint64_t));
    memcpy(base_dom_cnt, S.dom_cnt, (size_t)n_slots * sizeof(int));
    memcpy(base_dom_lo, S.dom_lo, (size_t)n_slots * sizeof(int));
    memcpy(base_dom_hi, S.dom_hi, (size_t)n_slots * sizeof(int));
    memcpy(base_dom_ver, S.dom_ver, (size_t)n_slots * sizeof(uint32_t));
    memcpy(base_lmask, S.lmask, (size_t)total_pos * sizeof(uint32_t));
    memcpy(base_lmask_ver, S.lmask_ver, (size_t)total_pos * sizeof(uint32_t));

    S.deadline = now_sec() + time_limit;
    S.budget = budget0;
    int restarts = 0;
    static const int lds_sched[] = {0, 1, 2, 3, 4, 6, 8, 12, -1};
    int lds_idx = (optimize && lds_mode) ? 0 : 8;

    for (;;) {
        memcpy(dom_buf, base_dom_buf, total_nw * sizeof(uint64_t));
        memcpy(S.dom_cnt, base_dom_cnt, (size_t)n_slots * sizeof(int));
        memcpy(S.dom_lo, base_dom_lo, (size_t)n_slots * sizeof(int));
        memcpy(S.dom_hi, base_dom_hi, (size_t)n_slots * sizeof(int));
        memcpy(S.dom_ver, base_dom_ver, (size_t)n_slots * sizeof(uint32_t));
        memcpy(S.assigned, init_assigned, (size_t)n_slots);
        memcpy(S.lmask, base_lmask, (size_t)total_pos * sizeof(uint32_t));
        memcpy(S.lmask_ver, base_lmask_ver, (size_t)total_pos * sizeof(uint32_t));
        for (int i = 0; i < n_slots; i++) S.chosen[i] = -1;
        S.ud_len = 0;
        S.udw_len = 0;
        S.ul_len = 0;
        S.nodes = 0;
        S.cur_score = 0.0;
        S.beam_clipped = 0;
        S.lds_clipped = 0;
        S.status = 0;

        int disc_lim = lds_sched[lds_idx];
        int solved = search(&S, disc_lim);
        if (!optimize && (solved || S.status == 1)) {
            ret = 1;
            break;
        }
        if (S.status == 3) {
            if (optimize && S.has_best) {
                memcpy(out_chosen, S.best_chosen, (size_t)n_slots * sizeof(int32_t));
                ret = 1;
            } else {
                ret = -1;
            }
            break;
        }
        if (S.status == 2) {
            restarts++;
            if (S.budget > 0) {
                double nb = (double)S.budget * 1.5;
                S.budget = (nb > 1e9) ? 1000000000 : (int)nb;
            }
            if (now_sec() > S.deadline) {
                if (optimize && S.has_best) {
                    memcpy(out_chosen, S.best_chosen, (size_t)n_slots * sizeof(int32_t));
                    ret = 1;
                } else {
                    ret = -1;
                }
                break;
            }
            continue;
        }
        /* status == 0: current search wave finished */
        if (S.lds_clipped && disc_lim >= 0) {
            lds_idx++;
            restarts++;
            if (now_sec() > S.deadline) {
                if (optimize && S.has_best) {
                    memcpy(out_chosen, S.best_chosen, (size_t)n_slots * sizeof(int32_t));
                    ret = 1;
                } else {
                    ret = -1;
                }
                break;
            }
            continue;
        }
        if (!S.beam_clipped || S.beam >= 400) {
            if (optimize && S.has_best) {
                memcpy(out_chosen, S.best_chosen, (size_t)n_slots * sizeof(int32_t));
                if (out_proved_opt) *out_proved_opt = (!S.beam_clipped && !S.lds_clipped) ? 1 : 0;
                ret = 1;
            } else {
                if (out_proved_opt && optimize && S.has_bound && !S.beam_clipped && !S.lds_clipped) *out_proved_opt = 1;
                ret = 0;
            }
            break;
        }
        S.beam *= 2;
        if (optimize && lds_mode) lds_idx = 0;
        restarts++;
        if (now_sec() > S.deadline) {
            if (optimize && S.has_best) {
                memcpy(out_chosen, S.best_chosen, (size_t)n_slots * sizeof(int32_t));
                ret = 1;
            } else {
                ret = -1;
            }
            break;
        }
    }

    *out_restarts = restarts;
    *out_nodes = optimize ? S.total_nodes : S.nodes;
    if (out_dual_prunes) *out_dual_prunes = S.dual_prunes;

cleanup:
    free(S.ud);
    free(S.ud_words);
    free(S.ul);
    free(S.pair_tmp);
    free(S.best_chosen);
    free(dom_buf);
    free(base_dom_buf);
    free(S.dom);
    free(S.dom_cnt);
    free(base_dom_cnt);
    free(S.dom_lo);
    free(base_dom_lo);
    free(S.dom_hi);
    free(base_dom_hi);
    free(S.dom_ver);
    free(base_dom_ver);
    free(S.assigned);
    free(S.dual_used);
    free(S.ub_cache);
    free(S.lmask);
    free(base_lmask);
    free(S.lmask_ver);
    free(base_lmask_ver);
    free(S.queue);
    free(S.inq);
    free(S.cand_ids_tmp);
    free(S.scored_tmp);
    return ret;
}
