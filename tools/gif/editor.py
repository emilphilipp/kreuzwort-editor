"""docs/media/editor.gif: from an empty grid to a finished puzzle. Needs `xw serve --port 8782 --no-browser`."""

import json
import sys
import time
import urllib.request

from playwright.sync_api import sync_playwright
from stage import Stage

URL = "http://127.0.0.1:8782"
NAME = "beispiel"
GRID = '#gridwrap .cell[data-r="{}"][data-c="{}"]'


def api(path, body=None):
    req = urllib.request.Request(URL + path, json.dumps(body).encode() if body else None, {"Content-Type": "application/json"})
    return json.load(urllib.request.urlopen(req))


api("/api/puzzle", {"name": NAME, "force": True, "puzzle": {
    "title": "Advent", "rows": ["." * 15] * 15, "settings": {"symmetry": "rotational", "min_score": 30, "themeless": False}}})

with sync_playwright() as p:
    b = p.chromium.launch(channel="chrome")
    ctx = b.new_context(viewport={"width": 1200, "height": 658}, device_scale_factor=2)
    app = ctx.new_page()
    app.goto(URL)
    app.wait_for_selector("#loadSel option", state="attached")
    app.evaluate("n => openPuzzle(n)", NAME)
    app.evaluate("""() => {const i=Math.random;let s=11;Math.random=()=>(s=(s*16807)%2147483647)/2147483647}""")
    app.wait_for_timeout(900)
    s = Stage(b, app, 8)
    box = app.locator("#gridwrap").bounding_box()
    area = (box["x"] - 16, box["y"] - 14, box["width"] + 32, box["height"] + 28)
    s.cur = (900, 560)

    s.caption("Schwarze Felder setzen", "Ein Klick setzt zwei Felder: Das Muster bleibt automatisch symmetrisch.")
    s.snap(1.0)
    s.zoom(*area)
    for r, c in ((0, 4), (1, 4), (2, 4), (4, 7)):
        s.click(GRID.format(r, c), modifiers=("Shift",))
    s.draw(0.6)
    app.evaluate("async () => {const t = await api('/api/template?name=15x15_offen_2'); grid = t.rows.map(r => r.split('')); sel = {r: 6, c: 7, dir: 'A'}; changed()}")
    s.caption("Oder mit einer Vorlage starten", "Mitgeliefert sind geprüfte Muster von 11×11 bis 15×15. Eigene kannst du speichern.")
    s.snap(2.2, wait=700)

    s.caption("Themenwörter eintippen und sperren", "Gesperrte Wörter (rot) bleiben stehen, egal was danach passiert.")
    for (r, c), word in (((6, 7), "NIKOLAUS"), ((8, 0), "MARZIPAN")):
        s.click(GRID.format(r, c))
        if app.evaluate("sel.dir") != "A":
            app.keyboard.press("Space")
        s.type(word, 0.1)
        app.evaluate("([r, c]) => {sel = {r, c, dir: 'A'}; render(); document.getElementById('lockBtn').click()}", [r, c])
        s.snap(0.6, 400)
    s.draw(0.8)

    s.caption("Vorschläge für jedes Wort", "Die Liste zeigt Wörter, die auch zu den Kreuzungen passen. Ganz rechts der Score von 0 bis 100.")
    s.zoom()
    # pick a slot and one of its first words from which the whole grid can still be filled
    pick = app.evaluate("""async () => {
        const open = slots.filter(s => s.dir === 'D' && s.cells.length >= 4 && s.cells.length <= 8 && s.cells.some(([r, c]) => grid[r][c] === '.')
            && s.cells.some(([r, c]) => grid[r][c] !== '.'));
        for (const s of open) {
          const cell = s.cells.find(([r, c]) => grid[r][c] === '.');
          const res = await api('/api/candidates', {rows: rowsStr(), puzzle: curName, row: cell[0], col: cell[1], dir: 'D', min_score: 30});
          const words = res.items.filter(x => x.viable).slice(0, 9);
          for (let i = 0; i < words.length; i++) {
            const g = grid.map(r => [...r]);
            s.cells.forEach(([r, c], k) => g[r][c] = words[i].word[k]);
            const x = await api('/api/fill', {rows: g.map(r => r.join('')), puzzle: curName, min_score: 30, time_limit: 2, relax: false});
            if (x.ok) return {cell, i, word: words[i].word}}}
        return null}""")
    print("candidate", pick)
    s.click(GRID.format(*pick["cell"]))
    if app.evaluate("sel.dir") != "D":
        app.keyboard.press("Space")
    s.snap(1.2, 700)
    nth = pick["i"]
    s.click(f".cand >> nth={nth}", wait=500, hold=1.8)

    s.caption("Autofill", "Der Solver füllt den Rest und bietet mehrere Varianten zur Auswahl.")
    s.zoom(box["x"] - 16, box["y"] - 14, box["width"] + 32, box["height"] + 130)
    s.click("#fillBtn", wait=0, hold=0.3)
    t0 = time.time()
    app.wait_for_function("!document.getElementById('fillBtn').disabled", timeout=60000)
    print(f"autofill {time.time() - t0:.2f} s:", app.inner_text("#status"))
    print(app.evaluate("variants.map(v => v.rows.join(' ')).join('\\n')"))
    s.snap(2.0, 600)
    if app.locator("#varNext").is_visible():
        s.click("#varNext", wait=500, hold=0.9)

    s.caption("Ein Wort gefällt nicht?", "„Wort ersetzen“ tauscht es aus und fasst nur die direkte Umgebung an.")
    cand = app.evaluate("""async () => {for (const s of slots.filter(s => s.dir === 'A' && s.cells.length <= 6 && s.cells.length >= 4
          && !s.cells.some(([r, c]) => locked.has(r + ',' + c)))) {const [r, c] = s.cells[0];
        const x = await api('/api/replace_word', {rows: rowsStr(), puzzle: curName, locked: [...locked], row: r, col: c, dir: 'A', min_score: 30, seed: 5});
        if (x.ok) return [r, c]} return null}""")
    s.click(GRID.format(*cand))
    if app.evaluate("sel.dir") != "A":
        app.keyboard.press("Space")
    s.snap(1.0, 300)
    old = app.evaluate("rowsStr()")
    s.click("#replaceBtn", wait=0, hold=0.1)
    app.wait_for_function("!document.getElementById('replaceBtn').disabled", timeout=60000)
    app.wait_for_timeout(500)
    print("replaced:", app.inner_text("#status"), "\n", " ".join(app.evaluate("rowsStr()")))
    changed = [[r, c] for r, (x, y) in enumerate(zip(old, app.evaluate("rowsStr()"))) for c in range(15) if x[c] != y[c]]
    app.evaluate("cs => cs.forEach(([r, c]) => {document.querySelector(`#gridwrap .cell[data-r='${r}'][data-c='${c}']`).style.background = '#86d9a0'})", changed)
    s.snap(2.2)
    app.evaluate("render()")

    s.caption("Hinweise schreiben", "Direkt im Editor oder als Textdatei. Der Fortschritt zählt mit.")
    app.evaluate("sel = {r: 6, c: 7, dir: 'A'}; render()")
    s.snap(0.1)
    s.zoom()
    s.click('button[data-tab="p-clues"]', wait=400, hold=0.5)
    key = app.evaluate("slotOf(6, 7, 'A').key")
    field = app.locator(".clue.cur textarea").first
    field.scroll_into_view_if_needed()
    field.click()
    s.tween(0.4, cur=s.center(".clue.cur textarea"))
    for i, ch in enumerate("Prüft einmal im Jahr, wer Stiefel putzt"):
        app.keyboard.type(ch)
        if i % 2:
            s.snap(0.09)
    s.snap(1.4, 300)
    print("clue", key)

    s.caption("Prüfen und exportieren", "Regeln und Füllqualität auf einen Blick. Dann drucken, online spielen oder als .ipuz weitergeben.")
    s.click('button[data-tab="p-export"]', wait=600, hold=2.6)
    s.click("#exportBtn", wait=1200, hold=0.5)
    sheet = ctx.new_page()
    sheet.goto(f"{URL}/exports/{NAME}.html")
    sheet.wait_for_timeout(500)
    s.app, s.cur = sheet, None
    h1 = sheet.locator("h1").first.bounding_box()
    bottom = sheet.evaluate("""() => {const h = [...document.querySelectorAll('h2, h3')].find(e => e.textContent.trim().toLowerCase() === 'waagerecht');
        return h.getBoundingClientRect().top}""")
    s.cam = s.around(0, h1["y"] - 14, 100, bottom - h1["y"])
    s.snap(3.5)
    s.save(sys.argv[1], colors=224)
    b.close()
