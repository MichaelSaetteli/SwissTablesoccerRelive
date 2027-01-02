# Test-Status

Stand: 29.12.2026, Branch `fix/archive-before-tiering` (Schutz der Originale vor
dem Löschen), samt Upload-Box aus `main`.

## Ergebnis

Insgesamt **759 Tests**, davon 5 End-to-End-Tests mit echtem FFmpeg.

| Umgebung | Ergebnis |
|---|---|
| GitHub Actions, Linux, Python 3.11 (wie im Container), mit FFmpeg | 676 grün, 0 rot, 34 nicht gelaufen (24 ohne PySide6, 10 der Box brauchen root und laufen im eigenen Job) |
| GitHub Actions, Linux, Python 3.9, mit FFmpeg | 676 grün, 0 rot, 34 nicht gelaufen (24 ohne PySide6, 10 der Box brauchen root und laufen im eigenen Job) |
| Lokal, Windows 11, Python 3.13, mit FFmpeg und PySide6 | 681 grün, 12 rot aus Plattform-Gründen (unten), 17 der Box nur unter Linux |

Die 24 Tests der Programmoberfläche (`test_client_ui.py`,
`test_client_dcim_dialog.py`) laufen auf GitHub nicht, weil dort PySide6 fehlt.
Sie sind lokal gelaufen.

Die 12 Tests, die im Juni mangels FFmpeg rot waren (`test_restart_flow.py`,
`test_m2_api.py`, `test_dashboard_api.py`), laufen jetzt mit echtem FFmpeg und
sind grün.

## Rot unter Windows aus Plattform-Gründen

Kein Fehler im Produkt: Der Server läuft nur unter Linux. Elf der zwölf sind auf
GitHub grün, der eine aus `test_client_ui.py` läuft dort nicht mit.

| Tests | Grund |
|---|---|
| `test_client_manager.py` (5), `test_client_ui.py` (1) | Die Tests spielen Karten als Ordner `E01` nach. Unter Windows liest der Code den echten Namen des Laufwerks. Mit der Linux-Leseart sind alle 34 Tests der zwei Dateien auch unter Windows grün. |
| `test_upload_paths.py` (2), `test_upload_service.py` (1), `test_config_loader.py` (1) | Die Tests prüfen `/volume2/...`; Windows macht daraus `\volume2\...`. |
| `test_web_app.py::test_upload_endpoint_uses_injected_runner` | Windows sperrt die Status-Datei, während sie gelesen wird. Hängt vom Zeitpunkt ab. |
| `test_app_main.py::test_resolve_data_dir_falls_back_to_repo_config` | Verlangt, dass der Ordner genau `SwissTablesoccerRelive` heisst. Scheitert in jeder Arbeitskopie mit anderem Namen. |

## Tests laufen lassen

```bash
pip install -r requirements.txt -r requirements-dev.txt -r requirements-client.txt
pytest                      # alles, braucht ffmpeg und ffprobe im PATH
pytest tests/e2e/           # nur End-to-End
```

Ohne Bildschirm zusätzlich `QT_QPA_PLATFORM=offscreen` setzen.

## Was läuft wo

| Test-Typ | Was getestet | Braucht | Auf GitHub? |
|---|---|---|---|
| Unit (`tests/test_*.py`) | Module einzeln, YouTube nachgebildet, FFmpeg teils nachgebildet, teils echt | FFmpeg für `test_restart_flow`, `test_m2_api`, `test_dashboard_api` | ja, bei jedem Push |
| E2E (`tests/e2e/`) | ganze Pipeline und Upload-Ablauf | FFmpeg, Testclip im Repo (17 KB) | ja, bei jedem Push |
| Oberfläche des Windows-Programms | Fenster ohne Bildschirm | PySide6 | nein |
| Import jedes Moduls, `docker-compose.yml` prüfen | Syntax | Docker | ja, eigener Job |

## Tests pro Bereich

| Bereich | Dateien | Tests |
|---|---|---|
| `pipeline/`: Config samt INV-1, Verschieben, Aufteilen, Umbenennen, Zusammenfügen | `test_config_loader`, `test_save_config`, `test_movefiles`, `test_organize_folders`, `test_rename_mp4`, `test_merge_ffmpeg` | 61 |
| `watcher/`: Runner, Neustart, Steuerung, Schätzung, Speicherplatz, Speedtest | `test_pipeline_runner`, `test_restart_flow`, `test_folder_watcher`, `test_status`, `test_control`, `test_storage_watcher`, `test_speedtest`, `test_estimates`, `test_estimate_service` | 73 |
| `archive/`: Archiv samt Originalen, Auslagerung, Aufbewahrungsfrist | `test_archiver`, `test_archive_service`, `test_tiering`, `test_tiering_scheduler`, `test_tiering_service` | 64 |
| `web/` und `db/` | `test_web_app`, `test_dashboard_api`, `test_m2_api`, `test_app_main`, `test_db`, `test_optimizations`, `test_dockerfile` | 93 |
| `youtube/` | `test_metadata_builder`, `test_upload_history`, `test_upload_status`, `test_upload_throughput`, `test_youtube_uploader` | 65 |
| Karten-Upload, Server (`upload_staging/`) | `test_upload_api`, `test_upload_atomic_handoff`, `test_upload_db`, `test_upload_manifest`, `test_upload_paths`, `test_upload_service` | 59 |
| Karten-Upload, Client (`upload_client/`) | `test_client_*`, `test_prepare_card` | 161 |
| Upload-Box (`upload_box/`, `web/box_status.py`) | `test_box_*` | 159 |
| End-to-End | `tests/e2e/` | 5 |

## Behoben am 29.12.2026

* **Auslagern vor Archivieren löschte Originale.** Jetzt abgesichert und getestet:
  Auslagern von Hand und automatisch, Löschen nach der Frist, schon ausgelagerte
  Ordner, unvollständige und fremde Archive (`test_tiering_service.py`).
* **Ein zweites Archiv desselben Turniers überschrieb das erste.** Jetzt kommt es
  in einen eigenen Ordner (`test_archiver.py`, `test_tiering_service.py`).
* **Ein leeres Archiv galt als Erfolg**, und das Archivieren lief auch während
  einer Verarbeitung an. Beides wird jetzt abgelehnt und getestet.
* **GitHub meldete rote Tests als grün.** Die Ausgabe von `pytest` lief durch
  `tee`, dabei ging der Fehlercode verloren. Jetzt mit `pipefail`. Frühere grüne
  Haken auf GitHub sind darum kein Beweis.
* **Python 3.9 gab es auf dem neuen GitHub-System nicht mehr.** Der Job ist auf
  `ubuntu-24.04` festgelegt.
* **Wackliger Test** `test_bulk_restart_schedules_each`: startete, während der
  Hintergrund-Lauf des vorherigen Tests noch die Sperre hielt.

## Lücken

* Der Durchlauf Karte → Freigabe → Video → YouTube → Archiv ist nie mit echtem
  Material am Stück bestätigt.
* Echte Anmeldung bei YouTube, echter Watchdog auf dem Dateisystem der NAS sowie
  Doppel und Einzel gleichzeitig sind nicht automatisch getestet.
