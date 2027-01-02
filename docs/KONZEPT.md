# SwissTablesoccerRelive – Konzept Abschluss und Neuaufsetzung

28\. Dez. 2026 · @Michael

## Kurzfassung

Die Relive-Pipeline ist gebaut und lief im Juni 2026 bis zum ersten echten Upload, wurde aber nie abgeschlossen. Der letzte Commit ist vom 3. Juni 2026. Der Code liegt auf neun Arbeits-Branches, `main` enthält nur das Grundgerüst.

Empfehlung in dieser Reihenfolge:

1. Alles auf `main` zusammenführen und die zwei fehlenden Korrekturen einbauen.
2. Für die Operatoren eine Upload-Box auf Basis eines Raspberry Pi bauen, die das Windows-Programm ablöst.
3. Den Durchlauf von der SD-Karte bis zum YouTube-Video einmal vollständig bestätigen.
4. Den Betrieb auf das heutige Muster umstellen: `main` ist live, dazu Staging, und die NAS holt einen fertig gebauten Container.
5. Erst danach Lücken schliessen und Neues bauen.

Grundlage ist der Code und die Dokumentation im Repo `SwissTablesoccerRelive`, Stand 28.12.2026. Nicht geprüft sind der Zustand auf der NAS und der Status der Pull Requests und Issues auf GitHub.

## Stand der Umsetzung

Der Kern ist fertig und hat mit echtem Material funktioniert. Der Umfang liegt bei rund 23'000 Zeilen Code. Laut Übergabe-Dokument vom Juni laufen 414 Tests grün; 12 weitere scheitern nur, weil in der Testumgebung FFmpeg fehlt.

| Baustein | Stand | Im Ernstfall erprobt |
| --- | --- | --- |
| Pipeline (verschieben, ordnen, umbenennen, zusammenfügen) | fertig | ja, mit Testmaterial der Panasonic V777 |
| YouTube-Upload (per Klick, immer zuerst privat) | fertig | laut Doku im Container gelaufen |
| Weboberfläche (Status, Turniere, Verlauf, Zeitschätzung) | fertig | teilweise |
| Archivierung und Auslagerung auf HDD | fertig, mit bekanntem Fehler | nein |
| Upload-Schnittstelle auf dem Server | fertig | ja, alle Endpunkte durchgespielt |
| Windows-Programm für Operatoren | fertig, nur Vorab-Versionen rc1 und rc2 | Upload lief an (ET01, Einzel, 29 Dateien), Freigabe nicht mehr getestet |
| Automatische Tests und Bau der `.exe` auf GitHub | fertig | ja |

## Baustellen und Risiken

Das grösste Risiko ist der fehlende Archiv-Fix: Ohne ihn archiviert das System einen leeren Ordner, und die Originalaufnahmen würden nach sieben Tagen gelöscht. Vor dem ersten echten Turnier muss er eingebaut sein.

- **Durchlauf nie bestätigt.** «Verifiziert» und «Freigeben» bis zum fertigen Video wurden nach dem ersten Upload nicht mehr durchgespielt.
- **Nichts auf `main`.** `main` steht auf dem 21. Mai 2026. Die NAS lief zuletzt auf einem Arbeits-Branch.
- **Kein Release.** Die finale Version 1 des Windows-Programms ist nicht freigegeben.
- **Turniere-Tab.** Einzel lässt sich in der Oberfläche nicht aktivieren, nur Doppel. Das Feld für die erwartete Kartenzahl fehlt im Formular.
- **Konfiguration auf der NAS.** Die Doppel-Konfiguration zeigte auf die HDD statt die SSD. Die Passwörter sind nicht rotiert.
- **Veraltete Doku.** Die Architektur-Beschreibung ist vom 19. Mai 2026 und nennt Dashboard und Archivierung als fehlend, obwohl beides gebaut ist.

So verteilt sich der Code auf die Branches:

| Branch | Eigene Commits | Inhalt | Vorschlag |
| --- | --- | --- | --- |
| `feat/ingest-label-discipline` | 44 vor `main` | Alles Aktuelle: Upload-Server, Windows-Programm, neue Oberfläche | Basis für `main` |
| `claude/wizardly-goodall-df2er` | 3 | Dieselben drei Server-Korrekturen wie oben, als Kopie | nach Abgleich löschen |
| `fix/archive-originals-from-work` | 1 | Archiv-Fix, Originale bleiben erhalten | einbauen |
| `hardening/invariants-and-config-validation` | 1 | Lehnt HDD-Pfade für Arbeitsdaten ab, dazu die festen Regeln als Dokument | einbauen |
| `claude/serene-fermi-pOUQb`, `feat/upload-staging-server`, `fix/ffmpeg-output-duration-verify` | 0 | Bereits im Hauptbranch enthalten | löschen |
| `claude/read-briefing-start-build-2wOz7`, `claude/m3-processing-estimates` | 33 und 7 | Frühe Arbeit vom Mai, vermutlich überholt | prüfen, dann löschen |

## Architektur heute

Alles läuft in einem einzigen Docker-Container auf der Synology DS1522+, erreichbar im Heimnetz über Port 8080. Der Container enthält Python, Flask als Webserver und FFmpeg.

Ablauf an einem Turnier:

1. Stand Juni 2026: Der Operator steckt die SD-Karten ein und startet das Windows-Programm. Es erkennt den Tisch am Namen der Karte (`E01` wird `ET01`), der Operator wählt Einzel oder Doppel.
2. Das Programm lädt nur die `.mp4`-Dateien in einen Zwischenordner auf der NAS und prüft Anzahl und Grösse.
3. Nach «Freigeben» wandert der Ordner in den Eingang der Disziplin.
4. Ein Wächter bemerkt den neuen Ordner und startet die Pipeline, sobald zehn Sekunden nichts mehr dazukommt.
5. Die Pipeline prüft den Speicherplatz, verschiebt die Dateien in den Arbeitsordner, teilt bei mehr als 24 Clips in Teile auf und fügt die Clips zu einem Video pro Tisch zusammen.
6. In der Weboberfläche siehst du die Vorschau der Titel und startest den YouTube-Upload per Klick. Jedes Video landet zuerst privat.
7. Danach werden die Daten archiviert und von der SSD auf die HDD ausgelagert.

Drei feste Regeln, die sich bewährt haben:

- **SSD für Arbeitsdaten.** Eingang, Arbeitsordner und Ausgabe liegen auf `/volume1/SDD`, die HDDs dienen nur dem Archiv.
- **Nie neu kodieren.** Die Clips werden nur aneinandergehängt. Das dauert Minuten statt Stunden.
- **Keine halben Dateien.** Jeder Schritt schreibt zuerst in eine temporäre Datei und benennt erst am Schluss um.

Weitere Merkmale:

- Einzel und Doppel laufen getrennt, je mit eigener Konfigurationsdatei und eigener Sperre.
- Daten liegen teils in einer SQLite-Datenbank (Turniere, Läufe, Uploads, Schätzungen), teils in einzelnen Status-Dateien.
- Das Login ist ein einzelnes, geteiltes Passwort.
- YouTube erlaubt mit dem Standard-Kontingent rund sechs Uploads pro Tag.

## Zielbild

Die fachliche Architektur bleibt, geändert wird der Betrieb. Die Blocker vom Juni kamen fast alle aus dem Betrieb, nicht aus dem Code: falscher Branch auf der NAS, abweichende Konfiguration, Rechteprobleme beim Aktualisieren.

| Thema | Damals | Vorschlag |
| --- | --- | --- |
| Hauptstand | Arbeits-Branches, NAS auf wechselndem Stand | `main` ist live, dazu ein Staging-Branch |
| Testen | direkt im produktiven System mit Test-Turnieren | zweiter Container auf der NAS mit eigenem Port, eigenen Ordnern und eigener Datenbank |
| Aktualisieren | `git pull` und Bauen auf der NAS | GitHub baut den Container, die NAS holt nur das fertige Abbild |
| Arbeitssteuerung | Übergabe-Dokument mit 590 Zeilen, zwei getrennte Claude-Instanzen | Paketübersicht und Bündelung wie in den anderen Projekten |
| Konfiguration | Dateien auf der NAS, die vom Repo abweichen können | Prüfung beim Start, der Container startet mit falschen Pfaden nicht |
| Datenhaltung | Datenbank und Status-Dateien gemischt | alles in der Datenbank, sobald ohnehin daran gearbeitet wird |
| Login | ein geteiltes Passwort | eigenes Login, später Anmeldung über das Meta-Cockpit |
| Überwachung | keine | Status-Schnittstelle für das übergeordnete Status-Cockpit |

Unverändert bleiben die drei festen Regeln und der manuelle Klick vor jedem YouTube-Upload. Das Windows-Programm wird nicht weiterentwickelt; sein Kern geht in die Upload-Box über, die im nächsten Abschnitt beschrieben ist.

## Upload-Box für die Operatoren

Die Operatoren laden künftig über eine kleine Box hoch statt über das Windows-Programm: Karten einstecken, Box an den Strom, der Rest läuft von selbst. Der erste Teil des Ablaufs muss ohne Michael funktionieren, weil er an den Turnieren nicht mehr vor Ort ist, und er muss narrensicher sein. Ein Turnier mit 24 Tischen an zwei Tagen ergibt 48 Karten.

### Hardware

| Teil | Wahl | Stand 29.12.2026 |
| --- | --- | --- |
| Rechner | Raspberry Pi 5 mit 8 GB, als Starter Kit mit 27-Watt-Netzteil und microSD-Karte | im Warenkorb bei Pi-Shop.ch |
| Kühler | Raspberry Pi Active Cooler | im Warenkorb bei Pi-Shop.ch |
| Anzeige | Raspberry Pi Touch Display 2, 7 Zoll | Bestellung bei Galaxus geplant |
| Gehäuse | Schutzgehäuse Waveshare PI5-CASE-TD2 für Display und Pi | im Warenkorb bei Pi-Shop.ch |
| Kartenleser | drei Kingston Workflow Station mit Platz für 24 SD-Karten, je mit eigenem Netzteil | vorhanden |
| USB-Verteiler | Raspberry Pi USB 3.0 Hub, vier Anschlüsse | im Warenkorb bei Pi-Shop.ch |
| Zwischenspeicher | externe SSD mit USB 3, mindestens 2 TB | vorhanden |
| Kabel | drei Kabel USB-A auf USB-C mit USB-3-Tempo, ein Netzwerkkabel | Bestellung bei Galaxus geplant |

Die SSD hängt direkt an einem schnellen (blauen) USB-Anschluss des Pi, der Verteiler mit den drei Docks am anderen.

### Ablauf

1. Der Operator steckt die Karten ein und hängt die Box an Strom und Netzwerk, in beliebiger Reihenfolge.
2. Die Box erkennt jede Karte an ihrem Namen: `ET01` ist Einzel, Tisch 1; `DT01` ist Doppel, Tisch 1.
3. Sie kopiert nur die `.mp4`-Dateien auf die SSD und prüft Anzahl und Grösse. Danach zeigt sie die Karte grün, und die Karte darf raus.
4. Jede geprüfte Karte kommt sofort in eine Warteschlange. Der Upload zur NAS läuft, während daneben weiter eingelesen wird.
5. Die NAS prüft jede Karte und übergibt sie der Pipeline, wie im Abschnitt Architektur beschrieben.
6. Michael sieht den Stand aus der Ferne, korrigiert bei Bedarf und startet den YouTube-Upload.

### Regeln

- **Zustand statt Reihenfolge.** Die Box prüft laufend, welche Karten stecken, ob Netz da ist und was offen ist. Sie verkraftet Karten vor oder nach dem Einschalten, einzeln oder alle zusammen, zu früh gezogene und doppelt eingesteckte Karten, spät eingestecktes Netzwerk und Stromausfall. Nach jedem Unterbruch macht sie dort weiter, wo sie war.
- **Der Kartenname gilt.** Stimmt er, fragt die Box nicht nach Disziplin oder Tisch. Kennt sie ihn nicht oder liegt für den Tisch schon eine andere Karte auf der NAS, lässt sie den Operator den Tisch wählen (Entscheid vom 02.01.2027). Eine falsche Zuordnung korrigiert Michael in der Weboberfläche, bevor das Video auf YouTube geht.
- **Unbekannte Karten gehen nicht verloren.** Eine Karte ohne passenden Namen wird auf die SSD kopiert und erst hochgeladen, wenn jemand am Touchscreen oder am Handy den Tisch gewählt hat.
- **Eine Oberfläche für alle.** Die Box hat eine Statusseite als Webseite. Der Touchscreen zeigt sie im Vollbild, dieselbe Seite ist übers Handy erreichbar, und die Box meldet ihren Stand an den Server.
- **Kabel zuerst.** Standard ist das Netzwerkkabel am Router. WLAN lässt sich über den Touchscreen einrichten.
- **Bestehendes übernehmen.** Auf der Box läuft Linux. Kartenerkennung, Wiederaufnahme nach Unterbruch und Upload stammen aus dem Kern des Windows-Programms. Die Upload-Schnittstelle der NAS bleibt unverändert.

### Zeitbedarf

Gerechnet mit rund 25 GB pro Karte und 1.2 TB pro Turnier; mit der Box selbst ist noch nichts gemessen. Das Kopieren von 24 Karten auf die SSD dauert rechnerisch 30 bis 45 Minuten. Der Upload hängt an der Upload-Rate des Anschlusses beim Operator:

| Upload-Rate | Dauer für 1.2 TB |
| --- | --- |
| 1 Gbit/s | rund 3 Stunden |
| 500 Mbit/s | rund 5 Stunden |
| 100 Mbit/s | gut 1 Tag |
| 50 Mbit/s | gut 2 Tage |

Tailscale begrenzt das Tempo zusätzlich: Ein PC im WLAN kam am 01.01.2027 über Tailscale auf 323 bis 390 Mbit/s, direkt auf 619 bis 665 Mbit/s. Im Heimnetz der NAS nimmt die Box darum den direkten Weg (Entscheid 01.01.2027). In einer Halle bremst meist deren Internet, nicht Tailscale.

Das Ziel, die Videos innert einer Woche online zu haben, ist in jedem dieser Fälle erreichbar.

### Vor dem Bau zu prüfen

- [ ] Erkennt der Pi die Kingston-Docks unter Linux und liest er die Kartennamen? Kingston nennt offiziell nur Windows und macOS.
- [ ] Laufen drei Docks am Verteiler stabil, auch mit je acht Karten?
- [ ] Wie schnell kopiert der Pi tatsächlich auf die vorhandene SSD?

## Vorgehen in Etappen

Jede Etappe ist für sich testbar und bringt das System in einen sauberen Zustand.

1. **Zusammenführen.** `feat/ingest-label-discipline` wird zu `main`, dazu der Archiv-Fix und die Pfad-Prüfung. Tests grün, Doku auf den heutigen Stand, alte Branches aufgeräumt. Keine neue Funktion.
2. **Hardware prüfen.** Die drei Tests aus dem Abschnitt Upload-Box, sobald Pi und Display geliefert sind.
3. **Upload-Box bauen.** In Paketen: Karten erkennen und auf die SSD kopieren, Upload zur NAS, Statusseite für Touchscreen und Handy, Fernwartung und Updates.
4. **Durchlauf bestätigen.** NAS auf `main` stellen, eine Karte vom Einstecken an der Box bis zum privaten YouTube-Video und zur Archivierung durchspielen.
5. **Betrieb umstellen.** Staging-Container auf der NAS einrichten, den Container von GitHub bauen lassen, Aktualisierung der NAS automatisieren. Paketübersicht anlegen.
6. **Lücken schliessen.** Turniere-Tab pro Disziplin mit Korrektur der Zuordnung, Feld für die erwartete Kartenzahl, Passwörter rotieren, Doppel-Konfiguration bereinigen.
7. **Anbinden.** Status-Schnittstelle für das Status-Cockpit und neues Login.

Etappe 1 bis 4 sind Voraussetzung für ein Turnier mit Aufnahme. Etappe 5 bis 7 können danach in beliebigem Tempo folgen. Etappe 1 und 3 werden in Claude Code umgesetzt.

## Ideen für später

- **Spielplan in der Beschreibung** (Michael Sätteli, 01.01.2027): Tisch, Disziplin und Turniertag sind bekannt. Aus der Turniersoftware liesse sich lesen, wer wann an welchem Tisch gespielt hat. Daraus entsteht für jedes Video eine Liste der Spiele mit Zeitmarken in der Beschreibung, einstellbar pro Turnier. Zu klären: woher die Spielzeiten kommen und wie genau sie sind, wie die Startzeit der Aufnahme dazu passt (Uhr der Kamera, Aufteilung nach 12 Stunden), die Grenze von 5000 Zeichen pro Beschreibung und ob Spielernamen öffentlich genannt werden dürfen.

## Offene Entscheide

- [ ] Wann ist das nächste Turnier, das aufgenommen werden soll? Das bestimmt den Termin für Etappe 1 bis 4.
- [x] Wie erreicht die Upload-Box die NAS von aussen? Nötig ist eine gesicherte Verbindung, die die Box selbst aufbaut, ohne Einstellungen am Router des Operators. **Entscheid 29.12.2026: Tailscale**, Zugriff nur auf den Relive-Port.
- [x] Wie meldet die Box ihren Stand an den Server? **Entscheid 29.12.2026: neuer Endpunkt `POST /api/box/status`**, `/api/upload/*` bleibt unverändert.
- [ ] Wo steht die Box: am Turnier, oder erst zuhause beim Operator?
- [ ] Bleibt das Windows-Programm als Notlösung verfügbar, bis die Box erprobt ist?
- [ ] Auf welchem Branch und mit welcher Konfiguration läuft die NAS heute?
- [ ] Reicht der Platz auf der SSD der NAS für einen Staging-Container neben dem Betrieb? Ein Einzel-Durchgang braucht rund 24 Karten zu je etwa 25 GB.
- [ ] Das Repo ist öffentlich. Soll es so bleiben, und darf das Container-Abbild ebenfalls öffentlich sein?
- [ ] Dürfen die zwei frühen Branches vom Mai nach einer Prüfung gelöscht werden?
- [ ] Login: vorerst eigenes Login in Relive, oder warten bis das Meta-Cockpit die Anmeldung übernimmt?
- [ ] Soll die Datenhaltung in Etappe 6 vereinheitlicht werden, oder erst bei Bedarf?
