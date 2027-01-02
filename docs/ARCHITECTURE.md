# SwissTablesoccerRelive — Architecture

Stand: 29.12.2026, nach dem Zusammenführen aller Arbeits-Branches (Etappe 1 aus
[`KONZEPT.md`](KONZEPT.md)). Beschrieben ist, was der Code heute tut. Was auf der
NAS tatsächlich läuft, ist hier nicht geprüft.

This document is the source of truth for what currently exists in the
code and what is still on the roadmap. If something is documented here
that does not match the code, the **code is wrong** — open an issue.

---

## 1. High-level data flow

```
   Windows-Programm "STS-Upload"            von Hand per SMB
   (wird durch die Upload-Box abgeloest)    (ETxx-Ordner kopieren)
              |                                      |
              | HTTP /api/upload/*                   |
              v                                      |
   staging_<disziplin>/<card_uuid>/  (SSD)           |
              | Anzahl + Groesse geprueft,           |
              | "Freigeben" = atomarer Rename        |
              +------------------+-------------------+
                                 v
+--------------------------------------------------------------------+
| DS1522+ Docker-Container "video-pipeline"                          |
|                                                                    |
|  /volume1/SDD/eingang_doppel/ETxx/    /volume1/SDD/eingang_einzel/ |
|        |                                                           |
|        v  watcher.folder_watcher (watchdog Observer, Quiescence    |
|        v  via single-shot Timer auf quiet_seconds nach letztem     |
|        v  Event)                                                   |
|        v                                                           |
|  watcher.pipeline_runner.run_pipeline(config):                     |
|    1. detect_folders(eingang)                                      |
|    2. check_disk_space(folders, output)   <- abort vor Move        |
|    3. _step_move(folders -> work)         <- atomarer os.rename    |
|    4. organize_folders.split_folder (max. 12 h, nur neue Karten)   |
|    5. rename_mp4.rename_folder                                     |
|    6. merge_ffmpeg.merge_all(folders, config)                      |
|       - ThreadPoolExecutor(max_workers)                            |
|       - ffmpeg -f concat -c copy ".name.partial.mp4" -> rename     |
|       - Dauer des Ergebnisses gegen Summe der Clips pruefen        |
|       - per-folder stderr -> /logs/ffmpeg_*_<ts>.log               |
|                                                                    |
|  /volume1/SDD/work_<disziplin>/      <- temporaer waehrend Run     |
|  /volume1/SDD/output_<disziplin>/    <- fertige Match-Videos       |
|                                                                    |
|  Status: /volume1/SDD/video-pipeline-config/status_<disziplin>.json|
|          (atomar geschrieben, fsync nur bei terminalen Wechseln)   |
|                                                                    |
|  Datenbank: .../video-pipeline-config/runs.db (SQLite)             |
|          Turniere, Laeufe, Phasen, Archive, Upload-Karten          |
|                                                                    |
|  Web (Flask + Waitress, Port 5000 im Container, 8080 am Host):     |
|    Tabs Doppel, Einzel, Turniere, System - Endpunkte siehe Kap. 3  |
|                                                                    |
|  YouTube-Upload (Option C - halbautomatisch):                      |
|    - metadata_builder    Title/Description aus Templates           |
|    - oauth_setup         Token laden + refresh                     |
|    - youtube_uploader    resumable upload + playlist anlegen       |
+--------------------------------------------------------------------+
        |
        |  YouTube Data API v3 (10'000 units/Tag, 1'600 / Upload)
        v
+--------------------------------------------------------------------+
| youtube.com - Playlists "STS <Turnier> Doppel" / "Einzel"          |
+--------------------------------------------------------------------+

Danach, von Hand im Tab System: Archivieren auf /volume2 (Kap. 8).
```

---

## 2. Code layout

| Paket | Zweck | Wichtigste Files |
|---|---|---|
| `pipeline/` | FFmpeg-Engine (reine I/O + subprocess) | `MoveFiles.py`, `organize_folders.py`, `rename_mp4.py`, `merge_ffmpeg.py`, `config_loader.py`, `status_file.py` |
| `watcher/` | Folder-Watcher, Orchestrator, Hintergrund-Aufgaben | `folder_watcher.py`, `pipeline_runner.py`, `status.py`, `storage_watcher.py`, `tiering_scheduler.py`, `speedtest.py` |
| `web/` | Flask Web-Interface | `app.py` (factory + routes), `services.py`, `auth.py`, `templates/`, `static/` |
| `youtube/` | YouTube Data API integration | `metadata_builder.py`, `oauth_setup.py`, `upload_status.py`, `upload_history.py`, `youtube_uploader.py` |
| `db/` | SQLite: Turniere, Läufe, Steuerung, Schätzungen, Upload-Karten | `schema.py`, `tournaments.py`, `runs.py`, `control.py`, `estimates.py`, `uploads.py` |
| `archive/` | Archivierung mit SHA-256-Prüfung, Auslagerung SSD → HDD | `archiver.py`, `tiering.py` |
| `upload_staging/` | Server-Seite des Karten-Uploads | `paths.py`, `manifest.py`, `atomic_handoff.py`, `service.py` |
| `upload_client/` | Windows-Programm für Operatoren, wird durch die Upload-Box abgelöst. Der Kern ohne `ui/` ist Grundlage der Box. | `card_identity.py`, `card_scanner.py`, `manifest.py`, `upload_engine.py`, `upload_manager.py`, `state_store.py`, `ui/` |
| `scripts/` | Ops helpers | `bench_io.sh`, `prepare_card.py` (überholt), `sts_upload_demo.py`, `sts_upload_gui.py` |
| `tests/` | pytest | siehe [`TEST_STATUS.md`](TEST_STATUS.md) |

---

## 3. Web-Endpoints

**Fast alle `/api/*` und `/download/*` Routen erfordern den `<discipline>` Pfad-Parameter**, Aufrufe ohne ihn (z.B. `GET /api/state`) liefern 404. Ausnahmen sind `/api/storage`, `/api/box/status` und der Karten-Upload unter `/api/upload/*`.

`<discipline>` ist immer entweder `Doppel` oder `Einzel` (case-sensitive). Andere Werte → 404 `{"error":"unknown discipline"}`.

### Auth + UI

| Methode | Pfad | Auth | Antwort | Zweck |
|---|---|---|---|---|
| GET | `/login` | public | 200 HTML | Login-Formular |
| POST | `/login` | public | 302 → `/` oder 200 mit Fehlermeldung | Authentifizierung (form: `username`, `password`) |
| GET | `/logout` | login | 302 → `/login` | Session löschen |
| GET | `/` | login | 200 HTML | Hauptseite mit den Tabs Doppel, Einzel, Turniere und System |
| GET | `/favicon.ico` | public | 204 | Stub (kein Icon mitgeliefert) |

### API (JSON)

| Methode | Pfad | Auth | Antwort | Zweck |
|---|---|---|---|---|
| GET | `/api/state/<discipline>` | login | 200 `{pipeline, upload, files}` | Combined Status-Poll (UI-Polling alle 3s) |
| POST | `/api/run/<discipline>` | login | 202 `{status, discipline}` / 409 | Pipeline manuell auslösen |
| GET | `/api/upload-preview/<discipline>` | login | 200 `{files[], quota_hint, total, pending, has_work, playlist, playlist_exists, warnings[]}` | Vorschau Titel, Beschreibung und Playlist, schon hochgeladene Videos, Warnungen, YouTube-Quota |
| POST | `/api/upload-again/<discipline>` | login | 200 Vorschau | Hochgeladenes Video für einen weiteren Upload vormerken `{file, again}`, startet nichts |
| POST | `/api/upload/<discipline>` | login | 202 `{status, discipline}` / 409 | Upload-Batch starten |
| GET | `/api/filename-config/<discipline>` | login | 200 `{jahr, sts_nummer, turniername, disziplin, part}` | Aktuelle Konstanten |
| POST | `/api/filename-config/<discipline>` | login | 200 (aktualisierte Werte) | Konstanten persistieren |
| GET | `/api/youtube-config/<discipline>` | login | 200 (YouTube-Metadaten) | Aktueller YT-Config-Block |
| POST | `/api/youtube-config/<discipline>` | login | 200 (aktualisierte Werte) | YT-Config persistieren |

### Turniere, Steuerung, Archiv (JSON)

Alle mit Login. `<d>` = `<discipline>`.

| Methode | Pfad | Zweck |
|---|---|---|
| GET / POST | `/api/tournaments/<d>` | Turniere auflisten / anlegen |
| PATCH | `/api/tournaments/<d>/<id>` | Turnier ändern, auch `expected_cards_doppel` / `expected_cards_einzel` |
| POST | `/api/tournaments/<d>/<id>/activate` | Turnier für diese Disziplin aktiv setzen |
| GET | `/api/history/<d>` | Verlauf der Läufe |
| POST | `/api/pipeline/<d>/pause`, `/resume` | Pipeline anhalten / fortsetzen |
| GET | `/api/pipeline/<d>/control` | Ist die Pipeline angehalten? |
| GET / PATCH / POST | `/api/jobs/<d>`, `/<run_id>`, `/<run_id>/restart`, `/bulk-restart` | Läufe auflisten, priorisieren, neu starten |
| GET | `/api/storage` | Speicherplatz der Volumes |
| GET / POST | `/api/box/status` | Stand der Upload-Box: letzte Meldung lesen / melden (nur Datei, keine DB) |
| POST | `/api/tiering/<d>`, `/api/tiering/<d>/sweep` | Auf HDD auslagern / Abgelaufenes löschen |
| POST | `/api/archive/<d>/plan`, `/execute` | Archiv planen / ausführen |
| GET | `/api/archives/<d>` | Archiv-Verlauf |

### Karten-Upload (JSON, Multipart)

Vertrag zwischen Server und Upload-Client. Die Upload-Box nutzt ihn unverändert.
Beispiele: [`UPLOAD_CLIENT_HOWTO.md`](UPLOAD_CLIENT_HOWTO.md).

| Methode | Pfad | Zweck |
|---|---|---|
| GET | `/api/upload/active-tournament` | Aktives Turnier und erwartete Kartenzahl pro Disziplin |
| POST | `/api/upload/start` | Karte anmelden, Zwischenordner anlegen |
| POST | `/api/upload/<card_id>/chunk` | Eine Datei pro Aufruf |
| POST | `/api/upload/<card_id>/finish` | Anzahl und Grösse prüfen, auf Wunsch gleich freigeben |
| POST | `/api/upload/release` | Freigeben: atomarer Rename in den Eingang |
| POST | `/api/upload/<card_id>/reopen` | Fehlgeschlagene Karte weiterführen |
| POST | `/api/upload/<card_id>/cancel` | Abbrechen |
| GET | `/api/upload/status` | Stand aller Karten |

Nicht verwechseln: `POST /api/upload/<discipline>` startet den **YouTube**-Upload.

### Downloads

| Methode | Pfad | Auth | Antwort | Zweck |
|---|---|---|---|---|
| GET | `/download/<discipline>/<filename>` | login | 200 (file stream) / 404 | Einzelne Output-Datei |
| GET | `/download/<discipline>/all.zip` | login | 200 (ZIP stream) / 404 | Alle Output-Dateien als ZIP |

Path-Traversal ist auf Service-Ebene blockiert (`services.resolve_output_file`); `../` → 404.

### Auth-Verhalten

`auth.login_required` unterscheidet:

- Browser-Anfragen (`/`, `/login`, …) → 302 Redirect nach `/login`
- API + Download (`/api/*`, `/download/*`) → 401 Status

---

## 4. Pipeline-Phasen

Jeder Run für eine Disziplin durchläuft fünf Phasen. Die State-Machine ist in `watcher.status.State`.

| State | Was passiert | Input | Output |
|---|---|---|---|
| `idle` | Watcher aktiv, kein Run läuft | — | — |
| `detecting` | Quiescence-Trigger ausgelöst, Folder-Scan | `eingang/ETxx/` | Liste der erkannten Ordner |
| `moving` | `move_path` von eingang → work | `eingang/ETxx/` | `work/ETxx/` |
| `organizing` | Karten über 12 h aufteilen: volle 12 h, der Rest kürzer | `work/ETxx/` mit z. B. 28 h | `work/ETxx_1/`, `ETxx_2/` à 12 h, `ETxx_3/` mit 4 h |
| `renaming` | MP4s in `video_001.mp4`, `video_002.mp4`, … umbenennen | `work/ETxx/*.mp4` | `work/ETxx/video_NNN.mp4` |
| `merging` | FFmpeg concat (`-f concat -c copy`), parallel, danach Dauer-Prüfung | `work/ETxx/video_*.mp4` | `output/<schema>.mp4` |
| `done` | Erfolgreich, alle Files in output/ | — | — |
| `error` | FFmpeg failed oder Disk-Full | — | Fehlertext + Log-Pfad |

**Pre-flight vor Move**: `check_disk_space(folders, output)` — verweigert den Run wenn `output_dir` nicht ≥ 1.05 × Σ Input-Bytes frei hat. Inputs bleiben dann unangetastet in `eingang/`.

**Output-Filename-Schema** (siehe `pipeline.config_loader.build_output_filename`):

```
{jahr} {sts_nummer} {tischnummer} {turniername} {disziplin} [{part}].mp4
2026   STS2          T01           Seetal        Doppel       (Part 1)
```

- `{tischnummer}` wird aus dem Ordnernamen extrahiert: `ET01` → `T01`
- Bei Splits (über 12 h) überschreibt das automatische `(Part 1)`, `(Part 2)`, … das konfigurierte `part`-Feld
- Leere Konstanten werden gefiltert (kein doppeltes Whitespace)

**Atomare Output-Writes**: FFmpeg schreibt nach `.<stem>.partial.mp4`. Erst wenn `returncode==0` ist und die Dauer stimmt, wird per `os.replace` umbenannt. Crash mitten im Merge → kein korrupter `final-name.mp4` in `output/`.

**Dauer-Prüfung**: FFmpeg kann bei beschädigten Clips abbrechen und trotzdem `returncode 0` melden. `verify_output_duration` vergleicht darum die Dauer des Ergebnisses mit der Summe der Clips (Toleranz 1 %, mindestens 1 s). Lässt sich die Dauer mit `ffprobe` nicht bestimmen, wird nicht blockiert.

**Per-Folder FFmpeg-Log**: `<logs>/ffmpeg_<discipline>_<folder>_<ts>.log` enthält die volle stderr-Ausgabe inklusive aufgerufenem Kommando. Auf der NAS: `/volume3/HDD11TB/pipeline_logs/`.

---

## 5. Folder-Watcher (event-getrieben)

`watcher.folder_watcher.FolderWatcher`:

1. `watchdog.Observer` registriert `EingangHandler` auf `eingang/<discipline>/`.
2. Jedes Filesystem-Event (Create/Modify/Move) triggert `_on_event()`.
3. `_on_event()` cancelt einen offenen `threading.Timer` und scheduled einen neuen für `quiet_seconds` Sekunden (Default 10 s).
4. Wenn der Timer abläuft (= keine neuen Events für `quiet_seconds`), startet er `check_and_trigger()` in einem eigenen Daemon-Thread.
5. `check_and_trigger()` ruft `pipeline_runner.run_pipeline(config)` auf.
6. Bei `PipelineRunError` (z.B. "already running") wird der Fehler im Status-Log notiert und der Trigger ignoriert.

**Vorteile gegenüber Polling**: 0 % Idle-CPU, sofortige Reaktion ohne Polling-Latenz. **Test-Hook**: `check_and_trigger` ist `public`, Tests rufen es ohne watchdog auf.

---

## 6. YouTube-Upload (Option C — halbautomatisch)

```
output/*.mp4
   |
   v  metadata_builder.build_upload_batch(config, files)
   v    - safe_format Placeholders: {turniername} {disziplin} {datum}
   v      {ort} {kamera} {nummer}
   v    - 1..N VideoMetadata Objekte
   |
   v  Web-UI zeigt Vorschau (Titel + Quota-Hint: 1'600 Units / Upload,
   |  10'000 Units / Tag = max. ~6 Videos)
   |
   v  Operator klickt "Upload starten" -> POST /api/upload/<discipline>
   |
   v  youtube_uploader.upload_batch(service, config, writer):
   v    1. upload_history: schon hochgeladene Videos ueberspringen
   v    2. _resolve_playlist  (neu anlegen, weiterverwenden oder bestehende ID)
   v    3. fuer jede fehlende Datei:
   v       - upload_video (resumable, progress_callback)
   v       - record_video (sofort, vor allem anderen)
   v       - add_to_playlist (falls Playlist gesetzt)
   v    4. UploadStatusWriter.finish() bzw. fail()
   |
   v  YouTube Data API v3 -> Playlist + Videos (alle privat by default)
```

**Überspringen und Weitermachen** (in `youtube.upload_history`): `uploaded_videos_<disziplin>.json` hält fest, welche Videos auf YouTube sind, und überlebt die einzelnen Läufe.

- Ein Video gilt als hochgeladen, wenn **Name und Grösse** stimmen. Wird ein Tisch mit mehr Karten neu zusammengefügt, geht das neue Video hoch, mit Warnung in der Vorschau.
- Nach einem Abbruch oder am nächsten Tag geht es beim ersten fehlenden Video weiter. Fehlt einem Video nur die Playlist, wird das nachgeholt.
- «Neu anlegen» erstellt pro Turnier und Titel **eine** Playlist. Spätere Läufe verwenden sie weiter, ausser sie wurde auf YouTube gelöscht.
- «Nochmals hochladen» in der Vorschau merkt ein Video für einen weiteren Upload vor. Das bisherige bleibt auf YouTube.
- Ist die Liste nicht lesbar, wird **nichts** hochgeladen. Sie gilt nie stillschweigend als leer.
- Grenzen: Löscht jemand ein Video auf YouTube oder wechselt der Kanal, weiss die Liste nichts davon, dann hilft «Nochmals hochladen». Bricht die Verbindung genau zwischen dem letzten Byte und der Antwort von YouTube ab, kann ein Video trotzdem doppelt ankommen.

**OAuth-Flow** (in `youtube.oauth_setup`):

- **Setup-Phase (einmalig)**: `run_setup_flow(client_secrets, token_path)` öffnet einen lokalen Browser. Da die DS1522+ keinen Browser hat, **muss dieser Schritt auf einem Laptop ausgeführt werden**. Das resultierende `youtube_token.json` wird per `scp` auf die NAS in den Config-Dir kopiert.
- **Runtime**: `load_credentials(token_path)` liest das Token; abgelaufene Access-Tokens werden automatisch via Refresh-Token erneuert und das aktualisierte JSON wird zurückgeschrieben (atomar).

**API Scopes** (siehe `youtube.oauth_setup.SCOPES`):

```python
SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",  # Video hochladen
    "https://www.googleapis.com/auth/youtube",          # Playlists verwalten
]
```

**Privacy-Default**: alle Uploads gehen mit `privacyStatus: "private"` ins YouTube Studio. Der Operator gibt sie dort manuell frei. Das schützt vor versehentlichen Live-Veröffentlichungen.

---

## 7. Persistenz-Layout (auf der NAS)

```
/volume1/SDD/
├── projects/SwissTablesoccerRelive/      Git-Repo
├── video-pipeline-config/
│   ├── config_doppel.json                  Pfade + Konstanten + YT-Config
│   ├── config_einzel.json
│   ├── status_doppel.json                  PipelineStatus (atomar)
│   ├── status_einzel.json
│   ├── upload_status_doppel.json           UploadStatus (atomar)
│   ├── upload_status_einzel.json
│   ├── uploaded_videos_doppel.json         Liste der Videos auf YouTube (nicht löschen)
│   ├── uploaded_videos_einzel.json
│   ├── runs.db                             SQLite (Turniere, Läufe, Archive, Upload-Karten)
│   └── youtube_token.json                  OAuth-Token (NICHT im Git!)
├── staging_doppel/                       Zwischenordner des Karten-Uploads
├── staging_einzel/
├── eingang_doppel/                       Eingang (Freigabe oder SMB)
├── eingang_einzel/
├── work_doppel/                          Originale nach dem Move (bleiben nach dem Run hier)
├── work_einzel/
├── output_doppel/                        Fertige Match-Videos
└── output_einzel/

/volume3/HDD11TB/pipeline_logs/           FFmpeg-Stderr-Logs (per-merge)

/volume2/HDD12TB/archiv/                  Langzeit-Archiv nach YouTube-Upload
└── YYYY-MM-Turniername/
    ├── eingang_<disziplin>/              Nur falls ein Lauf vor dem Move abbrach
    ├── work_<disziplin>/                 Originalaufnahmen
    ├── output_<disziplin>/               Fertige Videos
    └── archiv_meta.json
```

Wichtig: Die `status_*.json` und `upload_status_*.json` liegen **neben** der Config (`<source_path>.parent`). Der Pfad ergibt sich aus `VIDEO_PIPELINE_DATA_DIR`.

**Pfad-Prüfung (INV-1):** `config_loader._validate_volume_layout` lehnt jede Config ab, deren `eingang`, `work` oder `output` auf `/volume2/` oder `/volume3/` liegt. Der Fehler wird beim Start nicht abgefangen: Ist **eine** der beiden Configs falsch, startet der ganze Container nicht, auch die andere Disziplin und die Weboberfläche fehlen dann.

---

## 8. Archivierung und Auslagerung

Zwei getrennte Wege von der SSD auf die HDD. Beide kopieren zuerst, vergleichen SHA-256 und löschen die Quelle erst, wenn **alle** Dateien stimmen.

| | Archivieren (`archive/archiver.py`) | Auslagern (`archive/tiering.py`) |
|---|---|---|
| Auslöser | von Hand im Tab System | von Hand, oder automatisch nach dem YouTube-Upload (`tiering.auto_enabled`) |
| Umfang | `eingang`, `work`, `output` der Disziplin | `work`, `output` der Disziplin |
| Ziel | `archive_root`, vorgeschlagen `/volume2/HDD12TB/archiv` | `tiering.staging_root` |
| Aufbewahrung | dauerhaft | wird nach `tiering.retention_days` (Vorgabe 7) **gelöscht** |

Die Originale liegen nach dem Lauf in `work_<disziplin>/`. Seit dem Archiv-Fix (`services._archive_sources_for`) nimmt das Archiv sie mit.

**Reihenfolge: zuerst archivieren, dann auslagern.** Der Code erzwingt das seit dem 29.12.2026:

- **Auslagern:** Originale (`work`) bleiben auf der SSD, bis jede einzelne Datei im bestätigten Archiv liegt (`services.originals_archived`). Die fertigen Videos (`output`) werden trotzdem verschoben. Das gilt auch für `tiering.auto_enabled`; die Karte «Speicher» zeigt den Grund an.
- **Löschen nach der Frist:** Enthält ein ausgelagerter Ordner Originale ohne bestätigtes Archiv, bleibt der ganze Ordner liegen und wird in der Karte «Speicher» genannt. Das schützt auch Ordner, die vor dieser Änderung ausgelagert wurden. Sie bleiben, bis jemand sie von Hand ins Archiv bringt; das Archivieren selbst liest nur die SSD.
- **Bestätigt** heisst: Der letzte Archiv-Lauf für dieses Turnier, diese Disziplin und diesen Archiv-Ordner endete mit `done`, alle Dateien wurden geprüft, und im Archiv liegt zu jedem Original eine Datei mit gleichem Pfad, gleicher Grösse und gleichem Zeitstempel. Der Status allein genügt nicht: Das Archiv könnte nur Videos enthalten, oder es kamen danach Karten dazu. SHA-256 wird beim Archivieren geprüft, nicht nochmals beim Löschen.
- **Archive ohne Disziplin** (Einträge von vor dieser Änderung) und Archive innerhalb von `tiering.staging_root` zählen nicht als bestätigt. Im Zweifel bleibt alles liegen.
- **Leeres Archiv:** Ein Plan mit 0 Dateien endet mit `error`, legt keinen Ordner an, und das Turnier gilt nicht als archiviert.
- **Sperre:** `/api/archive/<d>/execute` antwortet mit 409, solange die Disziplin verarbeitet oder hochlädt.

Nach dem Archivieren mit `auto_enabled` werden zurückgehaltene Originale nicht von selbst nachgezogen. In der Vorgabe löscht das Archivieren sie ohnehin von der SSD; sonst «Auf HDD verschieben» drücken.

**Nichts im Archiv wird überschrieben.** Liegen im Turnier-Ordner schon andere Dateien mit gleichem Namen (z. B. `ET01/video_001.mp4` vom Vortag), kommt der ganze Lauf in einen eigenen Ordner `<Ordner>_2`, `_3` und so weiter. Der Plan sagt das vor dem Start. Gleiche Dateien nochmals oder zusätzliche Tische bleiben im bisherigen Ordner. Kopiert wird zuerst nach `<Datei>.partial`; der richtige Name entsteht erst nach der SHA-256-Prüfung. Liegt am Ziel schon etwas, wird der Inhalt verglichen: gleich heisst archiviert, anders heisst Fehler. Das Auslagern nutzt denselben Weg.

---

## 9. Implementierungs-Status

| Bereich | Status |
|---|---|
| Pipeline (Move, Organize, Rename, Merge, Dauer-Prüfung) | ✅ mit echtem Material der Panasonic V777 gelaufen |
| Folder-Watcher, Pipeline-Runner, Pause, Neustart ab Phase | ✅ |
| Pfad-Prüfung INV-1 beim Laden der Config | ✅ neu auf diesem Stand |
| Weboberfläche: Status, Verlauf, Zeitschätzung, Speicherplatz, Internet-Tempo | ✅ |
| Turniere-Tab | ⚠️ Einzel lässt sich nicht aktivieren, Feld für die erwartete Kartenzahl fehlt (beides nur über die API) |
| YouTube-Upload | ✅ laut Übergabe-Dokument im Container gelaufen |
| Archivierung inkl. Originale | ✅ Code und Tests, ⚠️ Lücken siehe Kap. 8, noch nie mit echtem Material |
| Auslagerung auf HDD und Aufbewahrungsfrist | ✅ Code und Tests, noch nie mit echtem Material |
| Karten-Upload, Server-Seite | ✅ alle Endpunkte gegen die NAS durchgespielt |
| Windows-Programm STS-Upload | ⛔ wird nicht weiterentwickelt, nur rc1 und rc2 |
| Upload-Box (Raspberry Pi) | ❌ geplant, siehe [`KONZEPT.md`](KONZEPT.md) |
| Durchlauf Karte → Freigabe → Video → Archiv | ❌ nie am Stück bestätigt (Etappe 4) |
| GitHub Actions: Tests, `.exe`-Bau | ✅ |
| Staging-Umgebung, fertiges Container-Abbild | ❌ Etappe 5 |

---

## 10. Wichtige Constraints

| Constraint | Detail |
|---|---|
| **Port 5000+5001 belegt** | DSM blockt diese auf der DS1522+ → Host nutzt 8080, im Container weiter 5000 |
| **Container als root** | uid-Mismatch zwischen Docker-User (1000) und Synology-Shared-Folder-Ownership |
| **Kein Auto-Upload** | YouTube-Upload nur nach manuellem Klick auf "Upload starten" |
| **Privacy default private** | Alle Uploads sind im YT Studio sichtbar, Operator gibt manuell frei |
| **Stream-Copy** | FFmpeg `-c copy` — kein Re-Encoding, I/O-bound, CPU-minimal |
| **Per-Disziplin-Locks** | `pipeline_runner._run_locks` und `youtube_uploader._upload_locks` — Doppel und Einzel laufen parallel, gleicher Run zweimal lösen `*Error("already running")` aus |
| **`from __future__ import annotations`** | Type-Hints sind lazy strings → Python 3.9+ läuft auch ohne Docker |

---

## 11. Wichtige Befehle

```bash
# Tests
pytest                                  # alle Tests, brauchen FFmpeg im PATH

# Lokaler Dev-Server (kein Docker)
WEB_PASSWORD=dev python -m web.app      # http://127.0.0.1:5000/

# Bench auf der NAS
WORK_DIR=/volume1/SDD/bench bash scripts/bench_io.sh

# Container neu bauen + starten (auf der NAS)
docker compose build && docker compose up -d
docker compose logs -f video-pipeline   # live tail
```
