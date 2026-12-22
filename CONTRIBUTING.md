# Mitmachen / Contributing

Deutsch oder Englisch, beides ist willkommen.

```bash
uv sync --group dev
uv run pytest
uv run ruff check .
```

**Wörter.** Das Projekt liefert nur erzeugte Wortlisten aus. Eigene Listen in `data/custom/` bleiben lokal. Fehlt ein Wort oder stört eines, öffne ein Issue.

**Wortliste neu bauen.** `wordlist_de.txt`, `zz_formen.txt`, `zz_quality.txt` und `blocklist_offensive.txt` sind erzeugt. Nicht von Hand ändern:

```bash
uv sync --all-groups
uv run python -m xw.build_wordlist
uv run python -m xw.gen_forms
uv run python -m xw.rescore
uv run python tools/build_offensive.py
```

**Anstößige Wörter.** Die Regeln stehen in `tools/build_offensive.py`. Gesperrt wird, was niemand ungefragt in einem Geschenkrätsel finden möchte. Von Hand eintippen lässt sich jedes Wort.

**GIFs.** Siehe `tools/gif/README.md`.

**Sign-off.** Bitte mit `git commit -s` unterschreiben. Damit bestätigst du das [Developer Certificate of Origin](https://developercertificate.org/).
