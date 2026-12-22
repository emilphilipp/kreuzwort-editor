"""Local web editor:  uv run xw serve  ->  http://localhost:8765"""

from __future__ import annotations

import json
import re
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import export as xexport
from . import puzzle as pz
from .fill import Filler, candidates, cell_options
from .forms import awkward
from .grid import EMPTY, Grid
from .normalize import to_entry
from .template import anneal, generate, place_theme_words
from .wordlist import DATA, WordList, infer_themes

STATIC = Path(__file__).resolve().parent / "static"
MY_WORDS = DATA / "custom" / "my_words.txt"
MY_BLOCKLIST = DATA / "my_blocklist.txt"
MAX_BODY = 10_000_000

_wls: dict[tuple[tuple[str, ...], str | None], WordList] = {}
_lock = threading.Lock()


def _resolve_themes(puzzle_name: str | None) -> tuple[str, ...]:
    if puzzle_name:
        try:
            p = pz.path_for(puzzle_name)
            if p.exists():
                raw = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(raw.get("themes"), list):
                    return tuple(str(t) for t in raw["themes"])
        except Exception:
            pass
    return infer_themes(puzzle_name)


def wl(puzzle_name: str | None = None) -> WordList:
    themes = _resolve_themes(puzzle_name)
    key = (themes, puzzle_name or None)
    with _lock:
        w = _wls.get(key)
        if w is None:
            w = WordList.load(themes=themes, puzzle_name=puzzle_name or None)
            _wls[key] = w
        return w


def reload_wl(puzzle_name: str | None = None):
    with _lock:
        _wls.clear()
    return wl(puzzle_name)


# ---------------- grid analysis / filling ----------------

# The solver talks English (CLI, logs), the editor German.
_GERMAN = [
    (r"filled(?: \([^)]*\))? after (\d+) restart\(s\), (\d+) nodes", r"Gefüllt nach \2 Suchschritten"),
    (r"No word fits slot\(s\): (.*)", r"Kein Wort passt in: \1"),
    (r"Unfillable as is: crossing constraints leave no word for ([^.]*)\..*", r"So nicht füllbar, die Kreuzungen lassen kein Wort übrig (\1). "
     "Schwarze Felder in der Nähe ändern, Min-Score senken oder Wörter ergänzen."),
    (r"No fill found \(search exhausted\)\..*?letters\.", "Keine Füllung gefunden. Min-Score senken, schwarze Felder ändern oder andere Themenwörter wählen."),
    (r"Gave up after (\d+)s \((\d+) restarts\)\.", r"Nach \1 s abgebrochen (\2 Neustarts)."),
]


def german(msg: str) -> str:
    for pattern, text in _GERMAN:
        msg = re.sub(pattern, text, msg)
    return msg.replace(" ().", ".").replace(" ()", "")


def analyze(body):
    g = Grid.parse(body["rows"])
    w = wl(body.get("puzzle"))
    ms = int(body.get("min_score", 30))
    checks = g.check(themeless=bool(body.get("themeless")), symmetry=body.get("symmetry", "rotational"))
    opts = cell_options(w, g, ms)
    slots, scores = [], []
    for s in g.slots:
        pat = g.slot_pattern(s)
        complete = EMPTY not in pat
        sc = w.words.get(pat, (None,))[0] if complete else None
        if complete:
            scores.append((sc if sc is not None else 0, pat, s.key))
        slots.append({"key": s.key, "pattern": pat, "complete": complete, "score": sc,
                      "display": w.display(pat) if complete else None})
    done = {p for _, p, _ in scores}
    clashes = sorted({" / ".join(sorted(done & grp)) for p in done if len(done & (grp := w.group_of.get(p, frozenset()))) > 1})
    for c in clashes:
        checks.append({"level": "warning", "rule": "groups",
                       "msg": f"Gleichbedeutende Wörter im selben Rätsel: {c} (data/gruppen.txt)."})
    awk_hits = []
    for _, pat, key in scores:
        reason = awkward(pat, w.display(pat))
        if reason:
            awk_hits.append(f"{key} {w.display(pat)} ({reason})")
    if awk_hits:
        shown = ", ".join(awk_hits[:8]) + (" …" if len(awk_hits) > 8 else "")
        checks.append({"level": "warning", "rule": "forms",
                       "msg": f"{len(awk_hits)} gebeugte/sperrige Wortform(en): {shown}."})
    # Flag closely related inflections sharing the same stem (e.g. REDE / REDET, TAG / TAGE)
    done_list = sorted(done)
    stem_dups = []
    for i, a in enumerate(done_list):
        if len(a) < 4:
            continue
        for b in done_list[i + 1:]:
            if not b.startswith(a):
                break
            if b[len(a):] in ("E", "N", "EN", "T", "ET", "TE", "TEN", "S", "ES", "ER", "ERN", "ST"):
                stem_dups.append(f"{w.display(a)} / {w.display(b)}")
    if stem_dups:
        checks.append({"level": "warning", "rule": "stem-dupes",
                       "msg": f"Verwandte Wortformen im selben Rätsel: {', '.join(stem_dups[:6])}."})
    stats = {"complete": len(scores), "total": len(g.slots)}
    if scores:
        stats.update({
            "avg_score": round(sum(s for s, _, _ in scores) / len(scores), 1),
            "weakest": sorted(scores)[:10],
            "not_in_list": [(p, k) for s, p, k in scores if w.words.get(p) is None],
        })
    return {"checks": checks, "options": opts, "slots": slots, "stats": stats}


def api_candidates(body):
    g = Grid.parse(body["rows"])
    w = wl(body.get("puzzle"))
    r, c, d = int(body["row"]), int(body["col"]), body["dir"]
    for i, s in enumerate(g.slots):
        if s.direction == d and (r, c) in s.cells:
            return {"key": s.key, "pattern": g.slot_pattern(s),
                    "items": candidates(w, g, i, int(body.get("min_score", 0)), limit=300)}
    return {"key": None, "items": []}


def _fill_quality(w: WordList, g: Grid, locked_slots: set[int]) -> tuple[int, int, float]:
    """Lower is better: (hard awkward forms, weak entries <45, negative avg score)."""
    awk = 0
    weak = 0
    tot = 0
    n = 0
    for i, s in enumerate(g.slots):
        if i in locked_slots:
            continue
        pat = g.slot_pattern(s)
        sc = w.score(pat)
        tot += sc
        n += 1
        if sc < 45:
            weak += 1
        if awkward(pat, w.display(pat)):
            awk += 1
    return (awk, weak, -(tot / max(1, n)))


def api_fill(body):
    """Autofill. Uses the fast C99 solver when available; when fills are fast,
    samples multiple seeds within a ~1s budget and returns up to 5 distinct best
    variants so the UI can switch between them."""
    g = Grid.parse(body["rows"])
    w = wl(body.get("puzzle"))
    ms = int(body.get("min_score", 30))
    total = float(body.get("time_limit", 15))
    base_seed = body.get("seed")
    locked_slots = {i for i, s in enumerate(g.slots) if EMPTY not in g.slot_pattern(s)}
    plan = [(ms, total)] if ms <= 15 or not body.get("relax", True) else [(ms, total * 0.6), (ms - 10, total * 0.4)]
    msgs = []
    for score, secs in plan:
        t0 = time.perf_counter()
        f = Filler(w, g, min_score=score, seed=base_seed, time_limit=secs)
        res, msg = f.fill()
        if res is not None:
            seen_grids: set[tuple[str, ...]] = {tuple(res.rows())}
            pool = [(_fill_quality(w, res, locked_slots), res.rows(), msg)]
            trials = 1
            elapsed = time.perf_counter() - t0
            budget_end = time.perf_counter() + min(0.8, max(0.0, secs - elapsed))
            while trials < 16 and time.perf_counter() < budget_end:
                rem = budget_end - time.perf_counter()
                if rem < 0.03:
                    break
                s_try = None if base_seed is None else int(base_seed) + trials * 9973
                f2 = Filler(w, g, min_score=score, seed=s_try, time_limit=rem)
                r2, m2 = f2.fill()
                if r2 is None:
                    break
                trials += 1
                key = tuple(r2.rows())
                if key not in seen_grids:
                    seen_grids.add(key)
                    pool.append((_fill_quality(w, r2, locked_slots), r2.rows(), m2))
            pool.sort(key=lambda x: x[0])
            top = pool[:5]
            best_q, best_rows, best_msg = top[0]
            variants = [
                {"rows": rows, "avg": round(-q[2], 1), "weak": q[1], "awk": q[0], "msg": m}
                for q, rows, m in top
            ]
            note = "" if score == ms else f" Mit Min-Score {score} statt {ms}."
            extra = f" (beste aus {trials} Füllungen, Ø {-best_q[2]:.1f})" if trials > 1 else ""
            return {
                "ok": True, "rows": best_rows, "variants": variants,
                "msg": german(best_msg) + extra + "." + note, "min_score": score,
            }
        msgs.append(f"Min-Score {score}: {german(msg)}")
        if msg.startswith("No word fits"):
            break
    return {"ok": False, "rows": None, "variants": [], "msg": " | ".join(msgs)}


def api_replace_word(body):
    """Locally replace the selected word (optionally blocking it first).

    Clears only the target slot (ring 0) and widens by crossing slots (rings 1..2)
    while preserving locked squares and the rest of the grid.
    """
    g = Grid.parse(body["rows"])
    r, c, d = int(body["row"]), int(body["col"]), body["dir"]
    target = g.slot_at(r, c, d)
    if target is None:
        return {"ok": False, "msg": "Kein Wort ausgewählt."}
    old_word = g.slot_pattern(target)
    if body.get("block") and EMPTY not in old_word:
        with open(MY_BLOCKLIST, "a", encoding="utf-8") as f:
            f.write(old_word + "\n")
        reload_wl(body.get("puzzle"))
    w = wl(body.get("puzzle"))
    ms = int(body.get("min_score", 30))
    locked_cells = {tuple(map(int, k.split(","))) for k in body.get("locked", []) if "," in k}
    # Build a temporary WordList excluding old_word so we always get a genuinely different word
    if EMPTY not in old_word and old_word in w.words:
        w_sub = WordList({k: v for k, v in w.words.items() if k != old_word})
        w_sub.group_of = w.group_of
    else:
        w_sub = w

    clear = set(target.cells) - locked_cells
    if not clear:
        return {"ok": False, "msg": "Alle Felder dieses Wortes sind gesperrt — erst entsperren."}

    base_seed = int(body.get("seed") or int(time.time() * 1000) % 1000000)
    for ring in range(3):
        rows = [list(row) for row in g.rows()]
        for cr, cc in clear:
            rows[cr][cc] = EMPTY
        gb = Grid.parse(["".join(row) for row in rows])
        locked_slots = {i for i, s in enumerate(gb.slots) if EMPTY not in gb.slot_pattern(s)}
        seen_grids: set[tuple[str, ...]] = set()
        pool = []
        t0 = time.perf_counter()
        for trial in range(12):
            if time.perf_counter() - t0 > 0.6 and pool:
                break
            f = Filler(w_sub, gb, min_score=ms, seed=base_seed + trial * 7919 + ring * 31, time_limit=0.2)
            res, msg = f.fill()
            if res is None:
                if msg.startswith(("Unfillable", "No word", "No fill found")):
                    break
                continue
            key = tuple(res.rows())
            if key not in seen_grids:
                seen_grids.add(key)
                pool.append((_fill_quality(w, res, locked_slots), res.rows(), msg))
        if pool:
            pool.sort(key=lambda x: x[0])
            top = pool[:5]
            variants = [
                {"rows": rws, "avg": round(-q[2], 1), "weak": q[1], "awk": q[0], "msg": m}
                for q, rws, m in top
            ]
            new_w = Grid.parse(top[0][1]).slot_pattern(target)
            blocked_note = f" ({old_word} gesperrt)" if body.get("block") else ""
            return {
                "ok": True,
                "rows": top[0][1],
                "variants": variants,
                "msg": f"{old_word} → {new_w}{blocked_note} (Ring {ring}, {len(clear)} Felder).",
            }
        # Widen by crossing slots (shorter slots first on ring 0->1, wider on ring 1->2)
        max_l = 6 if ring == 0 else 9
        clear |= {cell for s in g.slots if (set(s.cells) & clear) and len(s.cells) <= max_l for cell in s.cells} - locked_cells

    return {"ok": False, "msg": f"Konnte {old_word} lokal nicht ersetzen (Min-Score {ms}). Min-Score senken oder Nachbarwörter entsperren."}


def api_puzzles_info():
    """Return puzzle metadata list sorted by most recently updated."""
    items = []
    for name in pz.list_puzzles():
        try:
            p = pz.load(name)
            rows = p.get("rows") or []
            h = len(rows)
            w_len = len(rows[0]) if rows else 0
            g = Grid.parse(rows) if rows else None
            total = len(g.slots) if g else 0
            clues_done = sum(1 for c in (p.get("clues") or {}).values() if (c or {}).get("text", "").strip())
            items.append({
                "name": name,
                "title": p.get("title") or "",
                "size": f"{h}×{w_len}" if h else "",
                "total": total,
                "clues_done": clues_done,
                "updated": p.get("updated") or "",
            })
        except Exception:
            items.append({"name": name, "title": "", "size": "", "total": 0, "clues_done": 0, "updated": ""})
    items.sort(key=lambda x: (x["updated"], x["name"]), reverse=True)
    return items


# ---------------- theme planning & templates ----------------

def api_theme_plan(body):
    """Check theme entries: grid form, length, symmetric pairing; propose placement."""
    size = int(body.get("size", 15))
    items = []
    for t in body.get("theme", []):
        e = to_entry(t.get("text", ""))
        items.append({"text": t.get("text", ""), "entry": e, "len": len(e) if e else 0})
    entries = [i["entry"] for i in items if i["entry"]]
    msgs = []
    for i in items:
        if i["text"] and not i["entry"]:
            msgs.append(f"„{i['text']}“ enthält Zeichen, die nicht ins Gitter passen.")
        elif i["len"] > size:
            msgs.append(f"{i['entry']} ist {i['len']} lang – länger als das Gitter ({size}).")
    placement = None
    if entries and not msgs:
        try:
            placement = [{"row": r, "col": c, "dir": d, "entry": w}
                         for r, c, d, L, w in place_theme_words(size, entries, body.get("rows") or None)]
        except (ValueError, KeyError) as e:
            msgs.append(str(e) if isinstance(e, ValueError) else "Für diese Anzahl Themenwörter gibt es keine Standardplatzierung – bitte von Hand setzen.")
    return {"items": items, "messages": msgs, "placement": placement}


def api_template(body):
    """Generate a legal black-square pattern around the given (locked) entries."""
    size = int(body.get("size", 15))
    entries = [(e["row"], e["col"], e.get("dir", "A"), len(e["entry"]), e["entry"]) for e in body.get("entries", [])]
    seconds = float(body.get("seconds", 20))
    deadline = time.time() + seconds
    seed = body.get("seed")
    tries = 0
    ms = int(body.get("min_score", 30))
    start = time.time()
    while time.time() < deadline:
        tries += 1
        # second half of the time: accept patterns that fill with 10 points lower min score
        score = ms if time.time() - start < seconds / 2 or ms <= 15 else ms - 10
        common = dict(entries=entries, max_run=int(body.get("max_run", 8)),
                      seed=None if seed is None else seed + tries,
                      wl=wl(body.get("puzzle")) if body.get("check_fill", True) else None,
                      min_score=score, probe_seconds=float(body.get("probe", 2)))
        if tries % 2:   # greedy builder (fast, good for open grids)
            g = generate(size=size, tries=1, deadline=deadline, **common)
        else:           # simulated annealing (robust when theme answers leave awkward pockets)
            g = anneal(size=size, black_ratio=0.19, deadline=min(deadline, time.time() + 15), **common)
        if g is not None:
            note = "" if score == ms else f" (füllbar mit Min-Score {score})"
            return {"ok": True, "rows": g.rows(), "msg": f"Muster gefunden nach {tries} Versuch(en){note}."}
    return {"ok": False, "msg": (f"Kein füllbares Muster in {seconds:.0f}s ({tries} Versuche). "
                                 "Tipps: länger suchen, Themenwörter in andere Zeilen, kürzere/andere Themenwörter, "
                                 "Min-Score senken oder das Muster von Hand bauen.")}


# ---------------- word list ----------------

def api_addword(body):
    entry = to_entry(body["word"])
    if not entry:
        return {"ok": False, "msg": "Nur Buchstaben (inkl. ÄÖÜß), Leerzeichen und Bindestriche."}
    MY_WORDS.parent.mkdir(parents=True, exist_ok=True)
    with open(MY_WORDS, "a", encoding="utf-8") as f:
        f.write(f"{body['word'].strip()};{int(body.get('score', 75))}\n")
    reload_wl()
    return {"ok": True, "msg": f"{entry} hinzugefügt (data/custom/my_words.txt)"}


def api_block(body):
    entry = to_entry(body["word"])
    if not entry:
        return {"ok": False}
    with open(MY_BLOCKLIST, "a", encoding="utf-8") as f:
        f.write(entry + "\n")
    reload_wl()
    return {"ok": True, "msg": f"{entry} gesperrt (data/my_blocklist.txt)"}


# ---------------- HTTP ----------------

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, obj, code=200, ctype="application/json"):
        data = obj if isinstance(obj, bytes) else json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        self.wfile.write(data)

    def _refuse(self) -> str | None:
        """Why this request must be rejected, or None.

        Binding to 127.0.0.1 keeps other machines out, but not other websites open in
        the user's browser. The Host check stops DNS rebinding, the Origin check and the
        JSON content type (which forces a CORS preflight) stop cross-site requests.
        """
        port = self.server.server_address[1]
        hosts = {f"localhost:{port}", f"127.0.0.1:{port}"}
        if self.headers.get("Host", "").lower() not in hosts:
            return "unexpected Host header"
        origin = self.headers.get("Origin")
        if origin is not None and origin.lower() not in {f"http://{h}" for h in hosts}:
            return "cross-origin request"
        if self.command == "POST" and self.headers.get_content_type() != "application/json":
            return "POST needs Content-Type: application/json"
        return None

    def do_GET(self):
        if why := self._refuse():
            return self._send({"error": why}, 403)
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        try:
            if u.path in ("/", "/index.html"):
                return self._send((STATIC / "index.html").read_bytes(), ctype="text/html")
            if u.path == "/api/match":
                w = wl(q.get("puzzle"))
                items = w.match(q.get("pattern", ""), int(q.get("min", 0)), int(q.get("limit", 300)))
                return self._send([{"word": x, "display": w.display(x), "score": w.score(x)} for x in items])
            if u.path == "/api/puzzles":
                return self._send(pz.list_puzzles())
            if u.path == "/api/puzzles_info":
                return self._send(api_puzzles_info())
            if u.path == "/api/puzzle_mtime":
                path = pz.path_for(q.get("name"))
                upd = json.loads(path.read_text(encoding="utf-8")).get("updated") if path.exists() else None
                return self._send({"updated": upd})
            if u.path == "/api/puzzle":
                return self._send(pz.load(q.get("name")))
            if u.path == "/api/templates":
                return self._send(pz.list_templates())
            if u.path == "/api/template":
                return self._send({"rows": pz.load_template(q.get("name"))})
            if u.path.startswith("/exports/"):
                p = xexport.EXPORTS / Path(u.path).name
                return self._send(p.read_bytes(), ctype="text/html")
            self._send({"error": "not found"}, 404)
        except Exception as e:  # noqa: BLE001
            self._send({"error": f"{type(e).__name__}: {e}"}, 500)

    def do_POST(self):
        if why := self._refuse():
            self.close_connection = True
            return self._send({"error": why}, 403)
        u = urlparse(self.path)
        try:
            size = int(self.headers.get("Content-Length", 0))
            if not 0 <= size <= MAX_BODY:
                self.close_connection = True
                return self._send({"error": "request too large"}, 413)
            body = json.loads(self.rfile.read(size) or b"{}")
            routes = {
                "/api/analyze": analyze,
                "/api/candidates": api_candidates,
                "/api/fill": api_fill,
                "/api/replace_word": api_replace_word,
                "/api/theme_plan": api_theme_plan,
                "/api/generate": api_template,
                "/api/addword": api_addword,
                "/api/block": api_block,
            }
            if u.path in routes:
                return self._send(routes[u.path](body))
            if u.path == "/api/reload":
                return self._send({"ok": True, "words": len(reload_wl().words)})
            if u.path == "/api/puzzle":
                # refuse to overwrite a file that changed on disk after this page loaded it
                path = pz.path_for(body.get("name"))
                base = body["puzzle"].get("updated")
                if path.exists() and base and not body.get("force"):
                    disk = json.loads(path.read_text(encoding="utf-8")).get("updated")
                    if disk and disk > base:
                        return self._send({"ok": False, "conflict": True,
                                           "error": "Die Datei wurde außerhalb dieser Seite geändert. Projekt neu laden!"})
                name, changed = pz.save(body.get("name"), body["puzzle"])
                if changed:
                    reload_wl()
                return self._send({"ok": True, "name": name, "words_changed": changed,
                                   "updated": pz.load(name).get("updated")})
            if u.path == "/api/template_save":
                return self._send({"ok": True, "name": pz.save_template(body["name"], body["rows"])})
            if u.path == "/api/export":
                name = pz.safe_name(body.get("name"))
                paths = xexport.export(body["puzzle"], name)
                return self._send({"ok": True, "paths": paths, "print": f"/exports/{name}.html",
                                   "play": f"/exports/{name}_spielen.html"})
            if u.path == "/api/clues_export":
                name = pz.safe_name(body.get("name"))
                md = pz.clues_to_md(body["puzzle"], wl(name).display)
                path = pz.PUZZLES / f"{name}.clues.md"
                path.write_text(md, encoding="utf-8")
                return self._send({"ok": True, "path": str(path)})
            if u.path == "/api/clues_import":
                name = pz.safe_name(body.get("name"))
                path = pz.PUZZLES / f"{name}.clues.md"
                clues = pz.md_to_clues(path.read_text(encoding="utf-8"), body["puzzle"])
                return self._send({"ok": True, "clues": clues, "path": str(path)})
            self._send({"error": "not found"}, 404)
        except Exception as e:  # noqa: BLE001
            self._send({"error": f"{type(e).__name__}: {e}"}, 500)


def serve(port: int = 8765, open_browser: bool = True):
    wl()  # warm up
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    url = f"http://localhost:{port}"
    print(f"Kreuzwort-Editor läuft auf {url}  (Strg+C beendet)")
    if open_browser:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
