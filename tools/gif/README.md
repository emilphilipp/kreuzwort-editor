# Demo-GIFs neu aufnehmen

Braucht Google Chrome und ffmpeg. `stage.py` fotografiert die Seite nach jeder Änderung und zeichnet Zeiger, Zoom und Text darüber.

```bash
uv run xw serve --port 8782 --no-browser &      # legt das Projekt "beispiel" an oder überschreibt es
uv run --with playwright python tools/gif/editor.py docs/media/editor.gif

uv run xw export examples/mini_7x7.json
uv run --with playwright python tools/gif/play.py docs/media/spielen.gif exports/mini_7x7_spielen.html

PYTHONPATH=. uv run --with playwright python tools/gif/autofill.py docs/media/autofill.gif 112   # 112 = Startwert
```

Ändert sich die Wortliste, ändern sich auch die Füllungen. Jede Aufnahme deshalb einmal ganz ansehen.
