# CLAUDE.md — SwissTablesoccerRelive

## ⚠️ Für neue Claude-Sessions: bitte zuerst lesen

1. [`docs/SESSION_HANDOFF.md`](docs/SESSION_HANDOFF.md) — aktueller Stand, offene PRs, was als nächstes ansteht, Mistakes-not-to-repeat
2. [`docs/INVARIANTS.md`](docs/INVARIANTS.md) — Regeln die NICHT zur Diskussion stehen (Volume-Layout, Privacy-Default, Stream-Copy, ETxx-Konvention)

3. [`docs/KONZEPT.md`](docs/KONZEPT.md) — Konzept vom Dezember 2026: Etappen, Upload-Box, offene Entscheide

Danach erst loslegen — sonst werden Reibungspunkte aus früheren Sessions wiederholt (es gibt eine konkrete Liste in SESSION_HANDOFF §7).

## ⚠️ VOR JEDER ARCHITEKTUR- ODER KONFIGURATIONS-ENTSCHEIDUNG: [`docs/INVARIANTS.md`](docs/INVARIANTS.md) lesen.

Invarianten stehen **nicht zur Diskussion**. Wenn dir eine Invariante
„komisch" vorkommt, ist die Antwort: trotzdem einhalten, dann nachfragen.
Nicht: erst handeln, dann rationalisieren. Wenn der laufende Code einer
Invariante widerspricht, ist der Code der Fehler — nicht die Invariante.

**Häufigste Falle (mehrfach passiert):** Volume-Layout. SSD = `eingang/work/output`,
HDD = nur Archiv. Wenn eine Runtime-Config HDD-Pfade für `eingang` oder
`output` zeigt, ist die Config der Bug. Siehe INV-1.

---

## Projektübersicht

Swiss Tischfussball Relive-Plattform: halbautomatische Pipeline für
Tischfussball-Turnier-Aufnahmen. 1-2 TB Rohvideo (Doppel + Einzel) werden
auf einer Synology DS1522+ per Stream-Copy concateniert und über die
YouTube Data API in die Swisstablesoccer-Playlists hochgeladen.

Vollständige Architektur-Doku: [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md).
Fachliches Briefing: [`PROJEKT_BRIEFING.md`](PROJEKT_BRIEFING.md).

## Tech Stack

* **Python 3.9+** (auf der NAS 3.9, im Container 3.11-slim)
* **Flask 3** + **Waitress** WSGI-Server (Web-UI auf Port 5000 im Container)
* **watchdog** für Folder-Watcher (event-driven Quiescence-Detection)
* **FFmpeg** für Stream-Copy concat (kein Re-Encoding)
* **google-api-python-client** + **google-auth-oauthlib** für YouTube
* **SQLite** (`runs.db` neben den Configs) für Turniere, Läufe und Upload-Karten
* **pytest** für Tests (Zahlen und Stand: [`docs/TEST_STATUS.md`](docs/TEST_STATUS.md))
* **PySide6** nur für das Windows-Programm (`upload_client/ui/`), wird nicht weiterentwickelt
* **Docker** + **Container Manager** auf Synology DSM 7.2+
* Vanilla JS für das Frontend (kein Framework, ein einziger Poll alle 3 s)

## Coding-Konventionen

* Sprache im Code: **Englisch** (Variablen, Funktionen, Kommentare, Tests)
* Sprache in der UI: **Deutsch**, Schweizer-freundlich (kein `ß`, immer `ss`)
* Python-Einrückung: **4 Spaces** (PEP 8)
* JS/HTML/CSS-Einrückung: 2 Spaces
* Python-Dateinamen: **snake_case** (z.B. `merge_ffmpeg.py`)
  - Ausnahme: `MoveFiles.py` (Briefing-vorgegeben)
* JS/CSS/HTML-Dateinamen: kebab-case
* Type-Hints überall, `from __future__ import annotations` für 3.9-Kompat
* Atomare File-Writes: temp file + `os.replace`, fsync nur bei terminalen Wechseln

## Projektstruktur

```
pipeline/       FFmpeg-Engine + atomare File-Operationen + Config mit INV-1-Prüfung
watcher/        Folder-Watcher, Pipeline-Runner, Speicherplatz, Auslagerung, Speedtest
web/            Flask-Web-Interface (Tabs Doppel, Einzel, Turniere, System) + JSON-API
youtube/        YouTube Data API integration + OAuth 2.0
db/             SQLite: Turniere, Läufe, Steuerung, Schätzungen, Upload-Karten
archive/        Archivierung (SHA-256) + Auslagerung SSD -> HDD
upload_staging/ Server-Seite des Karten-Uploads (/api/upload/*)
upload_client/  Windows-Programm für Operatoren, wird durch die Upload-Box abgelöst
upload_box/     Upload-Box auf dem Raspberry Pi: Karten einlesen, an die NAS senden
scripts/        Ops-Tools: bench_io.sh (Hardware-Benchmark), Demo-Upload
tests/          pytest (kein Internet)
tests/e2e/      End-to-End-Tests (echtes FFmpeg, fake YouTube-Service)
docs/           KONZEPT, ARCHITECTURE, INVARIANTS, DECISIONS, SESSION_HANDOFF, TEST_STATUS, Anleitungen
config/         Beispiel-Configs (config_doppel.json, config_einzel.json)
.github/        GitHub Actions: Tests auf 3.9 + 3.11, Bau der Windows-.exe
```

## Wichtige Befehle

```bash
# Tests (ffmpeg + ffprobe müssen im PATH sein; für alle Client-Tests
# zusätzlich: pip install -r requirements-client.txt)
pytest                                 # alles
pytest tests/e2e/                      # nur die E2E-Tests mit echtem FFmpeg
# Unter Windows scheitern einige Tests aus Plattform-Gründen, siehe TEST_STATUS.

# Dev-Server (lokal, ohne Docker)
WEB_PASSWORD=dev python -m web.app     # http://127.0.0.1:5000/

# Bench-Skript auf der NAS
WORK_DIR=/volume1/SDD/bench bash scripts/bench_io.sh

# Container neu bauen + starten (auf der NAS)
docker compose build && docker compose up -d
docker compose logs -f video-pipeline

# Code-Qualität-Smoke (auch in CI)
python -c "import pipeline.config_loader, watcher.folder_watcher, web.app, youtube.youtube_uploader"
```

## Hinweise für Claude (und für Menschen, die hier reinkommen)

* Beim Schreiben von UI-Texten: kein `ß`, stattdessen `ss`
* Commits + PR-Beschreibungen auf Englisch (Code-Sprache)
* Vor `git commit`: `pytest` muss grün sein (massgebend ist Linux / GitHub Actions)
* Auf `main` kommt erst etwas nach Michaels «bitte deployen»
* `WEB_PASSWORD`, `WEB_SECRET_KEY` und `youtube_token.json` **niemals**
  ins Git einchecken — sind alle in `.gitignore` blockiert
* Status-Files (`status_*.json`, `upload_status_*.json`) sind Runtime-
  Artefakte und ebenfalls in `.gitignore`
* `from __future__ import annotations` in jeder Datei mit Type-Hints
  (sonst bricht 3.9-Kompatibilität)
* Privacy-Default für YouTube-Uploads: **immer `private`** — Operator
  schaltet manuell auf öffentlich im YouTube-Studio

## Constraints (NAS-spezifisch)

| Constraint | Detail |
|---|---|
| Port 5000+5001 blockiert | DSM-intern → Host nutzt **8080** |
| Container als root | uid-Mismatch mit Synology Shared Folders |
| 10'000 Units/Tag YouTube | ~6 Uploads/Tag mit Standard-Quota |
| Stream-Copy only | `ffmpeg -c copy`, kein Re-Encoding |
| 1-2 TB pro Turnier | I/O-bound → SSD für work_*, HDD für Archiv |

## Status-Überblick (Implementierungs-Roadmap)

Siehe Abschnitt 9 in [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md).
Kurz: Pipeline, Watcher, Web, YouTube-Modul, Archivierung und Karten-Upload
sind gebaut. Offen sind der bestätigte Durchlauf von der Karte bis zum Video
und zum Archiv, die Upload-Box und die Umstellung des Betriebs. Reihenfolge:
Etappen in [`docs/KONZEPT.md`](docs/KONZEPT.md).

**Vor jedem Auslagern archivieren.** Der Code hält Originale zurück, bis sie im
Archiv nachgewiesen sind (`services.originals_archived`). Diese Prüfung nicht
umgehen: Ohne sie löscht die Auslagerung (`tiering`) die einzige Kopie nach 7 Tagen.
Details: Abschnitt 8 in `docs/ARCHITECTURE.md`.

## Claude Code Instanzen

Beide Claude Code Instanzen sind eingerichtet und einsatzbereit:

| Instanz | Start | Arbeitsverzeichnis |
|---|---|---|
| **Laptop** | Terminal → `cc` → `1` | `C:\Users\saett\SwissTablesoccerReLive` |
| **NAS** | `ssh saetteli@192.168.1.159` → `cc` → `1` | `/volume1/SDD/projects/SwissTablesoccerRelive` |

### Aufgabenverteilung
- **NAS-Instanz** → Docker, Logs, Live-System, Pipeline-Dateien, `.env`-Konfiguration
- **Laptop-Instanz** → Git-Operationen, Windows-Skripte, lokale Entwicklung, SSH-Befehle zur NAS

Beide Instanzen teilen dasselbe GitHub-Repo — Änderungen via `git pull`/`git push` synchronisieren.
