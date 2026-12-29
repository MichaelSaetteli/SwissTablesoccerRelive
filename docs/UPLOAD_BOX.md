# Upload-Box (Raspberry Pi)

Ersetzt das Windows-Programm für die Operatoren. Konzept: `docs/KONZEPT.md`,
Abschnitt «Upload-Box für die Operatoren». Code: `upload_box/`, baut auf dem
Kern von `upload_client/` auf und ändert dort nichts.

| Paket | Inhalt | Stand |
|---|---|---|
| 1 | Karten erkennen, auf die SSD kopieren, prüfen, Zustand sichern | gebaut |
| 2 | Warteschlange und Upload zur NAS | gebaut |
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

## Regeln beim Hochladen

* **Warteschlange:** jede geprüfte, noch nicht hochgeladene Karte, die älteste
  zuerst, eine nach der anderen. Einlesen läuft daneben weiter.
* **Freigabe automatisch:** Nach der Prüfung auf der NAS übergibt die Box die
  Karte selbst an die Pipeline. Auf YouTube geht weiterhin nur, was du anklickst.
* **Die NAS weiss es am besten:** Vor jeder Karte fragt die Box, was dort schon
  liegt, und setzt pro Videodatei fort.
* **Gleicher Tisch, andere Karte:** Liegt für Disziplin und Tisch im aktiven
  Turnier schon eine Karte auf der NAS, wartet die zweite. Sie würde sonst das
  erste Video überschreiben.
* **Wartet auch:** unbekannter Name, kein aktives Turnier, Tisch auf der NAS
  noch in Arbeit, nur alte Aufnahmen. Alles andere geht weiter.
* **Platz schaffen:** Hochgeladene Videos bleiben auf der SSD, bis der Platz
  gebraucht wird. Dann löscht die Box die ältesten zuerst.
* Die Schnittstelle `/api/upload/*` ist unverändert. Neu ist nur, dass die Box
  Videos direkt von der SSD sendet statt über den Arbeitsspeicher.

## Ablage auf der SSD

```
<storage_root>/cards/ET01_vol-1A2B-3C4D_1/job.json     Zustand dieser Karte
<storage_root>/cards/ET01_vol-1A2B-3C4D_1/files/DCIM/  Videos wie auf der Karte
<storage_root>/uploads.json                            Stand des laufenden Uploads
```

Die SSD soll mit ext4 formatiert sein; nur dann übersteht der Zustand einen
Stromausfall zuverlässig.

## Einstellungen und Start

Vorlage: `config/upload_box.example.json`. `max_parallel_cards` bestimmt, wie
viele Karten gleichzeitig gelesen werden. Ohne `server_url` kopiert die Box nur.
Die Anmeldung für Relive steht in `credentials_file` (`username`, `password`),
nie im Repo.

```bash
sudo python3 -m upload_box --config upload_box.json
```

## Tests

`pytest tests -k box` läuft ohne Hardware. `tests/test_box_linux.py` braucht
Linux und root und läuft auf GitHub im Job `upload-box-linux` mit echten FAT-
und exFAT-Datenträgern.
