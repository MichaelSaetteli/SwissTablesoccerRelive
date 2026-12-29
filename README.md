# Video-Pipeline NAS

[![CI](https://github.com/MichaelSaetteli/SwissTablesoccerRelive/actions/workflows/ci.yml/badge.svg)](https://github.com/MichaelSaetteli/SwissTablesoccerRelive/actions/workflows/ci.yml)

Halbautomatische Pipeline für Schweizer Tischfussball-Aufnahmen (Doppel und
Einzel) auf einer Synology DS1522+. Sie nimmt die Aufnahmen pro Tisch entgegen,
hängt die MP4s mit FFmpeg ohne Neukodieren zu einem Video zusammen, lädt sie
auf Knopfdruck zu YouTube hoch (immer zuerst privat) und archiviert die
Originale.

**Stand 29.12.2026:** Der Code ist zusammengeführt. Der ganze Weg von der
SD-Karte bis zum YouTube-Video und zum Archiv ist noch nie am Stück bestätigt.
Wie es weitergeht, steht in [docs/KONZEPT.md](docs/KONZEPT.md).

## Ablauf

```
SD-Karten
   |  Windows-Programm "STS-Upload" (HTTP), wird durch die Upload-Box abgeloest
   |  oder von Hand per SMB nach eingang_*/ETxx/
   v
Synology DS1522+ (ein Docker-Container)
   staging_*  -> Anzahl + Groesse pruefen -> Freigeben
   eingang_*  -> Watcher wartet, bis nichts mehr dazukommt
   work_*     -> aufteilen (>24 Clips), umbenennen in video_NNN.mp4
   output_*   -> ffmpeg concat (stream-copy), Dauer pruefen
   |
   v
Weboberflaeche (Port 8080 am NAS)
   Vorschau -> YouTube-Upload per Klick (privat) -> Archiv auf HDD
```

## Module

| Package | Verantwortung |
|---|---|
| `pipeline/` | FFmpeg-Engine, Config mit Pfad-Prüfung |
| `watcher/` | Folder-Watcher, Pipeline-Runner, Speicherplatz, Auslagerung, Speedtest |
| `web/` | Flask-Weboberfläche (Doppel, Einzel, Turniere, System) und JSON-API |
| `youtube/` | OAuth 2.0, Metadata-Builder, Resumable Upload, Playlists |
| `db/` | SQLite: Turniere, Läufe, Schätzungen, Upload-Karten |
| `archive/` | Archivierung mit SHA-256-Prüfung, Auslagerung SSD → HDD |
| `upload_staging/` | Server-Seite des Karten-Uploads |
| `upload_client/` | Windows-Programm für Operatoren, wird nicht weiterentwickelt |

## Dokumentation

| Datei | Inhalt |
|---|---|
| [docs/KONZEPT.md](docs/KONZEPT.md) | Konzept vom Dezember 2026: Etappen, Upload-Box, offene Entscheide |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Was der Code heute tut |
| [docs/INVARIANTS.md](docs/INVARIANTS.md) | Feste Regeln |
| [docs/DECISIONS.md](docs/DECISIONS.md) | Entscheide |
| [docs/TEST_STATUS.md](docs/TEST_STATUS.md) | Tests und ihr Stand |
| [docs/SESSION_HANDOFF.md](docs/SESSION_HANDOFF.md) | Übergabe zwischen Sitzungen |

## Deployment

Der Container ist für eine Synology DS1522+ (DSM 7.2+) gedacht. Vollständige
Installations-Anleitung: siehe **[INSTALL.md](INSTALL.md)**.

Quick-Start:

```bash
docker compose build
docker compose up -d
docker compose logs -f
```

Achtung: `eingang`, `work` und `output` müssen in **beiden** Configs auf
`/volume1/SDD/` zeigen. Zeigt eine davon auf eine HDD, startet der Container
nicht.

## Lokale Entwicklung

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt
pip install -r requirements-client.txt    # nur für die Tests des Windows-Programms
pytest                                    # braucht ffmpeg und ffprobe im PATH
WEB_PASSWORD=dev python -m web.app        # http://127.0.0.1:5000/
```

Google wird in den Tests nachgebildet, es braucht also kein YouTube-Konto.
FFmpeg ist echt: Die Tests in `tests/e2e/` und ein Teil der Web-Tests rufen es
auf. Massgebend ist der Lauf unter Linux auf GitHub; unter Windows scheitern
einige Tests wegen Pfaden und Dateisperren
([docs/TEST_STATUS.md](docs/TEST_STATUS.md)).

## Filename-Schema

```
{jahr} {sts_nummer} {tischnummer} {turniername} {disziplin} [{part}].mp4
2026   STS2          T01           Seetal        Doppel       (optional)
```

* `tischnummer` wird aus dem Ordnernamen abgeleitet (`ET01` -> `T01`)
* `part` ist optional; bei Splits (>24 MP4s in einem Ordner) wird er
  automatisch durch `Part 1`, `Part 2`, ... ersetzt

## YouTube-Quota

Standard: 10'000 Units/Tag, ein Upload kostet 1'600 Units (ca. 6 Videos/Tag).
Bei Bedarf in der Google-Cloud-Console eine Quota-Erhöhung beantragen.

## Lizenz

Proprietär / intern. Bei Fragen: <https://github.com/MichaelSaetteli/SwissTablesoccerRelive/issues>
