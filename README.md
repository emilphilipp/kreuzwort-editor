# Kreuzwort-Editor

**Werkstatt für deutsche Kreuzworträtsel:** Gitter bauen, automatisch füllen, Hinweise schreiben, drucken oder online spielen. Alles läuft auf deinem Rechner.

*English summary [below](#english).*

![Ein Rätsel im Editor bauen: Gitter, Themenwörter, Autofill, Hinweise, Export](docs/media/editor.gif)

## Loslegen

Du brauchst [uv](https://docs.astral.sh/uv/) und Python 3.12 oder neuer.

```bash
git clone https://github.com/emilphilipp/kreuzwort-editor.git
cd kreuzwort-editor
uv run xw serve
```

Der Editor öffnet sich unter `http://localhost:8765`. Mit einem C-Compiler (`cc`, `clang` oder `gcc`) füllt er deutlich schneller. Ohne geht es auch.

## Was es kann

- **Wortliste mit Bewertung:** rund 290.000 deutsche Wortformen mit Score von 0 bis 100. Sperrige Beugungen stehen hinten, Beleidigungen werden nie vorgeschlagen.
- **Autofill:** füllt das Gitter um deine Themenwörter herum und bietet mehrere Varianten an.
- **Regeln im Stil der New York Times:** Symmetrie, mindestens drei Buchstaben, jedes Feld gekreuzt, keine Dopplungen.
- **Umlaute:** Ä wird AE, ß wird SS. Die richtige Schreibweise bleibt für die Hinweise erhalten.
- **Export:** Druckseite, Spielseite als einzelne HTML-Datei und `.ipuz`.

## So arbeitet der Autofill

![Der Solver setzt Wörter ein, rechnet die Folgen durch und nimmt Sackgassen zurück](docs/media/autofill.gif)

Er nimmt immer den Platz mit den wenigsten möglichen Wörtern, setzt eines ein und streicht überall, was dadurch unmöglich wird. Bleibt irgendwo nichts übrig, geht er einen Schritt zurück. Das GIF zeigt einen echten Lauf in Zeitlupe.

## Rätsel verschenken

![Die Spielseite am Rechner und auf dem Handy](docs/media/spielen.gif)

Zum Ausprobieren: `uv run xw export examples/mini_7x7.json`, dann `exports/mini_7x7_spielen.html` öffnen. Die Lösung steckt verschleiert, aber nicht verschlüsselt in der Datei.

## Eigene Wörter

| Datei | Zweck |
|---|---|
| `data/custom/my_words.txt` | eigene Wörter, z.B. `Oma Gerda;85` |
| `data/custom/thema_NAME.txt` | Fachwörter, nur aktiv in Rätseln mit NAME im Dateinamen |
| `data/my_blocklist.txt` | Wörter, die du nie sehen willst |
| `data/gruppen.txt` | je Zeile Wörter, von denen höchstens eines im Rätsel stehen soll, z.B. `HALLO SERVUS MOIN` |

Diese Dateien bleiben auf deinem Rechner, Git ignoriert sie. Mitgeliefert wird nur die erzeugte Wortliste, keine von Hand gepflegten Listen.

Kommandozeile: `uv run xw --help`.

## Bekannte Grenzen

- Das automatische Erzeugen von Mustern rund um mehrere Themenwörter findet oft nichts. Vorlagen oder Handarbeit sind zuverlässiger.
- Die Häufigkeiten der Wortliste enden 2021. Neuere Wörter fehlen.
- Der Editor ist für einen Menschen an einem Rechner gebaut, nicht zum Hosten im Netz.

## Lizenzen

Der Code steht unter MIT. Die Daten haben eigene Lizenzen:

| Teil | Lizenz |
|---|---|
| Wortliste und daraus erzeugte Listen | CC BY-SA 4.0, auf Basis von [wordfreq](https://github.com/rspeer/wordfreq) von Robyn Speer |
| Rechtschreibwörterbuch `data/hunspell` | GPL-2.0 oder GPL-3.0, igerman98 von Björn Jacke |
| Vorlagen, Beispiel, Doku | CC BY 4.0 |

Einzelheiten in [NOTICE](NOTICE) und [REUSE.toml](REUSE.toml).

## English

Kreuzwort-Editor is a construction kit for German crosswords: a local browser editor with NYT-style rule checks, a scored list of about 290,000 German word forms, fast autofill (arc consistency plus backtracking, in C with a Python fallback), and export to print, a self-contained play page and `.ipuz`. Run `uv run xw serve`. The interface is German; code, issues and pull requests are welcome in English or German.
