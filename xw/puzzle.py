"""Puzzle project files.

A puzzle is one human-readable JSON file  puzzles/<name>.json :

{
  "format":   "xw-puzzle/1",
  "title":    "Frohe Weihnachten, Oma!",   "author": "…",   "note": "…",
  "settings": {"symmetry": "rotational", "themeless": false, "min_score": 30},
  "rows":     ["....#.....", …],             # '#' black, '.' empty, A-Z letters
  "locked":   ["3,0", "3,1", …],             # squares kept by 'clear fill'/autofill
  "art":      {"shaded": ["4,2", …],          # grey squares (grid art / theme marking)
               "outline": ["3,1", …]},        # region drawn with a bold contour (e.g. a battery)
  "theme":    [{"text": "Weihnachtsbaum", "entry": "WEIHNACHTSBAUM"}],
  "words":    [{"text": "Oma Gerda", "score": 85}],   # puzzle-specific word list
  "clues":    {"1A": {"answer": "TANNE", "text": "…"}},
  "versions": [{"label": "…", "time": "…", "rows": […], "clues": {…}}],
  "updated":  "2026-12-06T12:00:00"
}

Puzzle words are mirrored into data/custom/puzzle_<name>.txt so the word
list (and autofill) know them.

Clue collaboration format  puzzles/<name>.clues.md :
    1A | TANNE (Tanne) | Hinweistext
Only the last column is read back on import.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path

from .grid import Grid
from .wordlist import DATA

ROOT = Path(__file__).resolve().parent.parent
PUZZLES = ROOT / "puzzles"
TEMPLATES = ROOT / "templates"


def safe_name(name: str | None) -> str:
    name = re.sub(r"[^\w\-äöüÄÖÜß ]", "", name or "").strip()
    return name or "puzzle"


def path_for(name: str) -> Path:
    return PUZZLES / f"{safe_name(name)}.json"


def load(name: str) -> dict:
    return normalize(json.loads(path_for(name).read_text(encoding="utf-8")))


def normalize(p: dict) -> dict:
    """Upgrade older/partial files to the current format."""
    p.setdefault("format", "xw-puzzle/1")
    s = p.setdefault("settings", {})
    for k, default in (("symmetry", "rotational"), ("themeless", False), ("min_score", 30)):
        if k in p and k not in s:
            s[k] = p.pop(k)
        s.setdefault(k, default)
    art = p.setdefault("art", {})
    art.setdefault("shaded", [])
    art.setdefault("outline", [])
    for k, default in (("title", ""), ("author", ""), ("note", ""), ("locked", []),
                       ("theme", []), ("words", []), ("clues", {}), ("versions", [])):
        p.setdefault(k, default)
    return p


def save(name: str, p: dict) -> tuple[str, bool]:
    """Save puzzle; returns (name, words_changed)."""
    name = safe_name(name)
    PUZZLES.mkdir(exist_ok=True)
    p = normalize(p)
    p["updated"] = datetime.now().isoformat(timespec="seconds")
    path_for(name).write_text(json.dumps(p, ensure_ascii=False, indent=1), encoding="utf-8")
    return name, sync_words(name, p)


def sync_words(name: str, p: dict) -> bool:
    """Mirror theme + puzzle words into data/custom/puzzle_<name>.txt."""
    lines = ["# generated from puzzles/%s.json - edit the words in the editor instead" % name]
    for t in p.get("theme", []):
        if t.get("text"):
            lines.append(f"{t['text']};90")
    for w in p.get("words", []):
        if w.get("text"):
            lines.append(f"{w['text']};{int(w.get('score', 80))}")
    target = DATA / "custom" / f"puzzle_{name}.txt"
    content = "\n".join(lines) + "\n"
    if target.exists() and target.read_text(encoding="utf-8") == content:
        return False
    if len(lines) == 1 and not target.exists():
        return False
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return True


def list_puzzles() -> list[str]:
    PUZZLES.mkdir(exist_ok=True)
    return sorted((p.stem for p in PUZZLES.glob("*.json")), key=lambda s: s.lower())


# ---------- templates (reusable black-square patterns) ----------

def list_templates() -> list[str]:
    TEMPLATES.mkdir(exist_ok=True)
    return sorted(p.stem for p in TEMPLATES.glob("*.txt"))


def load_template(name: str) -> list[str]:
    rows = (TEMPLATES / f"{safe_name(name)}.txt").read_text(encoding="utf-8").split()
    return ["".join("#" if ch == "#" else "." for ch in r) for r in rows]


def save_template(name: str, rows: list[str]) -> str:
    TEMPLATES.mkdir(exist_ok=True)
    name = safe_name(name)
    pattern = ["".join("#" if ch == "#" else "." for ch in r) for r in rows]
    (TEMPLATES / f"{name}.txt").write_text("\n".join(pattern) + "\n", encoding="utf-8")
    return name


# ---------- clue round trip (edit clues in any text editor) ----------

def clues_to_md(p: dict, display=lambda w: w) -> str:
    g = Grid.parse(p["rows"])
    out = [f"# {p.get('title') or 'Kreuzworträtsel'} — Hinweise", "",
           "<!-- Format: Nr | LÖSUNG (Schreibweise) | Hinweis. Nur die letzte Spalte wird importiert. -->", ""]
    for d, title in (("A", "Waagerecht"), ("D", "Senkrecht")):
        out.append(f"## {title}")
        for s in g.slots:
            if s.direction != d:
                continue
            pat = g.slot_pattern(s)
            disp = display(pat)
            label = pat + (f" ({disp})" if disp and disp.upper() != pat else "")
            c = p.get("clues", {}).get(s.key, {})
            out.append(f"{s.key} | {label} | {c.get('text', '')}")
        out.append("")
    return "\n".join(out)


_LINE = re.compile(r"^\s*(\d+[AD])\s*\|\s*([^|]*)\|\s*(.*?)\s*$")


def md_to_clues(md: str, p: dict) -> dict:
    g = Grid.parse(p["rows"])
    answers = {s.key: g.slot_pattern(s) for s in g.slots}
    clues = dict(p.get("clues", {}))
    for line in md.splitlines():
        m = _LINE.match(line)
        if m and m.group(1) in answers:
            clues[m.group(1)] = {"answer": answers[m.group(1)], "text": m.group(3)}
    return clues
