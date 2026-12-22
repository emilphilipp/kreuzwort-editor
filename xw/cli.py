"""Command line interface.

  uv run xw serve                       interactive editor in the browser
  uv run xw words 'T?NN?'               pattern search ('?' unknown, '*' any run, [AB] class)
  uv run xw words '*BAUM' --min 50
  uv run xw check grid.txt              NYT rule check of a grid text file
  uv run xw fill grid.txt -o out.txt    autofill (letters already in the grid are kept)
  uv run xw export puzzles/x.json       printable HTML + .ipuz into exports/
  uv run xw template --size 15 -o templates/mein.txt [--theme Weihnachtsbaum,Nikolaustag,Glühweinstand]
  uv run xw clues-out NAME              puzzles/NAME.json -> puzzles/NAME.clues.md
  uv run xw clues-in NAME               puzzles/NAME.clues.md -> puzzles/NAME.json
  uv run xw build-wordlist              rebuild data/wordlist_de.txt
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):  # the Windows console is not UTF-8 by default
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(prog="xw", description="German NYT-style crossword construction toolkit")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("serve", help="start the web editor")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--no-browser", action="store_true")

    p = sub.add_parser("words", help="find words matching a pattern")
    p.add_argument("pattern")
    p.add_argument("--min", type=int, default=0, help="minimum score")
    p.add_argument("--limit", type=int, default=100)

    p = sub.add_parser("check", help="check a grid against NYT rules")
    p.add_argument("grid")
    p.add_argument("--themeless", action="store_true")
    p.add_argument("--symmetry", default="rotational", choices=["rotational", "mirror", "none"])

    p = sub.add_parser("fill", help="autofill a grid")
    p.add_argument("grid")
    p.add_argument("-o", "--out")
    p.add_argument("--min", type=int, default=30)
    p.add_argument("--time", type=float, default=60)
    p.add_argument("--seed", type=int)

    p = sub.add_parser("export", help="export a saved puzzle (JSON) to HTML + ipuz")
    p.add_argument("puzzle")

    p = sub.add_parser("template", help="generate a legal symmetric black-square pattern")
    p.add_argument("--size", type=int, default=15)
    p.add_argument("--theme", help="comma separated theme answers (symmetric pairs need equal length)")
    p.add_argument("--max-run", type=int, default=8)
    p.add_argument("--min", type=int, default=30)
    p.add_argument("--seconds", type=float, default=60)
    p.add_argument("-o", "--out")

    p = sub.add_parser("clues-out", help="write puzzles/NAME.clues.md for editing")
    p.add_argument("name")
    p = sub.add_parser("clues-in", help="read clues back from puzzles/NAME.clues.md")
    p.add_argument("name")

    sub.add_parser("build-wordlist", help="rebuild the base German word list")

    a = ap.parse_args(argv)

    if a.cmd == "serve":
        from .server import serve
        serve(a.port, not a.no_browser)
    elif a.cmd == "build-wordlist":
        from .build_wordlist import main as build
        build()
    elif a.cmd == "words":
        from .wordlist import WordList
        wl = WordList.load()
        for w in wl.match(a.pattern, a.min, a.limit):
            disp = wl.display(w)
            print(f"{w:<22} {wl.score(w):>3}  {disp if disp.upper() != w else ''}")
    elif a.cmd == "check":
        from .grid import Grid
        g = Grid.parse(Path(a.grid).read_text(encoding="utf-8"))
        bad = False
        for c in g.check(a.themeless, a.symmetry):
            bad |= c["level"] == "error"
            print(f"[{c['level']:<7}] {c['msg']}")
        return 1 if bad else 0
    elif a.cmd == "fill":
        from .fill import Filler
        from .grid import Grid
        from .wordlist import WordList
        g = Grid.parse(Path(a.grid).read_text(encoding="utf-8"))
        res, msg = Filler(WordList.load(puzzle_name=Path(a.grid).stem), g, a.min, a.seed, a.time).fill()
        print(msg, file=sys.stderr)
        if not res:
            return 1
        txt = "\n".join(res.rows()) + "\n"
        if a.out:
            Path(a.out).write_text(txt, encoding="utf-8")
        print(txt)
    elif a.cmd == "template":
        import time
        from .normalize import to_entry
        from .template import generate, place_theme_words
        from .wordlist import WordList
        wl = WordList.load()
        entries = place_theme_words(a.size, [to_entry(w) for w in a.theme.split(",")]) if a.theme else []
        deadline = time.time() + a.seconds
        g = None
        while g is None and time.time() < deadline:
            g = generate(a.size, entries, a.max_run, wl=wl, min_score=a.min, probe_seconds=2,
                         tries=1, deadline=deadline)
        if g is None:
            print("no fillable pattern found - try --seconds, --min or other theme words", file=sys.stderr)
            return 1
        txt = "\n".join(g.rows()) + "\n"
        if a.out:
            Path(a.out).write_text(txt, encoding="utf-8")
        print(txt)
    elif a.cmd in ("clues-out", "clues-in"):
        from . import puzzle as pz
        from .wordlist import WordList
        p = pz.load(a.name)
        md_path = pz.PUZZLES / f"{pz.safe_name(a.name)}.clues.md"
        if a.cmd == "clues-out":
            md_path.write_text(pz.clues_to_md(p, WordList.load(puzzle_name=a.name).display), encoding="utf-8")
            print(md_path)
        else:
            p["clues"] = pz.md_to_clues(md_path.read_text(encoding="utf-8"), p)
            pz.save(a.name, p)
            print(f"{sum(1 for c in p['clues'].values() if c.get('text'))} clues imported")
    elif a.cmd == "export":
        from .export import export
        puz = json.loads(Path(a.puzzle).read_text(encoding="utf-8"))
        for path in export(puz, Path(a.puzzle).stem):
            print(path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
