# Kreuzwort-Editor

**Deutsche Kreuzworträtsel selbst bauen, ausdrucken oder als Webseite verschicken.** Ein Editor im Browser, der das Gitter prüft, es automatisch mit Wörtern füllt und am Ende eine Druckseite und eine spielbare HTML-Datei erzeugt. Alles läuft lokal auf deinem Rechner, ohne Konto und ohne Cloud.

*English summary [below](#english).*

![Ein Rätsel im Editor bauen: Gitter, Themenwörter, Autofill, Hinweise, Export](docs/media/editor.gif)

## Warum es das gibt

Die meisten Werkzeuge zum Rätselbauen sind auf Englisch gedacht. Im Deutschen kommen Umlaute und viele gebeugte Wortformen dazu („trinkenden“, „gehabten“), die ein Rätsel schnell unschön machen.

Der Kreuzwort-Editor bringt deshalb eine eigene Wortliste mit: rund 290.000 deutsche Wortformen, jede mit einer Bewertung von 0 bis 100. Gängige Wörter stehen vorn, sperrige Beugungen hinten, rund 900 anstößige Wörter sind gesperrt. Darauf sitzt ein Solver, der das Gitter um deine Themenwörter herum füllt. Du kümmerst dich um die Hinweise.

## Loslegen

Du brauchst [uv](https://docs.astral.sh/uv/) und Python 3.12 oder neuer.

```bash
git clone https://github.com/emilphilipp/kreuzwort-editor.git
cd kreuzwort-editor
uv run xw serve
```

Der Editor öffnet sich unter `http://localhost:8765`. Mit einem C-Compiler (`cc`, `clang` oder `gcc`) füllt er deutlich schneller, ohne geht es auch.

## Was es kann

- **Regeln wie bei der New York Times:** symmetrisches Gitter, mindestens drei Buchstaben, jedes Feld gekreuzt, keine doppelten Wörter.
- **Autofill:** füllt das Gitter um gesetzte Wörter herum und bietet bis zu fünf Varianten zur Auswahl.
- **Muster-Generator:** erzeugt ein passendes Schwarzfeld-Muster für deine Themenwörter oder liefert fertige Vorlagen (11×11 bis 15×15).
- **Umlaute:** Ä wird AE, ß wird SS. Die richtige Schreibweise bleibt für die Hinweise erhalten.
- **Hinweise:** direkt im Editor schreiben oder als Textdatei herausziehen, bearbeiten und wieder einlesen.
- **Export:** Druckseite, Spielseite und `.ipuz`, siehe unten.

## Veröffentlichen und verschicken

Ein Klick auf **Exportieren** (oder `uv run xw export puzzles/NAME.json`) schreibt drei Dateien in den Ordner `exports/`:

| Datei | Wofür |
|---|---|
| `NAME_spielen.html` | Das Rätsel zum Online-Lösen. Eine einzige Datei ohne Server, ohne Internet, mit Tastatur- und Touch-Bedienung. Der Fortschritt bleibt im Browser gespeichert. |
| `NAME.html` | Druckseite für A4: Rätsel mit Hinweisen, die Lösung auf einer eigenen Seite. Im Browser **Drucken** wählen, oder **Als PDF sichern**. |
| `NAME.ipuz` | Offenes Austauschformat, das viele Rätsel-Apps lesen. |

**Verschicken.** Die Spielseite lässt sich als Anhang mailen oder per Messenger senden. Am Handy ist ein Link meist bequemer als eine Datei.

**Als Link veröffentlichen.** Lade `NAME_spielen.html` bei einem Hoster für statische Seiten hoch, zum Beispiel GitHub Pages, Netlify oder Cloudflare Pages, und teile die Adresse. Es muss nichts weiter laufen.

**QR-Code auf dem Ausdruck.** Trägst du in der Rätsel-Datei `puzzles/NAME.json` die Adresse als `"play_url": "https://..."` ein und exportierst mit `uv run xw export puzzles/NAME.json`, erscheint neben dem Titel ein QR-Code. Wer das Papier in der Hand hat, kann das Rätsel dann auch am Handy lösen.

Zum Ausprobieren: `uv run xw export examples/mini_7x7.json` und `exports/mini_7x7_spielen.html` öffnen.

![Die Spielseite am Rechner und auf dem Handy](docs/media/spielen.gif)

> Die Lösung steckt in der Spielseite nur verschleiert, nicht verschlüsselt. Wer in den Quelltext schaut, findet sie.

## So arbeitet der Autofill

![Der Solver setzt Wörter ein, rechnet die Folgen durch und nimmt Sackgassen zurück](docs/media/autofill.gif)

Der Solver nimmt immer den Platz mit den wenigsten möglichen Wörtern, setzt eines ein und streicht überall, was dadurch unmöglich wird. Bleibt irgendwo nichts übrig, geht er einen Schritt zurück. Das GIF zeigt einen echten Lauf in Zeitlupe.

## Eigene Wörter

| Datei | Zweck |
|---|---|
| `data/custom/my_words.txt` | eigene Wörter, z.B. `Oma Gerda;85` (Wort;Bewertung) |
| `data/custom/thema_NAME.txt` | Fachwörter, nur aktiv in Rätseln mit NAME im Dateinamen |
| `data/my_blocklist.txt` | Wörter, die du nie sehen willst |
| `data/gruppen.txt` | je Zeile Wörter, von denen höchstens eines im Rätsel stehen soll, z.B. `HALLO SERVUS MOIN` |

Diese Dateien bleiben auf deinem Rechner, Git ignoriert sie. Die Kommandozeile zeigt `uv run xw --help`.

## Bekannte Grenzen

- Das automatische Erzeugen von Mustern rund um mehrere Themenwörter findet oft nichts. Vorlagen oder Handarbeit sind zuverlässiger.
- Die Häufigkeiten der Wortliste enden 2021. Neuere Wörter fehlen.
- Der Editor ist für einen Menschen an einem Rechner gebaut und hat keine Anmeldung. Stell ihn nicht ins Netz, siehe [SECURITY.md](SECURITY.md).
- Die Oberfläche ist deutsch.

## Mitmachen

Fehlt ein Wort oder stört eines? Dafür gibt es eine [Issue-Vorlage](../../issues/new/choose). Code, Issues und Pull Requests sind auf Deutsch oder Englisch willkommen, Details in [CONTRIBUTING.md](CONTRIBUTING.md).

## Lizenzen

Der Code steht unter MIT. Die Daten haben eigene Lizenzen:

| Teil | Lizenz |
|---|---|
| Wortliste und daraus erzeugte Listen | CC BY-SA 4.0, auf Basis von [wordfreq](https://github.com/rspeer/wordfreq) von Robyn Speer |
| Rechtschreibwörterbuch `data/hunspell` | GPL-2.0 oder GPL-3.0, igerman98 von Björn Jacke |
| Vorlagen, Beispiel, Doku | CC BY 4.0 |

Einzelheiten in [NOTICE](NOTICE) und [REUSE.toml](REUSE.toml).

## English

Kreuzwort-Editor is a free, local crossword maker for German: a browser editor with New York Times-style grid rules, a scored list of about 290,000 German word forms, fast autofill (arc consistency plus backtracking, in C with a Python fallback), and a clue editor. It exports a printable A4 page (puzzle plus solution), a single self-contained HTML file that anyone can solve in the browser (host it anywhere static or send it as a file), and `.ipuz`. Run `uv run xw serve`. The interface is German; code, issues and pull requests are welcome in English or German.
