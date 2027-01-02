# Upload-Box (Raspberry Pi)

Ersetzt das Windows-Programm für die Operatoren. Konzept: `docs/KONZEPT.md`,
Abschnitt «Upload-Box für die Operatoren». Code: `upload_box/`, baut auf dem
Kern von `upload_client/` auf und ändert dort nichts.

| Paket | Inhalt | Stand |
|---|---|---|
| 1 | Karten erkennen, auf die SSD kopieren, prüfen, Zustand sichern | gebaut |
| 2 | Warteschlange und Upload zur NAS | gebaut |
| 3 | Statusseite für Touchscreen und Handy, Meldung an Relive | gebaut |
| 4 | Autostart, WLAN, Updates, Installation | gebaut |

Einen frischen Pi einrichten: [`UPLOAD_BOX_INSTALLATION.md`](UPLOAD_BOX_INSTALLATION.md).

## Hardware prüfen

Am Pi eingeben, das Skript führt durch alles (rund 10 Minuten). Karten werden
nur gelesen; auf der SSD entsteht ein eigener Ordner, der am Schluss weg ist.

```bash
mkdir -p ~/sts-box && curl -fsSL https://github.com/MichaelSaetteli/SwissTablesoccerRelive/archive/refs/heads/feat/upload-box-1-ingest.tar.gz | tar xz -C ~/sts-box --strip-components=1 && cd ~/sts-box && sudo python3 -m upload_box.hardware_check
```

## Regeln beim Einlesen

* **Kartenname:** nur genau `ETnn` (Einzel) und `DTnn` (Doppel), gross oder
  klein. Alles andere, auch `E01`, gilt als unbekannt: Die Karte wird kopiert,
  und die Statusseite fragt nach dem Tisch. Benennt man sie stattdessen um und
  steckt sie wieder ein, wird die vorhandene Kopie zugeordnet. Eine Wahl von Hand
  geht dem Namen vor.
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

## Statusseite

Dieselbe Seite auf dem Touchscreen und auf dem Handy im gleichen Netz (Adresse
steht unten auf dem Touchscreen). Sie braucht keine Anmeldung. Ändern lässt sich
dort nur der Tisch einer unklaren Karte.

* **Band oben:** ein Satz, was zu tun ist. Was zuerst zutrifft, gewinnt: SSD
  fehlt, Karte neu einstecken, Kopieren läuft, Tisch wählen, keine Verbindung,
  Upload läuft,
  Karte nicht hochgeladen, alles fertig, Karten einstecken. «Alles fertig» heisst:
  Jede Karte dieser Runde ist auf der NAS. Fehlt eine, steht gelb «1 Karte nicht
  hochgeladen» mit ihrem Namen. Dazu kommt die Bilanz: Karten, Daten, Dauer.
* **Tisch wählen** (`/tisch`, `assign.py`): bei unbekanntem Namen oder wenn für den
  Tisch schon eine andere Karte auf der NAS liegt. Einzel oder Doppel, Nummer,
  bestätigen; danach startet der Upload. Was `E02` heisst, wird als Einzel, Tisch 2
  vorgeschlagen. Tische, die schon eine Karte haben, sind gesperrt. Unklare Karten
  werden 48 Stunden lang angezeigt.
* **Farbe einer Karte** beantwortet nur «darf sie raus?»: Grün ja, Gelb noch
  nicht, Rot neu einstecken. Eine Karte mit unbekanntem Namen ist deshalb grün,
  sobald sie kopiert ist, und steht zusätzlich unter den Hinweisen.
* **Hinweise** sind vor allem für Michael: von Hand gewählte Tische, Karten mit
  weniger als halb so vielen Daten wie üblich (ab 4 Karten der Disziplin), Platz.
* **Runde:** Die Balken zählen alle Karten seit der letzten Pause von mehr als
  12 Stunden ohne offene Arbeit, also in der Regel ein Turnier.
* Eine zu früh gezogene Karte wird 48 Stunden lang verlangt, danach nur noch
  fortgesetzt, falls sie wieder kommt.

## Statistik in Relive

Tab «Turniere», «Statistik pro Tisch»: Daten, Videos, Dauer und Tempo jeder Karte,
dazu dasselbe beim Turnier davor und im Schnitt aller früheren. Grundlage ist
`upload_cards` (`db/upload_stats.py`), gezählt werden nur freigegebene Karten. Als
Reihenfolge der Turniere gilt ihr erster Upload.

## Meldung an Relive

Alle 30 Sekunden schickt die Box denselben Stand an `POST /api/box/status`
(gleiche Anmeldung wie der Upload). Relive zeigt ihn im Tab «System» und sagt,
wenn die Box länger als 2 Minuten schweigt. Gespeichert wird nur die letzte
Meldung, in `box_status.json` neben den Konfigurationen, nicht in der Datenbank.
Kennt die NAS den Endpunkt noch nicht, lädt die Box trotzdem hoch.

## Betrieb

* `deploy/box/` enthält Installer, Paketliste und die systemd-Dienste: die Box
  selbst (`sts-upload-box`), den Bildschirm (`-screen`, Cage mit Chromium) und die
  Updates (`-update`).
* Die Box bindet ihre SSD selbst ein (`storage_device`), auch wenn sie erst später
  eingesteckt wird. In `/etc/fstab` steht nichts.
* **Updates** (`update.py`): neue Version daneben auspacken, prüfen ob sie lädt,
  umschalten, Antwort mit der neuen Versionsnummer abwarten, sonst zurück. Ein
  Stromausfall mitten drin wird beim nächsten Lauf zu Ende geprüft. Das braucht
  die Statusseite auf dem `web_port`.
* **WLAN** (`wifi.py`): über NetworkManager, nur vom Touchscreen aus. Das Passwort
  steht nie auf einer Befehlszeile. Ein Fehlversuch lässt das alte Netz stehen.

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
nie im Repo. `web_port` ist der Port der Statusseite (0 schaltet sie aus),
`name` erscheint in Relive.

```bash
sudo python3 -m upload_box --config upload_box.json
```

## Tests

`pytest tests -k box` läuft ohne Hardware. `tests/test_box_linux.py` braucht
Linux und root und läuft auf GitHub im Job `upload-box-linux`: echte FAT-, exFAT-
und ext4-Datenträger, der Parser von NetworkManager, und Installation, Update und
Rückfall mit echtem systemd.
