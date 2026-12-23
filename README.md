# Kreuzwort-Editor

**Deutsche Kreuzworträtsel lokal im Browser bauen, drucken oder als HTML-Seite teilen.** Ohne Konto, ohne Cloud.

*English summary [below](#english).*

![Ein Rätsel im Editor bauen: Gitter, Themenwörter, Autofill, Hinweise, Export](docs/media/editor.gif)

## Warum es das gibt

Fast alle Kreuzworträtsel-Editoren sind für Englisch gebaut und scheitern im Deutschen an Umlauten und Beugungen („trinkenden“, „gehabten“). Kreuzwort-Editor bringt deshalb eine eigene, von 0 bis 100 bewertete Liste aus rund 290.000 deutschen Wortformen mit: gängige Wörter vorn, sperrige Beugungen hinten, rund 900 anstößige Wörter gesperrt. Ein schneller Solver füllt das Gitter um deine Themenwörter herum, du schreibst die Hinweise.

## Loslegen

Du brauchst [uv](https://docs.astral.sh/uv/) und Python 3.12+.

```bash
git clone https://github.com/emilphilipp/kreuzwort-editor.git
cd kreuzwort-editor
uv run xw serve
```

Der Editor öffnet sich unter `http://localhost:8765`. Mit einem C-Compiler (`cc`, `clang` oder `gcc`) läuft der Autofill deutlich schneller; ohne geht es auch.

## Was es kann

- **NYT-Regeln:** symmetrisches Gitter, mindestens 3 Buchstaben, jedes Feld gekreuzt, keine doppelten Wörter.
- **Autofill mit Varianten:** füllt das Gitter um gesperrte Wörter herum und bietet bis zu 5 Vorschläge an.
- **Vorlagen & Umlaute:** fertige Gittervorlagen (11×11 bis 15×15); Ä/Ö/Ü/ß werden im Gitter zu AE/OE/UE/SS, bleiben aber in den Hinweisen richtig geschrieben.
- **Hinweise:** direkt im Editor schreiben oder als Markdown-Datei exportieren, bearbeiten und wieder einlesen.

## Exportieren, drucken und teilen

Ein Klick auf **Exportieren** (oder `uv run xw export puzzles/NAME.json`) erzeugt drei Dateien in `exports/`:

| Datei | Zweck |
|---|---|
| `NAME_spielen.html` | Spielbare Einzeldatei für Browser & Handy (Tastatur und Touch), speichert den Fortschritt lokal im Browser. |
| `NAME.html` | A4-Drucklayout mit Rätsel, Hinweisen und Lösung auf einer eigenen Seite — im Browser drucken oder als PDF sichern. |
| `NAME.ipuz` | Offenes Austauschformat für gängige Rätsel-Apps. |

- **Direkt verschicken:** `NAME_spielen.html` als Anhang per Mail oder Messenger senden.
- **Als Link veröffentlichen:** `NAME_spielen.html` bei GitHub Pages, Netlify oder Cloudflare Pages hochladen — es wird kein Backend benötigt.
- **QR-Code auf dem Ausdruck:** In `puzzles/NAME.json` `"play_url": "https://..."` eintragen und neu exportieren; dann druckt `NAME.html` neben dem Titel einen QR-Code zur Online-Version mit.

Zum Ausprobieren: `uv run xw export examples/mini_7x7.json` und `exports/mini_7x7_spielen.html` im Browser öffnen.

![Die Spielseite am Rechner und auf dem Handy](docs/media/spielen.gif)

> Hinweis: Die Lösung liegt in `NAME_spielen.html` nur verschleiert, nicht verschlüsselt — im Quelltext ist sie lesbar.

## So arbeitet der Autofill

![Der Solver setzt Wörter ein, rechnet die Folgen durch und nimmt Sackgassen zurück](docs/media/autofill.gif)

Der Solver wählt jeweils das Feld mit den wenigsten Kandidaten, setzt ein Wort ein und streicht alle Kreuzungen, die dadurch unmöglich werden. Läuft ein Zweig leer, geht er zurück. Das GIF zeigt einen echten Lauf in Zeitlupe.

## Eigene Wörter

| Datei | Zweck |
|---|---|
| `data/custom/my_words.txt` | eigene Wörter, z.B. `Spätkauf;85` (`Wort;Score`) |
| `data/custom/thema_NAME.txt` | Fachwörter, aktiv für Rätsel mit `NAME` im Dateinamen |
| `data/my_blocklist.txt` | Wörter, die nie vorgeschlagen werden |
| `data/gruppen.txt` | je Zeile Wörter, von denen höchstens eines vorkommen darf (z.B. `HALLO SERVUS MOIN`) |

Diese Dateien ignoriert Git, sie bleiben lokal. Alle CLI-Befehle zeigt `uv run xw --help`.

## Bekannte Grenzen

- Das automatische Erzeugen neuer Schwarzfeld-Muster rund um mehrere Themenwörter findet oft nichts — Vorlagen oder Handarbeit sind zuverlässiger.
- Die Worthäufigkeiten stammen von 2021; neuere Begriffe fehlen.
- Der Editor ist ein lokales Einzelplatz-Tool ohne Login — nicht ins Netz stellen ([SECURITY.md](SECURITY.md)).
- Die Oberfläche ist deutsch.

## Mitmachen & Lizenzen

Fehlt ein Wort oder stört eines? Nutze die [Issue-Vorlage](https://github.com/emilphilipp/kreuzwort-editor/issues/new/choose). Code, Issues und PRs sind auf Deutsch oder Englisch willkommen ([CONTRIBUTING.md](CONTRIBUTING.md)).

Der Code steht unter **MIT**, die Daten unter eigenen Lizenzen (Details in [NOTICE](NOTICE) und [REUSE.toml](REUSE.toml)):

| Teil | Lizenz |
|---|---|
| Wortliste & abgeleitete Listen | CC BY-SA 4.0, auf Basis von [wordfreq](https://github.com/rspeer/wordfreq) (Robyn Speer) |
| Rechtschreibwörterbuch `data/hunspell` | GPL-2.0 oder GPL-3.0, igerman98 (Björn Jacke) |
| Vorlagen, Beispiel, Doku | CC BY 4.0 |

## English

Kreuzwort-Editor is a local, open-source German crossword maker: a browser editor with NYT-style grid rules, a scored list of ~290,000 German word forms, fast autofill (arc consistency + backtracking in C with a Python fallback), and a clue editor. Export creates a printable A4 layout (puzzle + solution), a single self-contained HTML file to send or host statically anywhere, and `.ipuz`. Run `uv run xw serve`. The UI is German; issues and PRs are welcome in English or German.
