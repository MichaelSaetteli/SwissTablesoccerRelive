# Upload-Box (Raspberry Pi)

Ersetzt das Windows-Programm für die Operatoren. Konzept: `docs/KONZEPT.md`,
Abschnitt «Upload-Box für die Operatoren». Code: `upload_box/`, baut auf dem
Kern von `upload_client/` auf und ändert dort nichts.

| Paket | Inhalt | Stand |
|---|---|---|
| 1 | Karten erkennen, auf die SSD kopieren, prüfen, Zustand sichern | gebaut |
| 2 | Warteschlange und Upload zur NAS | offen |
| 3 | Statusseite für Touchscreen und Handy | offen |
| 4 | Autostart, WLAN, Updates, Installation | offen |

## Hardware prüfen

Am Pi eingeben, das Skript führt durch alles (rund 10 Minuten). Karten werden
nur gelesen; auf der SSD entsteht ein eigener Ordner, der am Schluss weg ist.

```bash
mkdir -p ~/sts-box && curl -fsSL https://github.com/MichaelSaetteli/SwissTablesoccerRelive/archive/refs/heads/feat/upload-box-1-ingest.tar.gz | tar xz -C ~/sts-box --strip-components=1 && cd ~/sts-box && sudo python3 -m upload_box.hardware_check
```

## Regeln beim Einlesen

* **Kartenname:** nur genau `ETnn` (Einzel) und `DTnn` (Doppel), gross oder
  klein. Alles andere, auch `E01`, gilt als unbekannt: Die Karte wird kopiert
  und gemeldet, aber nicht zugeordnet. Benennt man sie um und steckt sie wieder
  ein, wird die vorhandene Kopie zugeordnet.
* **Nur lesend:** Karten werden schreibgeschützt eingebunden. Ziehen schadet nie.
* **«Darf raus»** heisst: Alle Videos stehen mit richtiger Anzahl und Grösse auf
  der SSD, und die Karte zeigt beim zweiten Zählen denselben Inhalt.
* **Fortsetzen** geschieht pro Videodatei. Eine angefangene Datei beginnt neu.
* **Nie doppelt:** Erkannt wird an Datenträger-Nummer, Pfad, Grösse und
  Änderungszeit. Kommen auf einer bekannten Karte Videos dazu, werden nur diese
  kopiert. Das gilt auch, wenn die Videos auf der SSD schon gelöscht sind.
* **Alte Aufnahmen** (DCIM-Ordner mehr als 3 Tage älter als der neuste) werden
  mitkopiert und mit `old` markiert, damit der Upload sie weglassen kann.
* **Unlesbare Datei:** Alle anderen werden zuerst gerettet. Die Karte bleibt rot.

## Ablage auf der SSD

```
<storage_root>/cards/ET01_vol-1A2B-3C4D_1/job.json     Zustand dieser Karte
<storage_root>/cards/ET01_vol-1A2B-3C4D_1/files/DCIM/  Videos wie auf der Karte
```

Die SSD soll mit ext4 formatiert sein; nur dann übersteht der Zustand einen
Stromausfall zuverlässig.

## Einstellungen und Start

Vorlage: `config/upload_box.example.json`. `max_parallel_cards` bestimmt, wie
viele Karten gleichzeitig gelesen werden.

```bash
sudo python3 -m upload_box --config upload_box.json
```

## Tests

`pytest tests -k box` läuft ohne Hardware. `tests/test_box_linux.py` braucht
Linux und root und läuft auf GitHub im Job `upload-box-linux` mit echten FAT-
und exFAT-Datenträgern.
