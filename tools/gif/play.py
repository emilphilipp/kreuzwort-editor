"""docs/media/spielen.gif: the exported play page, on a laptop and on a phone."""

import sys
from pathlib import Path

from playwright.sync_api import sync_playwright
from stage import WIN_H, WIN_W, Stage

PAGE = Path(sys.argv[2]).resolve().as_uri()   # exports/mini_7x7_spielen.html


def cell(r, c):
    return f'.q[data-r="{r}"][data-c="{c}"]'


def select(s, r, c, d):
    s.click(cell(r, c), wait=60, hold=0.15)
    if s.app.evaluate("sel.d") != d:
        s.click(cell(r, c), wait=60, hold=0.3)


with sync_playwright() as p:
    b = p.chromium.launch(channel="chrome")
    ctx = b.new_context(viewport={"width": 1100, "height": 603}, device_scale_factor=2)
    app = ctx.new_page()
    app.goto(PAGE)
    s = Stage(b, app, 6)
    s.page.evaluate("document.getElementById('win').style.background = '#f7f4ee'")
    s.cur = (700, 480)
    main = (0, 0, 802, 440)

    s.caption("Eine einzige Datei", "Das Rätsel läuft offline in jedem Browser. Kein Server, kein Konto, kein Tracking.")
    s.snap(2.4)
    s.caption("Anklicken und tippen", "Der Hinweis zum aktuellen Wort steht immer über dem Gitter.")
    s.zoom(*main)
    select(s, 0, 0, "A")
    s.type("SEE", 0.22)
    s.draw(0.5)
    s.caption("Hinweis anklicken, Wort springt an", "Umlaute gehen von selbst: Ä wird zu AE.")
    s.click('#ca li >> nth=1', wait=60, hold=0.4)
    s.type("WAS", 0.22)
    select(s, 0, 4, "D")
    s.type("Wächst", 0.24)
    s.draw(1.0)
    s.caption("Prüfen", "Falsche Buchstaben werden rot. Verraten wird nichts.")
    select(s, 2, 0, "A")
    s.type("GEBITTE", 0.14)
    s.click("#chk", hold=2.2)
    s.caption("Steckst du fest?", "Einzelne Wörter lassen sich aufdecken. Sie bleiben blau markiert.")
    s.click("#revw", hold=2.0)

    phone = b.new_context(viewport={"width": 390, "height": 500}, device_scale_factor=2, is_mobile=True, has_touch=True)
    state = app.evaluate("[KEY, JSON.stringify(st)]")
    small = phone.new_page()
    small.goto(PAGE)
    small.evaluate("([k, v]) => localStorage.setItem(k, v)", state)
    small.reload()
    small.wait_for_timeout(300)
    s.app, s.w, s.h, s.cur = small, 390, 500, None
    z = WIN_H / 500
    s.cam = (-(WIN_W / z - 390) / 2, 0, z)
    s.caption("Auch auf dem Handy", "Einfach die Datei verschicken. Der Spielstand bleibt auf dem Gerät gespeichert.")
    s.page.add_style_tag(content="#shot {outline: 2px solid #1c1b19}")
    s.snap(1.6)
    order = small.evaluate("""() => slots.filter(x => x.d === 'A' && x.cl.some(([r, c]) => st.g[r][c] !== SOL[r][c]))
        .map(x => [x.cl[0], x.cl.map(([r, c]) => SOL[r][c]).join('')])""")
    for (r, c), word in order:
        small.evaluate("([r, c]) => {sel = {r, c, d: 'A'}; render()}", [r, c])
        for ch in word:
            small.keyboard.press(ch)
            s.snap(0.09, 20)
    s.snap(3.5, 300)
    s.save(sys.argv[1], colors=160)
    b.close()
