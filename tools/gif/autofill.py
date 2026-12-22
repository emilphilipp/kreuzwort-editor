"""docs/media/autofill.gif: replays a real run of the pure Python solver (the C version works the same way)."""

import sys
import time

from playwright.sync_api import sync_playwright
from stage import HERE, Stage

from xw.fill import Filler
from xw.grid import Grid
from xw.puzzle import load_template
from xw.wordlist import WordList


class Traced(Filler):
    """Records every placement and every step back."""

    def record(self, kind, i, word=None, cands=(), before=0):
        done = {}
        for k, w in enumerate(self.chosen):
            if w:
                done.update(zip(self.slots[k].cells, w))
        masks, empty = {}, []
        for k, s in enumerate(self.slots):
            if self.assigned[k]:
                continue
            if not self.dom[k]:
                empty = s.cells
            for q, cell in enumerate(s.cells):
                m = sum(1 << ch for ch in range(26) if self.dom[k] & self._pos_of[k][q][ch])
                masks[cell] = masks.get(cell, (1 << 26) - 1) & m
        cells = [["#" if ch == "#" else
                  {"set": True, "ch": done[r, c]} if (r, c) in done else
                  {"n": (m := masks.get((r, c), 0)).bit_count(), "ch": chr(64 + m.bit_length()) if m else ""}
                  for c, ch in enumerate(row)] for r, row in enumerate(self.grid.rows())]
        self.trace.append({"kind": kind, "cells": cells, "slot": self.slots[i].key, "hl": [list(c) for c in self.slots[i].cells],
                           "empty": [list(c) for c in empty], "word": word, "cands": list(cands), "before": before,
                           "p": sum(w is not None for w in self.chosen), "u": self.undone})

    def _place(self, i, wid, word):
        before = self.dom[i].bit_count()
        cands, m = [], self.dom[i]
        while m and len(cands) < 5:
            low = m & -m
            cands.append(self._ws_of[i][low.bit_length() - 1])
            m ^= low
        if word not in cands:
            cands = [*cands[:4], word]
        self.record("pick", i, None, cands, before)
        ok, info = super()._place(i, wid, word)
        self.record("place" if ok else "dead", i, word, cands, before)
        return ok, info

    def _undo(self, info):
        super()._undo(info)
        self.undone += 1
        self.record("undo", info[0])


def run(seed):
    f = Traced(wl, grid, min_score=30, seed=seed, time_limit=60)
    f.undone, f.trace = 0, []
    f._init_domains()
    f._propagate(list(range(f.n)), [])
    f.record("start", 0)
    return f if f._search(1e18, 400) else None


def pick_seed():
    """A run that takes a few wrong turns, but not too many, and uses good words."""
    best = None
    for seed in range(300):
        try:
            f = run(seed)
        except Exception:
            continue
        if f and 2 <= f.undone <= 7:
            q = sum(wl.score(w) for w in f.chosen) / f.n
            if best is None or q > best[0]:
                best = (q, seed)
    return best[1]


wl = WordList.load()
grid = Grid.parse(load_template("11x11_offen_1"))
seed = int(sys.argv[2]) if len(sys.argv) > 2 else pick_seed()
f = run(seed)
T = f.trace
times = []
for k in range(20):
    t0 = time.perf_counter()
    assert Filler(wl, grid, min_score=30, seed=k, time_limit=60).fill()[0]
    times.append(1000 * (time.perf_counter() - t0))
ms = sorted(times[1:])[9]   # median, without the first run that builds the tables
print(f"C solver: median {ms:.1f} ms, max {max(times[1:]):.1f} ms")
print("seed", seed, "words", f.chosen, "undone", f.undone)

with sync_playwright() as p:
    b = p.chromium.launch(channel="chrome")
    app = b.new_page(viewport={"width": 1116, "height": 612})
    app.goto((HERE / "autofill.html").as_uri())
    s = Stage(b, app, 6)

    def show(e, sec, hl=True, cnt="", lst=(), bad=()):
        app.evaluate("s => show(s)", {"cells": e["cells"], "hl": e["hl"] if hl else [], "bad": list(bad), "slot": e["slot"] if hl else "",
                                      "cnt": cnt, "list": lst, "p": f"{e['p']}/{f.n}", "u": e["u"]})
        s.snap(sec)

    s.caption("Welche Buchstaben gehen überhaupt?", "Jede Zahl zeigt, wie viele Buchstaben an dieser Stelle noch möglich sind.")
    show(T[0], 3.6, hl=False)
    placed = 0
    explained_dead = False
    phase = 1
    for e in T[1:]:
        many = f"{e['before']:,} passende Wörter".replace(",", ".") if e["before"] != 1 else "nur noch 1 passendes Wort"
        lst = [[w, wl.score(w), "on" if w == e["word"] and e["kind"] != "dead" else "x" if w == e["word"] else ""] for w in e["cands"]]
        slow = placed < 2
        if e["kind"] == "pick":
            if phase == 1:
                phase = 2
                s.caption("Das schwierigste Wort zuerst", "Der Solver nimmt den Platz, für den es die wenigsten Wörter gibt.")
            show(e, 3.0 if placed == 0 else 1.2 if slow else 0.14, cnt=many, lst=lst)
        elif e["kind"] == "place":
            if phase == 3 and explained_dead and e["p"] >= 10:
                phase = 4
                s.caption("Weiter, bis alles passt", "Graue Buchstaben sind schon erzwungen, bevor das Wort überhaupt gesetzt ist.")
            if phase == 2:
                phase = 3
                s.caption("Einsetzen und Folgen durchrechnen", "Es zählen ein guter Score und genug Spielraum für die Kreuzungen. Orange heißt: Hier wird es eng.")
            placed += 1
            show(e, 3.2 if placed == 1 else 1.4 if slow else 0.3, cnt=many, lst=lst)
        elif e["kind"] == "dead":
            if not explained_dead:
                s.caption("Sackgasse? Sofort zurück", "Bleibt irgendwo kein Wort mehr übrig (rot), nimmt er das letzte zurück.")
            show(e, 0.6 if explained_dead else 3.0, cnt=many, lst=lst, bad=e["empty"])
            explained_dead = True
        else:
            show(e, 0.35)
    final = [w for w in f.chosen]
    last = dict(T[-1])
    s.caption("Fertig gefüllt", f"{f.n} Wörter, Ø Score {sum(map(wl.score, final)) / f.n:.0f}. In echt dauert das {ms:.0f} Millisekunden, hier in Zeitlupe.")
    show(last, 4.5, hl=False)
    s.save(sys.argv[1])
    b.close()
