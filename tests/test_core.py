import re

import pytest

from xw.export import export
from xw.fill import Filler
from xw.grid import EMPTY, Grid
from xw.normalize import to_entry
from xw.puzzle import load_template, safe_name
from xw.wordlist import ROOT, WordList


@pytest.fixture(scope="module")
def wl():
    return WordList.load()


@pytest.mark.parametrize("text, entry", [
    ("Glühwein", "GLUEHWEIN"), ("Straße", "STRASSE"), ("Ärger", "AERGER"), ("Frohe Weihnachten", "FROHEWEIHNACHTEN"),
])
def test_normalize(text, entry):
    assert to_entry(text) == entry


def test_numbering():
    g = Grid.parse(["...", ".#.", "..."])
    assert sorted(s.key for s in g.slots) == ["1A", "1D", "2D", "3A"]


def test_rules_flag_asymmetry():
    g = Grid.parse(["#....", ".....", ".....", ".....", "....."])
    assert any(c["level"] == "error" for c in g.check())


def test_offensive_words_are_never_offered(wl):
    for w in ("NEGRO", "KANAKE", "ZIGEUNER", "JUDENSAU", "SCHWUCHTEL", "SPASTI", "ARSCHLOCH", "HAKENKREUZ", "VERGEWALTIGUNG"):
        assert w not in wl.words


def test_blocklist_spares_innocent_words(wl):
    for w in ("MONTENEGRO", "KANAL", "ANALYSE", "TERRASSE", "BARSCH", "METHODEN", "PUFFER", "COCKPIT", "MORAL", "TISCHLAMPE", "SANDWICHS"):
        assert w in wl.words


@pytest.mark.parametrize("use_c", [True, False])
def test_fill(wl, use_c, monkeypatch):
    if not use_c:
        monkeypatch.setattr("xw.fastfill.fast_fill", lambda filler: None)
    grid = Grid.parse(load_template("11x11_offen_1"))
    res, msg = Filler(wl, grid, min_score=30, seed=1, time_limit=60).fill()
    assert res is not None, msg
    words = [res.slot_pattern(s) for s in res.slots]
    assert all(EMPTY not in w and wl.score(w) >= 30 for w in words)
    assert len(words) == len(set(words))


def test_fill_keeps_given_letters(wl):
    rows = load_template("11x11_offen_1")
    r = next(i for i, row in enumerate(rows) if re.search(r"\.{5}", row))
    c = rows[r].index(".....")
    rows[r] = rows[r][:c] + "T" + rows[r][c + 1:]
    res, _ = Filler(wl, Grid.parse(rows), min_score=30, seed=3, time_limit=60).fill()
    assert res is None or res.rows()[r][c] == "T"


def test_safe_name_blocks_path_traversal():
    assert "/" not in safe_name("../../etc/passwd") and "." not in safe_name("../../etc/passwd")


def test_export(tmp_path, monkeypatch):
    import json
    monkeypatch.setattr("xw.export.EXPORTS", tmp_path)
    puzzle = json.loads((ROOT / "examples" / "mini_7x7.json").read_text(encoding="utf-8"))
    puzzle["title"] = "<script>alert(1)</script>"
    export(puzzle, "mini")
    ipuz = json.loads((tmp_path / "mini.ipuz").read_text(encoding="utf-8"))
    assert ipuz["dimensions"] == {"width": 7, "height": 7}
    assert "<script>alert(1)" not in (tmp_path / "mini.html").read_text(encoding="utf-8")
    assert "<script>alert(1)" not in (tmp_path / "mini_spielen.html").read_text(encoding="utf-8")
