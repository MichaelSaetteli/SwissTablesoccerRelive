# Session-Handoff — SwissTablesoccerRelive

**Letztes Update:** 2026-12-29 (Etappe 1: alles zusammengeführt)
**Davor:** 2026-06-03 (Einlese-Modell, GUI-Umbau, erster echter Upload)

Dieses Dokument ist der **eine Anlaufpunkt** fuer eine neue Claude-Session
oder einen neuen Mitleser. Wer hier alles liest, hat den Kontext den die
laufende Arbeit braucht — die volle Chat-Historie ist nicht noetig.

## 00. JETZT GERADE (2026-12-29) — Etappe 1 aus dem Konzept

Massgebend ist das Konzept: [`KONZEPT.md`](KONZEPT.md). Alles ab §0 ist der
Stand vom Juni 2026 und bleibt als Historie stehen. Wo es diesem Abschnitt
widerspricht, gilt dieser Abschnitt.

### ⛔ Das Windows-Programm wird durch die Upload-Box abgelöst

Beschluss von Michael, Dezember 2026. Für die Operatoren kommt eine Box auf
Basis eines Raspberry Pi 5 (Abschnitt «Upload-Box für die Operatoren» im
Konzept). Das heisst:

* **`upload_client/ui/` und die `.exe` werden nicht weiterentwickelt.** Ob das Programm als Notlösung
  bleibt, bis die Box erprobt ist, ist noch offen.
* **Der Kern geht in die Box über:** Kartenerkennung, Wiederaufnahme und Upload
  (`upload_client/` ohne `ui/`). Nicht löschen.
* **Die Schnittstelle `/api/upload/*` bleibt unverändert.**
* **§6a gilt für die Box nur noch teilweise.** Ersetzt sind: der Stack (PySide6,
  Windows), die Klicks des Operators und die Wahl der Disziplin von Hand. Bei der
  Box gilt der Kartenname: `ET01` = Einzel Tisch 1, `DT01` = Doppel Tisch 1. Eine
  falsche Zuordnung korrigiert Michael in der Weboberfläche; diese Funktion gibt
  es noch nicht (Etappe 6).
* **INV-5 bleibt:** Der Ordner heisst in beiden Disziplinen `ETxx`. Aus der Karte
  `DT01` wird `eingang_doppel/ET01`.

### Was in Etappe 1 passiert ist

* Arbeitsbranch `chore/etappe1-zusammenfuehren` ab `feat/ingest-label-discipline`.
* Hineingeführt: `fix/archive-originals-from-work` (Archiv nimmt die Originale
  mit) und `hardening/invariants-and-config-validation` (HDD-Pfade werden
  abgelehnt, `INVARIANTS.md`).
* Die drei eigenen Commits auf `claude/wizardly-goodall-df2er` sind enthalten.
  Einziger Unterschied ist der Wortlaut eines Kommentars in `web/app.py`.
* Doku nachgeführt. Keine neue Funktion, die NAS wurde nicht angefasst.

### Vor dem Umstellen der NAS auf `main` (Etappe 4)

1. **Zuerst beide Configs prüfen.** Zeigt `config_doppel.json` noch auf
   `/volume2/...`, startet der Container mit dem neuen Stand **gar nicht**, auch
   Einzel und die Weboberfläche nicht. Das ist gewollt (INV-1).
2. **Zuerst archivieren, dann auslagern.** Der neue Stand erzwingt das; der
   Stand, der heute auf der NAS läuft, noch nicht. Dort würden Originale nach
   7 Tagen gelöscht. Vor dem Umstellen auf der NAS nachsehen, ob
   `tiering.staging_root` gesetzt und `tiering.auto_enabled` an ist und ob schon
   Originale ausgelagert sind. Details: [`ARCHITECTURE.md`](ARCHITECTURE.md) §8.
3. Bis dahin gilt Punkt 6 in §7 weiter: Die NAS braucht einen Branch mit
   `/api/upload/*`. `main` hat das erst nach dem Merge.

---

## 0. Stand 2026-06-03 (Historie)

### ✅✅ UPLOAD LAEUFT! (2026-06-03, real auf Windows verifiziert)

Der erste echte End-to-End-Upload (ET01, Einzel, 29 Dateien à bis 3 GB)
laeuft — Fortschrittsbalken mit MB/s + ETA bewegt sich. Es brauchte **vier**
hintereinander gestapelte Blocker, alle gefixt (Reihenfolge der Entdeckung):

1. **NAS-Config auf HDD (INV-1)** → `start_upload` 400. Fix: `eingang`+`output`
   in `config_einzel.json`/`config_doppel.json` auf `/volume1/SDD/...` (war
   `/volume2/HDD12TB/...`). Staging ist ein Nachbar von `eingang`.
2. **NAS auf falschem Branch** (`read-briefing-start-build` statt
   `wizardly`) → `active-tournament` **405**. Fix: `git checkout
   claude/wizardly-goodall-df2er` + `docker compose build` (Code steckt im
   Image, nicht im Mount!).
3. **Waitress 1-GB-Limit** → Chunk **413**. Fix: `max_request_body_size=32 GB`
   + `channel_timeout=600` in `web/app.py::_serve` (commit auf wizardly).
4. **Werkzeug 3.1 500-KB-Limit** (`max_form_memory_size`, greift wenn
   `MAX_CONTENT_LENGTH` unset) → Chunk **413** (zweite Ebene!). Fix:
   `MAX_CONTENT_LENGTH` + `MAX_FORM_MEMORY_SIZE = 32 GB` in `create_app`
   (commit auf wizardly). Erkennungssignal: `werkzeug.__version__` existiert
   in 3.1 nicht mehr.

**Diagnose-Schicht war der Durchbruch** (commit auf feat-Branch): Log-Datei
`~/.sts_upload/sts_upload.log` + UI zeigt echten `progress.error` statt
pauschal „Karte entfernt". Ohne sie haetten wir die zwei 413-Ebenen nie
auseinandergehalten.

**Deploy-Gotchas (NAS), die unterwegs auftraten — fuer naechstes Mal:**
* `.git` war root-owned → `git pull` schlug fehl. Fix: `sudo chown -R
  saetteli:users /volume1/SDD/projects/SwissTablesoccerRelive`.
* `docker compose up -d` allein recreated den Container nicht zuverlaessig
  auf ein neues Image → `docker compose down && up -d` ist gruendlicher.
* `docker compose build` ist nur dann wirksam, wenn der Code-Branch wirklich
  ausgecheckt ist (COPY-Layer ist content-hashed; falscher Branch = falscher
  oder gecachter Code).

**Offen / als Naechstes:**
* Upload bis `verified` durchlaufen lassen, dann `Freigeben` → atomarer
  Handoff nach `eingang_einzel/ET01` → Pipeline. (End-to-End final bestaetigen.)
* Server-Fixes (413×2) sind auf **wizardly** (commits d647b67, 828a4c6) UND
  auf feat-Branch. Beim Merge feat→wizardly kein Konflikt erwartet.
* Finale `upload-client-v1` fuer die Operatoren taggen (Browser „Draft a new
  release" oder Tag-Push) — erst wenn der ganze Durchlauf inkl. Freigabe sitzt.
* `.exe` mit „Angemeldet bleiben" (Auto-Login, DPAPI) ist auf feat-Branch +
  in der test-build-`.exe` — Operator holt sie beim naechsten Download.

---

### ✅ (Blocker 1, Detail) NAS-Config zeigt auf HDD (INV-1)

Das Log der diagnostischen `.exe` zeigte den echten Fehler:
```
HTTP 400: staging root '/volume2/HDD12TB/staging_einzel' starts with HDD
prefix '/volume2/'. Hot-path staging must live on SSD (/volume1/SDD/...).
```
**Kein Client-Bug.** Der Server lehnt `start_upload` korrekt ab: Die NAS-
Einzel-Config (`/volume1/SDD/video-pipeline-config/config_einzel.json`) hat
`eingang` auf der **HDD** (`/volume2/HDD12TB/eingang_einzel`). Der Upload-
Staging-Ordner ist ein Nachbar von `eingang` (`upload_staging/paths.py`),
landet also ebenfalls auf HDD → INV-1-Guard (`validate_staging_root`) wirft.

**Fix (NAS-seitig, nicht im Code):** In
`/volume1/SDD/video-pipeline-config/config_einzel.json` (und vermutlich
`config_doppel.json` — bekannter Punkt aus §4) `eingang`/`work`/`output` auf
`/volume1/SDD/...` umstellen (wie `config/config_einzel.json` im Repo), die
SSD-Verzeichnisse anlegen, Container neu starten. Danach Upload erneut testen.
Config-Pfade kommen aus `VIDEO_PIPELINE_DATA_DIR`
(default `/volume1/SDD/video-pipeline-config`), geladen in `web/app.py:869`.

**Offene Frage an den Operator:** SSD-Platz pruefen — ein Einzel-Schwung sind
~24 Karten × ~25 GB. INV-1 verlangt SSD-Hot-Path; falls die SSD zu klein ist,
ist das eine echte Architektur-Diskussion (aber INV-1 steht laut CLAUDE.md
nicht zur Debatte).

Die GUI-/Watcher-/Lock-Fixes davor bleiben gueltig und sinnvoll; sie waren
nur nicht die Ursache dieses Abbruchs (die Diagnose-Schicht hat ihn
aufgedeckt).

---

#### (vorheriger Stand — Diagnose-Schicht, jetzt erfuellt)

### ⚠⚠ Upload bricht WEITERHIN sofort auf „unterbrochen" ab — Diagnose eingebaut

Trotz Debounce + Einzelinstanz-Sperre bricht der Upload beim Klick auf
„Hochladen starten" **sofort** ab (0 Fortschritt). Wichtige Erkenntnis aus
dem Code: „unterbrochen" kommt aus **zwei** Quellen, die das UI bisher beide
als „Karte entfernt" zeigte und damit den wahren Grund verbarg:
1. `UploadManager.handle_removed` → `mark_interrupted` (Watcher meint Karte
   weg). Setzt **kein** `progress.error`.
2. `UploadEngine._interrupt` (Transport-/Server-Fehler in `start_upload` /
   chunk / finish). Setzt `progress.error` = echter Fehler.

Ein sofortiger Abbruch mit 0 Fortschritt deutet auf (2) — den **Server lehnt
`start_upload` ab** —, NICHT auf den Watcher. Wahrscheinlichster Grund:
stale Server-Zustand fuer ET01 aus den frueheren Testlaeufen (card_uuid
`vol-SERIAL` existiert noch / Staging-Dir liegt noch, `mkdir(exist_ok=False)`
in `upload_staging/service.py:95`). Lokales „Zuruecksetzen" loescht nur die
Client-`state.json`, **nicht** den Server.

**Diagnose committet (damit wir aufhoeren zu raten):**
* Log-Datei `~/.sts_upload/sts_upload.log` (RotatingFileHandler) mit
  Per-Schritt-Trail + voller Exception bei Interrupt (`upload_engine`
  loggt unter `sts_upload.*`, Setup in `ui/app.py::setup_logging`).
* UI zeigt bei „unterbrochen" jetzt den **echten** `progress.error` statt
  pauschal „entfernt"; das Warn-Banner listet pro Karte den Grund + Pfad zum
  Log. **Damit unterscheidet das Banner sofort Watcher (kein error_detail →
  „entfernt") von Server-Fehler (error_detail gesetzt → echter Text).**
* `UploadManager._run` loggt jetzt auch unerwartete Exceptions (sonst
  verschwinden sie still im ThreadPool-Future).

**Naechster Schritt:** neue test-build-`.exe` ziehen, Upload starten, dann
den **echten Fehlertext** (Banner ODER Log) ablesen. Erst damit laesst sich
die wahre Ursache fixen. Falls es der stale Server-Zustand ist: ET01-Karte
serverseitig canceln/aufraeumen ODER pro Testlauf einen neuen Tisch nehmen
(ET90+), siehe §8.

### ⚠ Befund aus dem Windows-Upload-Test: False-Alarm-Bug RICHTIG gefixt

Beim echten Test brach der Upload **beim Klick auf „Hochladen starten"**
sofort ab → Status `unterbrochen` + „Karte entfernt"-Warnung, obwohl die
Karte steckte. **Ursache gefunden:** Waehrend des intensiven Lesens
antwortet `Path("E:\\").exists()` (in `mounts.py::_windows_roots`, Zeile 41)
kurz nicht → Karte faellt aus der Mount-Liste → Watcher meldet „entfernt".
Der bisherige Schutz in `handle_removed` nutzte **denselben** `exists()`-
Aufruf und versagte im selben Moment mit.

**Fix (committet):** Removals werden im `MountWatcher` jetzt **entprellt**
(debounce) — eine Karte gilt erst nach **3 aufeinanderfolgenden** Fehl-Polls
(~4.5 s durchgehend weg) als entfernt. Ein einzelner Lese-Aussetzer setzt
den Zaehler zurueck und loest keinen Fehlalarm mehr aus; eine wirklich
gezogene Karte bleibt weg und wird weiterhin erkannt. Tests:
`tests/test_client_mount_watcher.py` (transient miss / flicker / echte
Entfernung). **Fallback** falls es auf noch langsamerer Hardware doch noch
auftritt: `removal_confirmations` hochsetzen, oder Watcher-Interruption fuer
`uploading`-Karten ganz weglassen (der Upload-Thread faengt eine echte
Entfernung via Lesefehler selbst ab).

**Ausserdem (UX, committet):** Das Freigabe-Kaestchen war missverstaendlich
(wirkte wie „zum Hochladen aktivieren"). Spalte heisst jetzt **„Freigabe"**
mit Hover-Erklaerung, plus Knopf **„Alle markieren"** (Select-all) fuer die
gezielte Batch-Freigabe. Hochladen braucht weiterhin KEIN Kaestchen —
„Hochladen starten" nimmt alle eingelesenen Karten.

**Einzelinstanz-Sperre (committet):** Der Operator hatte beim Test **zwei
`.exe`-Instanzen** offen — die teilen sich `state.json` und dieselben Karten
und verdoppeln die Leselast (verschaerft den Mount-Glitch). `run()` nimmt
jetzt per `QLockFile` (`~/.sts_upload/sts_upload.lock`) eine Einzelinstanz-
Sperre; ein zweiter Start zeigt „STS-Upload laeuft bereits" und beendet sich.
Eine abgestuerzte Vorgaenger-Instanz wird ueber den 30s-Stale-Lock automatisch
freigegeben. Helper `acquire_single_instance_lock` + Test in
`tests/test_client_ui.py`.

**→ Es braucht eine NEUE `.exe`** (Branch gepusht → CI baut; fuer einen
sauberen Download Tag `upload-client-v1-rc2` pushen). Erst damit sind der
False-Alarm-Fix und die Einzelinstanz-Sperre drin.

**Wo wir stehen:** Der Upload-Client funktioniert fachlich auf Windows
(Label→Tisch, .mp4-Whitelist, Volume-Serial-Identitaet, DCIM-Datums-Alarm).
Heute wurde die **GUI komplett ueberarbeitet** (Branch
`feat/ingest-label-discipline`, gepusht):

* Step-Indikator oben (1→2→3→4: einstecken → Disziplin → hochladen → freigeben),
  hebt automatisch den aktuellen Schritt hervor.
* **Scan laeuft im Hintergrund-Thread** — UI friert beim Einlesen nicht mehr ein.
* **Live-Fortschrittsbalken pro Karte**: Bytes / Total, **MB/s** (geglaettet)
  und **ETA** waehrend des Uploads. Gruen = verifiziert, gelb = unterbrochen,
  rot = Fehler.
* Modernes Styling (Google-Style-Buttons), fixe Spaltenbreiten,
  Safe-to-remove als kompaktes Icon.
* Alle Upload-Client-Tests gruen. (Die 12 roten Tests in `test_restart_flow`,
  `test_m2_api`, `test_dashboard_api` sind **vorbestehend** und mangels
  `ffmpeg`-Binary im Container, NICHT durch den GUI-Umbau verursacht —
  per `git stash` gegengeprueft.)

**`.exe` kommt aus der CI, nicht lokal bauen.** Jeder Push baut die Windows-
`.exe` automatisch (`build-upload-client.yml`); fuer die Operatoren einen Tag
`upload-client-vN` pushen → Release-Seite mit `.exe`. Voller Spickzettel:
[`UPLOAD_CLIENT_BUILD.md`](UPLOAD_CLIENT_BUILD.md).

**Blockierter Upload-Test (muss der Operator zuerst tun):**
1. **Neue `.exe` aus der CI holen** (Artifact `STS-Upload-windows` vom
   letzten Build, ODER via Release-Tag) — sie enthaelt erst jetzt den
   GUI-Umbau, den Reset-Knopf und die False-Alarm-/Internal-Disk-Fixes.
2. `.exe` starten. Falls noch eine alte ⛔-unterbrochen-Spur haengt:
   **„↺ Zuruecksetzen"** unten links klicken (ersetzt das manuelle Loeschen
   von `state.json`).
3. „SD-Karten einlesen" → ET01 muss ⏳ wartet zeigen.
4. „Hochladen starten" → Fortschrittsbalken muss sich byte-weise bewegen
   (MB/s + ETA sichtbar), 0/29 zaehlt langsam hoch (~850 MB pro Datei).

**Danach (wenn Upload-Test gruen):**
* `feat/ingest-label-discipline` → `wizardly` mergen + Tag `upload-client-v1`
  fuer die oeffentliche Release (Windows-`.exe`-Build via Release-Workflow).
* Turniere-Tab: Aktivierung **pro Disziplin** + `expected_cards`-Feld im
  Anlege-Formular (siehe §4a, noch offen).

**NAS-Voraussetzung:** muss auf `claude/wizardly-goodall-df2er` stehen
(dort lebt `/api/upload/*`) — siehe Mistake #6.

## 1. Wo wir stehen

* **Pipeline (Move → Organize → Rename → Merge → YouTube-Upload):**
  funktional und im Container laufend. Verifiziert mit einer Real-Welt-
  Pipeline-Test-Session (ET21-Material — silent ffmpeg-failure-Bug
  entdeckt, siehe Punkt 4).
* **STS-Upload Server-Vertrag (Issue #15, Slice 1):** live, alle 7
  Endpoints durchgespielt, atomic-handoff in `eingang_einzel/ET99/`
  bewiesen. PR #16 offen.
* **Hardening (INVARIANTS + config-Validierung):** auf separater Branch,
  PR steht aus.

## 2. Aktive Branches und ihre Rolle (Historie, Stand Juni 2026)

| Branch | Status | Was drauf |
|---|---|---|
| `main` | uralt | nur minimaler Projekt-Skelett |
| `claude/wizardly-goodall-df2er` | Default-Arbeitsbranch | Pipeline + Watcher + Web + YouTube, alles deployed |
| `fix/archive-originals-from-work` | PR #13 offen | Luecke-B-Fix (Archiv-Flow auf `work_`) |
| `hardening/invariants-and-config-validation` | PR ?, gepusht | INVARIANTS.md, INV-1-Enforcement in config_loader |
| `feat/upload-staging-server` | PR #16 offen | Slice 1 von Issue #15 — Server-Vertrag |

**Pro neuer Slice eine eigene Branch.** Niemals direkt auf `main` oder
`claude/wizardly-goodall-df2er` committen ohne PR-Review.

## 3. Offene PRs und Issues (Historie, Stand Juni 2026)

> PR #16, #17 und #18 sind gemergt. PR #13 (Archiv-Fix) ist in Etappe 1 enthalten.

| Nummer | Titel | Status |
|---|---|---|
| PR #13 | fix(archive): include work_ so originals survive | Code-Review erledigt, mergebar |
| PR #16 | feat(upload): server contract for the operator upload tool | Slice 1, offen. **Achtung — beim Merge von #16 mitnehmen:** auf dem Slice-2-Branch `claude/serene-fermi-pOUQb` wurden NACH #16 ZWEI Slice-1-Server-Aenderungen nachgeruestet, die noch NICHT in #16 sind: (1) `POST /api/upload/<id>/reopen` (failed -> uploading), (2) `expected_cards_*` durch create/update-Tournament gereicht (db/tournaments + web/services), damit der „X / Y verifiziert"-Check echte Zahlen hat. Beide kommen erst mit Slice 2 — oder vorher cherry-picken. |
| Issue #14 | Auto-extract MP4s from SD card DCIM subfolders (Luecke A) | open — durch Issue #15 Slice 2 (DCIM-Flatten im Client) konzeptionell geschlossen |
| Issue #15 | STS-Upload client tool (zero-error operator upload) | **Slice 2 komplett** auf `claude/serene-fermi-pOUQb` (Core, GUI, Mount-Monitoring, Packaging, Doku). Offen nur noch: visuelle Windows-Sichtung + echter `.exe`-Build auf Windows. |

**Branch `claude/serene-fermi-pOUQb` (Slice 2, komplett)** ist auf
`feat/upload-staging-server` (PR #16) basiert, damit der Client lokal gegen den
echten Server round-trip-getestet werden kann. Geliefert (414 Tests gruen,
12 ffmpeg-Failures nur mangels ffmpeg-Binary im CI-Container):

* `upload_client/`-Core: marker, manifest (order-preserving DCIM-Flatten),
  api_client, card_scanner, atomares resume-state, upload_engine.
* PySide6-GUI (`upload_client/ui/`): Wireframe-Layout, Parallel-Upload-Manager
  (Thread-Pool, 1-24 Slots), Praesentations-/Badge-Logik, nur offscreen getestet.
* Hardware-Mount-Monitoring (`mount_watcher.py`, poll-basiert; pyudev/wmi bewusst
  NICHT — siehe §6a): Karte gezogen -> interrupted + rote Warnung, Re-Insertion
  -> Resume. Resume-Hinweis beim Tool-Neustart.
* Packaging: `upload_client.spec` + `scripts/sts_upload_gui.py` (PyInstaller
  single-file; `.exe` muss auf Windows gebaut werden).
* Doku: `docs/UPLOAD_CLIENT_OPERATOR.md` + `docs/UPLOAD_CLIENT_ADMIN.md`.
* Server-Vertrag-Doku: `docs/UPLOAD_CLIENT_HOWTO.md` (inkl. reopen).
* Zwei Slice-1-Server-Nachruestungen (reopen + expected_cards) — siehe PR-#16-Zeile.

## 4. Bekannte Bugs, die noch nicht gefixt sind

| Bug | Wo | Schweregrad |
|---|---|---|
| ✅ behoben (PR #18): **ffmpeg silent failure**: `-c copy` setzt `returncode=0` bei korrupten Inputs trotz Daten-Abbruch | `pipeline/merge_ffmpeg.py` | hoch — Pipeline meldet "Erfolg" mit kaputtem Output. Fix: zusaetzliche Output-Dauer-Verifikation gegen Soll-Dauer |
| **Doppel-Config zeigt noch auf HDD** | `/volume1/SDD/video-pipeline-config/config_doppel.json` | mittel — Pipeline laeuft, aber Watcher beobachtet HDD statt SSD. Wird vom Hardening-PR abgefangen (Loader-Reject) |
| **Secret-Rotation deferred** | `.env` auf NAS hat noch alte hartkodierte Werte | niedrig auf LAN, aber technische Schuld |
| **Luecke A** (DCIM-Auto-Extraktion) | Pipeline-seitig | obsolet wenn Client-Tool (Issue #15) fertig ist |

## 4a. UX-Politur des Upload-Tools (Operator-Feedback 2026-06-02)

Aus dem ersten echten `.exe`-Test auf Windows. Status pro Punkt:

* ✅ **Gefuehrte, laientaugliche Oberflaeche** + Styling — Step-Indikator
  (1→2→3→4), modernes Button-Styling, deaktivierte Release-Buttons solange
  nichts verifiziert ist. (2026-06-03)
* ✅ **Scan im Hintergrund** — laeuft jetzt in einem Daemon-Thread
  (`MainWindow._start_scan_thread`), UI friert nicht mehr ein. (2026-06-03)
* ✅ **Live-Fortschritt** — `QProgressBar` pro Karte mit Bytes/Total, MB/s
  (exponentiell geglaettet) und ETA waehrend `uploading`. Treibt sich aus
  `CardRow.sent_bytes/expected_bytes` (roh aus `CardProgress`). (2026-06-03)
  - ⚠ **Noch offen / zu verifizieren**: ob sich der Balken **byte-genau
    INNERHALB einer Datei** bewegt. Aktuell speist `received_bytes` aus dem
    Engine-Stand; eine ~850-MB-Datei ist EIN Request. Falls der Balken
    waehrend einer einzelnen Datei minutenlang stillsteht, muss ein
    Stream-Zaehler **um den Upload-Stream** (im `upload_engine`/`api_client`,
    pro gesendetem Chunk-Block) `received_bytes` live hochzaehlen. Beim
    Windows-Test pruefen.
* ✅ **Tabellen-Layout** — fixe Spaltenbreiten, „Fortschritt" ist die
  Stretch-Spalte (Balken), Safe-to-remove als 32-px-Icon statt langem Text.
  (2026-06-03)
* ⬜ **Turniere-Tab: Aktivierung pro Disziplin.** NOCH OFFEN. Heute zeigt
  „Alle Turniere" nur Doppel (`firstAvailableDiscipline` in
  `web/static/app.js`), und der „aktivieren"-Button aktiviert nur fuer diese
  eine Disziplin -> Einzel laesst sich im GUI nicht aktivieren (nur via API).
  UI muss pro Disziplin Status zeigen + Auswahl bieten. Erwartete Kartenzahl
  (`expected_cards_*`) fehlt im Anlegen-Formular ganz -> ergaenzen.

Detail-Design + bisherige Umsetzung: [`UPLOAD_CLIENT_INGEST.md`](UPLOAD_CLIENT_INGEST.md).

## 5. Was die letzte Session geliefert hat (Issue #15 Slice 1)

* `upload_staging/`-Paket: paths, manifest, atomic-handoff, service
* `db/uploads.py` + Schema-Migration fuer `upload_cards` + neue
  `expected_cards_*`-Spalten auf `tournaments`
* 7 HTTP-Endpoints unter `/api/upload/*`
* Admin-CLI `scripts/prepare_card.py` (schreibt `.sts-card.json` auf SD-
  Karten-Root, normalisiert ETxx auf Upper, atomic write)
* Demo-CLI `scripts/sts_upload_demo.py` (Python+requests, demonstriert
  End-to-End-Flow)
* How-To `docs/UPLOAD_CLIENT_HOWTO.md` (curl-Beispiele + Endpoint-
  Tabelle)
* 64 neue Tests; 342/342 in der Suite gruen

Live-bewiesen mit echtem Lauf gegen die NAS:
* Login → start → 3 Chunks → finish (auto_release) → atomic rename →
  Watcher detektiert ET99 → Pipeline-Move zu work_einzel/ET99
* Per-card State-Machine durchgespielt (uploading → verified → released)
* Manifest-Verifikation (3 Files / 6.291.456 Bytes) erfolgreich

## 6. Slice 2 von Issue #15 — ✅ KOMPLETT

Slice 2 ist auf `claude/serene-fermi-pOUQb` fertig gebaut. Alle urspruenglich
geplanten Bloecke sind erledigt (Detail-Mapping zu Dateien siehe §3):

1. **PySide6-GUI** ✅ — Wireframe-Layout, State-Badges, Auto-Release-Checkbox,
   Per-Karte-Fortschritt + Safe-to-remove-Indikator (`upload_client/ui/`).
   *Nur offscreen getestet — visuelle Windows-Sichtung steht aus.*
2. **SD-Karten-Detection** ✅ — Marker lesen, Vollstaendigkeits-Check gegen
   `expected_cards_*` (jetzt auch settable), `mounts.py` discovery.
3. **Hardware-Mount-Monitoring** ✅ — `mount_watcher.py` (poll-basiert):
   gezogen waehrend `uploading` → `interrupted` + rote Warnung, Re-Insertion
   → Resume.
4. **Lokales Resume-State-File** ✅ — atomar, thread-safe; Resume-Hinweis beim
   Tool-Neustart.
5. **Distribution** ✅ — `upload_client.spec` + `scripts/sts_upload_gui.py`
   (PyInstaller single-file; `.exe`-Build muss auf Windows laufen).
6. **Operator + Admin Doku** ✅ — `docs/UPLOAD_CLIENT_OPERATOR.md`,
   `docs/UPLOAD_CLIENT_ADMIN.md`.

**Wirklich offen (nicht-Code):**
* Visuelle Sichtung der GUI auf einem echten Windows-Rechner.
* `.exe` auf Windows bauen + an die Operatoren verteilen.
* Beim Merge von PR #16 die zwei Slice-1-Server-Nachruestungen mitnehmen
  (reopen + expected_cards, siehe §3).
* Optional: Web-UI-Formularfelder fuer die erwartete Karten-Anzahl (heute
  nur via API/curl gesetzt — siehe Admin-Doku).
* Optional: echtes Event-Mount-Backend (pyudev/wmi) statt Polling — bewusst
  zurueckgestellt, siehe §6a.

## 6a. Slice 2 — Settled Requirements (nicht mehr diskutieren)

> **Dezember 2026:** Gilt für das Windows-Programm. Für die Upload-Box ersetzt §00
> einen Teil dieser Punkte.

Diese Punkte sind mit dem Operator durchgesprochen und entschieden. Eine
neue Session, die anfaengt sie zu hinterfragen, verbrennt Operator-Zeit.
Wenn etwas davon sich aendern muss, ist das ein expliziter Operator-
Beschluss in dieser Datei UND in Issue #15 — nicht eine Diskussion im
Chat. Default-Antwort auf „sollen wir nicht doch X tun?": **nein, das ist
gesetzt.**

### ⚠ Revision 2026-06-02 — Einlese-Modell geaendert (Operator-Beschluss)

Nach einem realen Durchgang mit dem Operator wurde das **marker-basierte
Einlese-Modell bewusst revidiert**. Vollstaendige Spezifikation +
Begruendung: [`UPLOAD_CLIENT_INGEST.md`](UPLOAD_CLIENT_INGEST.md). Kurz:

* **Tisch kommt aus dem Windows-Datentraegernamen** der Karte
  (`E01` → `ET01`), nicht mehr aus dem Marker. Der Name ist karten-intern
  und slot-unabhaengig.
* **Disziplin waehlt der Operator** als Batch-Default (pro Karte
  korrigierbar) — gegen die real vorgekommene Einzel/Doppel-Vertauschung.
  Damit ist „Tisch und Disziplin nur aus dem Marker" (unten) **aufgehoben**;
  ein `.sts-card.json`-Marker ist **nicht mehr noetig** (falls vorhanden:
  nur Vorbelegung). „Marker-Mismatch-Schutz" / „Karten ohne Marker gesperrt"
  sind damit **obsolet**.
* **Nur `.mp4`** wird hochgeladen; Kamera-Housekeeping (`BACKUP.HST`,
  `INDEX.DAT` …) ignoriert.
* **DCIM-Datums-Alarm**: liegen die Aufnahme-Unterordner **> 3 Tage**
  auseinander, wird gewarnt; Default = neuester Cluster an, aeltere aus,
  Operator entscheidet (alte-Daten-Schutz; Kamera-Uhren sind absolut
  unzuverlaessig, nur der relative Abstand zaehlt).
* **Server-Vertrag unveraendert.** Umsetzung: `card_identity`, `dcim`,
  `mounts` (Volume-Info), `manifest` (.mp4-Whitelist + Subdir-Auswahl),
  `card_scanner` (synthetischer Marker), GUI (Batch-Disziplin + Datum/Alarm).

Die folgenden Original-Punkte bleiben als Historie stehen, gelten aber nur
soweit sie der Revision nicht widersprechen.

### Operator-Workflow

* **Hoechstens 3 Klicks** vom „Karten eingesteckt" bis „alle Uploads
  released": (1) „SD-Karten einlesen", (2) „Hochladen starten",
  (3) „Freigeben". Mit Auto-Release sind's nur 2.
* **Operator hat KEINE Eingabe-Felder** ausser den Klicks und der
  Auto-Release-Checkbox. Kein Pfad, kein Tisch, kein Turnier zur Auswahl.
* **Aktives Turnier ist auto-discovered** ueber `/api/upload/active-tournament`.
  Es gibt immer genau eines aktives Turnier — nie mehrere zur Auswahl
  stellen.
* **Tisch und Disziplin kommen aus dem Marker** (`.sts-card.json`), nie
  aus operator-Eingabe.
* **Variable Karten-Anzahl**: bis zu 30 pro Disziplin (Einzel + Doppel
  = bis zu 60 pro Turnier). UI muss auch mit 60 Zeilen lesbar bleiben.
* **Variable Reader-Parallelitaet**: 1-Slot bis 24-Slot. Tool muss
  beides gleich gut handhaben — additiver Scan (Re-Scan fuegt Karten
  hinzu, resettet NICHT bereits geladene).

### Per-Karten-Workflow

* **Freigabe ist separat vom Upload** (entkoppelt). Operator kann
  einzelne Karten oder Batches freigeben.
* **Auto-Release**-Option pro Tool-Session (nicht pro Karte), als
  Checkbox im UI, **Default off**. Wenn aktiv: nach `verified` direkt
  nach `released`.
* **„Alle verifizierten freigeben"** als einzelner Klick verfuegbar
  (Convenience fuer die Operatoren, die alle Karten prueffen wollen
  bevor sie alles auf einmal triggern).

### Hardware-State-Patterns (Safety-Layer)

Diese UX-Patterns sind explizit als **Schutzschicht gegen Handlings-
fehler** entschieden, nicht „nice to have":

| Pattern | Verhalten |
|---|---|
| Safe-to-remove-Indikator | `🔌 sicher entfernbar` erscheint **nur** wenn State in {`verified`, `released`}. Sonst `⛔ Nicht entfernen — Upload laeuft` |
| Mount/unmount-Awareness | Karte entfernt waehrend `uploading` → State `interrupted` + grosse rote Warnung + Recovery-Hinweis. Bei Re-Insertion automatisch resumen, nicht restarten |
| Defensive Buttons | „Freigeben"-Button disabled solange Karte in `uploading`. Tooltip erklaert warum |
| Resumability | Lokales State-File. Tool-Crash → beim Neustart „14 Karten waren in Upload, fortsetzen?" |
| Marker-Mismatch-Schutz | Karte mit Marker eines anderen/alten Turniers → angezeigt aber gesperrt, mit Erklaerung |
| Doppel-Scan-Robustheit | Mehrfach-Klick auf „Einlesen" → additiver Scan, keine Duplikate, kein State-Reset |
| Abschluss-Klarheit | Wenn alle erwarteten Karten released → grosser gruener Success-State |
| Fehlersprache verstaendlich | „Karte ET05: Uebertragungsfehler. Bitte erneut hochladen." statt SHA-256 mismatch chunk 47/812 (Details via Aufklapper) |

### Architektur-Entscheidungen

* **Stack**: Python + PySide6 (NICHT Tauri, NICHT Electron). Begruendung:
  kleines Binary, kein Browser-Wrapper, vertrauter Stack fuer das Server-
  Team. Wer Tauri/Electron diskutieren will: bitte hier zuerst aendern.
* **Transport**: HTTP-Multipart ueber die bestehende Flask-App (NICHT
  SFTP, NICHT WebDAV). Endpoints stehen bereits.
* **Verifikation MVP**: File-Count + Total-Bytes. **Kein SHA-256** im
  MVP (verdoppelt SD-Karten-I/O). Spaeter optional.
* **Marker-Datei**: `.sts-card.json` im Karten-Root. Karten ohne Marker
  werden im UI angezeigt aber gesperrt — niemals stillschweigend
  ignorieren oder vom Operator beschriften lassen (das ist Admin-Aufgabe
  vor dem Turnier).
* **Tournament-Discovery**: ueber `/api/upload/active-tournament`. Tool
  kennt KEINE Tournament-IDs aus eigenem Wissen.
* **Plattform-MVP**: Windows. macOS/Linux nach Bedarf spaeter.
* **Auto-Update**: nicht im MVP. Admin verteilt neue Versionen pro
  Turnier.
* **DCIM-Flatten / Merge (Operator-Entscheid 2026-06-02, gesetzt)**: Alle
  `.MP4` eines Tisches — auch ueber mehrere DCIM-Unterordner / Aufnahme-
  Sessions verteilt — werden in EINEN `ETxx`-Ordner geflattet und zusammen
  gemerged. **KEIN `ETxx_1`/`ETxx_2`-Split.** Reihenfolge bleibt erhalten:
  der Client vergibt flache Namen, deren lexikalische Sortierung der Walk-
  Reihenfolge (Unterordner, dann Dateiname) entspricht — die Pipeline merged
  in genau dieser Sortierung (`pipeline/rename_mp4.py`, nicht-rekursiv). Das
  schliesst die zuvor offene Frage aus Issue #15 („zwei Sessions → splitten?").
  Implementiert in `upload_client/manifest.py::_flat_names`.
* **Mount-Detection: Polling, nicht pyudev/wmi (Entscheid 2026-06-02)**: Der
  `MountWatcher` pollt die Mount-Liste (~1.5s) und difft eingesteckt/entfernt.
  Bewusst kein Event-Backend: ein ~1.5s-Poll erkennt eine gezogene Karte
  zuverlaessig, und pyudev/wmi bringen Plattform-Deps, die headless nicht
  testbar sind. Die Listen-Quelle ist injizierbar (`mount_watcher.py`), ein
  Event-Backend kann sie spaeter ersetzen ohne GUI-Aenderung.

### Was bewusst NICHT zum MVP gehoert

* SHA-256-Verifikation (verdoppelt SD-I/O — spaeter wenn Production
  zeigt dass es noetig ist)
* Auto-Update-Mechanismus
* macOS-/Linux-Builds
* Multi-Tournament-Auswahl (es gibt immer genau eins aktives)
* Operator-Felder zum „Tisch manuell zuweisen" (immer Marker-basiert)
* Karten ohne Marker silent hochladen (mit Hinweis, aber nicht hochladbar)

### Was die Server-Seite bereits liefert (siehe `docs/UPLOAD_CLIENT_HOWTO.md`)

* `GET  /api/upload/active-tournament` — Discovery
* `POST /api/upload/start` — Reserve staging + DB-Row
* `POST /api/upload/<id>/chunk` — Multipart, ein File pro Call
* `POST /api/upload/<id>/finish` — Manifest-Verify, optional Auto-Release
* `POST /api/upload/release` — atomic rename, single oder batch
* `POST /api/upload/<id>/cancel`
* `POST /api/upload/<id>/reopen` — failed -> uploading (in-place retry,
  behaelt `card_uuid` + gestagte Chunks). **Nachgeruestet auf dem Slice-2-
  Branch, noch nicht in PR #16** — beim #16-Merge mitnehmen (siehe §3).
* `GET  /api/upload/status` — Polling fuer UI

Der Client baut **ausschliesslich** gegen diese Endpoints. Neue Endpoints
nur dann, wenn die UX hart blockiert ist und der Operator zustimmt.

## 7. Mistakes-not-to-repeat (Kontext fuer eine neue Claude-Session)

Wenn du eine neue Session bist, lies das hier zuerst, sonst wiederholen
sich Reibungspunkte aus den letzten Sessions:

1. **Volume-Layout NICHT neu erfinden.** `eingang_*`, `work_*`,
   `output_*` gehoeren auf SSD. HDD ist nur fuer Archiv. Wenn eine
   Runtime-Config HDD-Pfade fuer eingang/work/output zeigt, ist die
   **Config der Bug** — nicht die Architektur. Siehe
   [`INVARIANTS.md`](INVARIANTS.md) INV-1. Das wurde mehrfach faelsch-
   licherweise „rationalisiert"; die Hardening-Branch baut Code-
   Enforcement dafuer ein.
2. **Niemals das `init`-Skill ungefragt auf existierendem Repo laufen
   lassen** — es ueberschreibt bestehende CLAUDE.md mit einem generischen
   Stub. Wenn `init` angeboten wird, immer beim Operator nachfragen.
3. **Auf der NAS laeuft Docker-Container als root**, weil Synology
   Shared Folders sonst uid-Mismatch haetten. Konsequenz: der Container
   schreibt root-owned Files ins Repo (z.B. `.git/config` mit Mode 000,
   `.env` mit Mode 600). Operator muss `chown -R saetteli:users` machen,
   bevor er ueber `cc` (NAS-Claude) Files anfasst.
4. **`sudo` auf der NAS verlangt Passwort interaktiv.** NAS-Claude kann
   nicht non-interactive sudo machen. Lange Listen sudo-Befehle gehoeren
   in eine zweite SSH-Session beim Operator, nicht in den NAS-Claude-Tab.
5. **Pipeline-Logs gehen NICHT auf docker stdout** sondern in per-run
   Files unter dem `paths.logs`-Verzeichnis aus der Config (typisch
   `/volume3/HDD11TB/pipeline_logs/`). Wer ffmpeg-Errors sucht: dort
   gucken, nicht in `docker logs`.
6. **Die NAS MUSS auf `claude/wizardly-goodall-df2er` stehen.** Dort lebt
   der Upload-Server (`/api/upload/*`). Wurde im Test auf einem alten Branch
   (`read-briefing-start-build`) angetroffen -> der Upload-Client bekam
   **HTTP 405** auf `GET /api/upload/active-tournament`, weil die Route dort
   fehlt/anders ist. Symptom-Check: `git branch --show-current` auf der NAS;
   Fix: `git checkout claude/wizardly-goodall-df2er && git pull && sudo
   docker compose build && sudo docker compose up -d`. Ein wechselnder
   Branch deutet auf eine zweite (NAS-)Claude-Session oder manuellen Checkout.

## 8. Test-Daten, die jetzt auf der NAS liegen

Wenn die naechste Session mit dem GUI loslegt und Server-Roundtrips
testen will:

* Aktives Turnier Einzel: id=2, Name "Untagged 2026-05-23 Einzel"
* Aktives Turnier Doppel: id=1, Name "TestTurnierSG"
* Test-Karte vom Server-Vertrag-Smoke: `/volume1/SDD/sts-test-card-et99/`
  mit Marker + 3 Dummy-Files (kann fuer GUI-Tests recycled werden)
* Upload-Card-Eintrag `id=1` (ET99) ist released; weitere Uploads gegen
  ET99 wuerden mit `final path already exists` failen — pro Testlauf
  einen neuen Tisch (ET98, ET97, ...) verwenden ODER ET99 vorher
  aufraeumen.
* Container und Web-UI laufen auf `http://192.168.1.159:8080/`
* WEB_USERNAME=admin; WEB_PASSWORD in `.env` (Secret-Rotation deferred)

## 9. Wie eine neue Claude-Session anfangen sollte (Historie)

> Der Prompt unten galt für Slice 2 und ist erledigt. Heute: §00, `KONZEPT.md` und
> `INVARIANTS.md` lesen, dann die nächste Etappe.

Empfohlener Prompt fuer den ersten Turn der neuen Session:

> Ich starte eine neue Session fuer den Slice 2 von Issue #15
> (PySide6-Client-Tool). Lies in dieser Reihenfolge:
> `docs/SESSION_HANDOFF.md` (inklusive §6 + §6a — die Slice-2-Settled-
> Requirements sind NICHT mehr zu diskutieren), `docs/INVARIANTS.md`,
> `docs/UPLOAD_CLIENT_HOWTO.md` (Server-Vertrag), Issue #15. Wenn alles
> klar ist, schlag mir einen Plan fuer den ersten konkreten Arbeitsblock
> vor — basierend auf dem in §6a Festgelegten, nicht „lass uns kurz die
> Architektur durchgehen". Der Server-Vertrag steht, du baust gegen die
> Endpoints.

Damit ist sie in ~4 Datei-Reads voll im Kontext und kann fokussiert
starten — **ohne** den langen Architektur-Discovery-Loop nochmal zu fahren.

**Wichtige Default-Antwort fuer die neue Session:** Wenn der Operator
beilaeufig sagt „sollen wir nicht X tun?" und X in §6a anders entschieden
ist, **darfst du NICHT zustimmen** — sondern auf §6a verweisen und
explizit fragen, ob er die Entscheidung kippen will. Dann erst aendern.
Sonst entsteht genau das Problem, das §6a verhindern soll: gleiche
Diskussionen aus alten Sessions wiederholen.

## 10. Bevorzugte Arbeitsweise des Operators

Erfahrungen aus mehreren Sessions, dem Operator zuliebe:

* **Ein-Befehl-eine-Antwort** ist effizienter als grosse Action-Bloecke
  fuer ihn. Schritt-fuer-Schritt-Anleitungen mit klarem „Schick mir den
  Output" am Ende.
* **Ehrliche Aufwandsschaetzungen** > Versprechen. Operator schaetzt
  „2-2.5 Wochen" mehr als „bis morgen fertig".
* **Komplexitaet reduzieren > clever sein.** Wenn ein Workflow drei
  manuelle Schritte hat, einen Befehl zu schreiben der alle drei
  hintereinanderfuegt ist okay; aber **erst pruefen ob die drei
  Schritte ueberhaupt richtig sind**.
* **Nie ungefragt destruktive Aktionen.** `git reset --hard`,
  `rm -rf`, `--no-verify` etc. brauchen explizites Operator-OK.
* **UX-Qualitaet beim Operator-Tool ist nicht nice-to-have**, sondern
  Schutzschicht gegen Handlingsfehler. Siehe Issue #15 „UX as a safety
  layer"-Sektion.
