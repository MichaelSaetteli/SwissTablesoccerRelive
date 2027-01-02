# Entscheidungs-Log — SwissTablesoccerRelive

**Vor jeder neuen Entscheidung: [`INVARIANTS.md`](INVARIANTS.md) lesen.**
Was dort steht, ist gesetzt. Hier in DECISIONS sind die *veraenderbaren*
Entscheidungen — neue Eintraege duerfen Invarianten nicht aufweichen,
nur explizit aufheben (mit Operator-OK + Begruendung).

---

Dieses Dokument haelt wichtige Entscheidungen, Erkenntnisse und Operator-
Inputs fest, die den Code und die Architektur beeinflussen. Format: kurz,
chronologisch absteigend (neueste zuerst), eine Entscheidung pro Eintrag.

**Was hier gehoert:**
* Architektur-Entscheidungen mit Konsequenzen (z.B. „Stream-Copy only")
* Operator-Inputs, die das Verhalten der Software praegen (z.B. „Privacy-
  Default private", „7-Schritt-Workflow als Referenz")
* Bekannte Luecken / Abweichungen vom Soll-Verhalten (z.B. Luecke A / B)

**Was hier NICHT gehoert:** Routine-Commits, jeder Test-Run, jeder CLI-
Befehl — das steht im git-Log oder in GitHub-Issues.

---

## 2027-01-02 — Upload-Box: Operator ordnet unklare Karten selbst zu, Statistik pro Tisch

**Operator-Entscheid:** Kennt die Box den Kartennamen nicht oder ist der Tisch auf
der NAS schon von einer anderen Karte belegt, wählt die Person vor Ort den Tisch
selbst, am Touchscreen oder am Handy. Dazu eine Statistik pro Tisch in Relive, eine
kurze Schlussbilanz auf der Box und ein Hinweis bei auffällig wenig Daten.

**Abwägung:** Die Statusseite braucht keine Anmeldung. Wer im gleichen Netz ist,
kann also eine Karte zuordnen, aber nur eine unklare und nur, bis sie hochgeladen
ist. Die Box zeigt jede Wahl von Hand an, auch in Relive. Auf YouTube geht weiterhin
nur, was Michael anklickt. Das WLAN bleibt dem Touchscreen vorbehalten.

**Umsetzung:**
* `E02` oder `Doppel 7` ergeben einen Vorschlag, den jemand bestätigt. Automatisch
  übernommen wird nichts, sonst wäre ein Tippfehler eine stille Fehlzuordnung.
* Auffällig heisst: weniger als halb so viele Daten wie üblich (Median der Disziplin
  im selben Turnier), ab 4 Karten. Dieselbe Regel für Box und Relive
  (`upload_staging/card_sizes.py`).
* Die Statistik liest nur `upload_cards`. Keine Änderung an der Datenbank.

---

## 2027-01-02 — Datenbank: jeder Thread bekommt seine eigene Verbindung

**Operator-Entscheid:** `open_db()` gibt jedem Thread eine eigene Verbindung zu
`runs.db`. Das Schema bleibt gleich.

**Anlass:** Bisher teilten sich Web-Anfragen, Watcher, Archiv und Auslagerung eine
einzige Verbindung. Python merkt sich vorbereitete Anweisungen pro Verbindung. Führen
zwei Threads dieselbe aus, überschreiben sie sich Parameter und Ergebnis. Aufgefallen
ist es als HTTP 500 (`InterfaceError: bad parameter or other API misuse`). Ein
Belastungstest mit acht Threads zeigte auch falsche Werte ohne Fehlermeldung:
* Windows, Python 3.13: «pausiert» als «nicht pausiert» gelesen, neue Läufe mit der
  Nummer eines anderen, einzelne Läufe doppelt oder gar nicht gespeichert.
* Linux, Python 3.9 und 3.11 (wie im Container): neue Läufe mit der Nummer eines
  anderen, ohne jede Fehlermeldung. Falsches Lesen trat dort im Test nicht auf.

**Umsetzung (`db/schema.py`):**
* Eine Verbindung pro Thread und Datei. Sie wird nie an einen anderen Thread
  weitergegeben; `sqlite3` lehnt das jetzt mit einem Fehler ab.
* Ist die Datenbank besetzt, wartet eine Anweisung bis zu 30 s. Ohne WAL (Rückfall,
  wenn das Laufwerk es nicht kann) dauerte ein Schreiben im Test bis 6,4 s, mehr als
  die 5 s, die Python sonst wartet.
* Journal-Modus und Schema werden einmal pro Datei eingerichtet.

**Verworfen:** ein Lock um die gemeinsame Verbindung. Es müsste jede Abfrage samt
Auslesen umfassen; eine vergessene Stelle brächte den Fehler still zurück.

**Gut zu wissen:** `with conn:` öffnet hier keine Transaktion (`isolation_level=None`),
jede Anweisung gilt für sich. Darum konnten sich Transaktionen auch nicht vermischen:
Es gibt keine. Heute steht in jedem solchen Block nur eine Anweisung. Wer mehrere
zusammen braucht, schreibt ein `BEGIN` dazu.

**Test:** `tests/test_db_threads.py`, scheitert mit der gemeinsamen Verbindung.

---

## 2027-01-01 — Upload-Box: zuhause direkt zur NAS, sonst über Tailscale

**Operator-Entscheid:** Im Heimnetz schickt die Box die Videos direkt an die NAS,
unterwegs weiterhin über Tailscale.

**Anlass, gemessen am 01.01.2027:** je viermal 1 GB von einem PC im WLAN an den
Relive-Port. Direkt 619 bis 665 Mbit/s, über Tailscale 323 bis 390 Mbit/s. Ob der
PC oder die NAS bremst, ist offen; mit dem Pi am Kabel nochmals messen.

**Umsetzung (`upload_box/route.py`):**
* Vor jeder Karte fragt die Box Tailscale mit einem Ping, wo die NAS gerade
  antwortet. Ist das eine private Adresse und antwortet Relive dort, geht die Karte
  direkt dorthin, sonst über Tailscale. Einzustellen gibt es nichts.
* Die bekannte Heimadresse einfach auszuprobieren wurde verworfen: In einer Halle
  kann dieselbe Adresse einem fremden Gerät gehören, und das bekäme das Passwort.
  Der Ping weist die NAS mit ihrem Schlüssel nach.
* Bricht der direkte Weg ab, nimmt die Box zwei Minuten lang Tailscale. Fertige
  Videos einer Karte werden nicht nochmals geschickt.
* Die Statusmeldung an Relive geht immer über Tailscale.

**Folge:** Zuhause gehen Passwort und Videos unverschlüsselt durchs Heimnetz, wie
beim Öffnen von Relive über die Heimadresse. Verworfen: NAS aus dem Internet
erreichbar machen (offener Port, kaum Nutzen in Hallen mit normalem Internet).

---

## 2026-12-29 — Aufteilen nach 12 Stunden, nur neue Karten zusammenfügen

**Operator-Entscheid:** Ein Video ist höchstens 12 Stunden lang. Längere Karten
werden aufgeteilt: immer volle 12 Stunden, der Rest kommt in ein kürzeres Video
(28 h = 12 h + 12 h + 4 h). Die Teile heissen `<Video-Name> (Part 1)`,
`<Video-Name> (Part 2)` und so weiter, in der Datei und im YouTube-Titel.

**Umsetzung:**
* Geteilt wird zwischen zwei Aufnahmen, nie mitten in einer. Ein Teil enthält so
  viele ganze Aufnahmen, wie in 12 h passen. Die Grenze steht in
  `ffmpeg.max_video_hours` (Vorgabe 12). Die Zahl 24 aus `max_files_per_folder`
  gilt nur noch, wenn die Länge einer Aufnahme nicht lesbar ist.
* 24 Aufnahmen der heutigen Kameras ergeben genau 12:00:00. YouTube nennt als
  Grenze «12 hours», ohne zu sagen, ob genau 12 h noch gehen. Lehnt YouTube ein
  solches Video ab: `max_video_hours` auf 11.9 setzen.
* `Part {nummer}` in gespeicherten Titel-Vorlagen wird ignoriert. Es zählte die
  Videos eines Uploads durch, nicht die Teile eines Tisches.

**Pipeline, Anlass Probe auf der NAS:** Ein Lauf verarbeitet nur die neuen Karten
und solche, deren Lauf unterbrochen wurde. Vorher fügte jede neue Karte alle
Karten in `work/` nochmals zusammen. Eine Karte, die während eines Laufs oder
einer Pause ankommt, startet danach von selbst; vorher blieb sie liegen.
Fehlerhafte Karten startet der Operator neu.

---

## 2026-12-29 — Upload-Box: Verbindung, Statusmeldung, Kartennamen

**Operator-Entscheide:**
* **Verbindung zur NAS: Tailscale.** Die Box baut sie selbst auf, kein Router
  muss eingestellt werden. Zugriff nur auf den Relive-Port. Verworfen: eigenes
  WireGuard (offener Port zuhause), Cloudflare Tunnel (100 MB pro Anfrage,
  die Videos haben bis 3 GB).
* **Statusmeldung: neuer Endpunkt `POST /api/box/status`.** `/api/upload/*`
  bleibt unveraendert.
* **Kartennamen: nur `ETnn` und `DTnn`.** `E01`/`D01`, die das
  Windows-Programm annahm, gelten auf der Box als unbekannt.

**Umsetzung der Statusmeldung:** Nur die letzte Meldung zaehlt. Sie liegt als
`box_status.json` neben den Konfigurationen; die Datenbank bleibt unveraendert.

**Folge fuer den Betrieb:** Karten mit altem Namen vor dem Turnier umbenennen.

---

## 2026-05-24 — Test-Material: Panasonic V777, MP4-Modus

**Operator-Input:** Test-Clips stammen von Panasonic V777 im MP4-Modus
(`.MP4`, nicht AVCHD/`.MTS`). Unterordner-Name unter `DCIM/` variiert pro
SD-Karte (Panasonic-Schema: `100PANA`, `101PANA`, ... bzw. proprietaere
Hash-Namen wie `228XDPHH`).

**Konsequenz:**
* Pipeline-Filter `*.mp4` (case-insensitiv) matched die Dateien.
* Haette die Kamera AVCHD geliefert, waere der Filter um `.MTS` zu
  erweitern oder die Kamera auf MP4-Modus umzustellen.
* Variierende DCIM-Unterordnernamen sind genau der Grund, warum
  Luecke A (Auto-Extraktion) wichtig ist — eine fixe Pfad-Annahme
  funktioniert nicht.

---

## 2026-05-24 — Workflow-Referenz: 7 Originalschritte des Operators

**Kontext:** Nach Session-Crash Abgleich des aktuellen Codes gegen den
urspruenglichen Laptop-Workflow.

**Operator-Originalworkflow (Soll-Verhalten):**

1. SD-Karten auf Laptop-Laufwerk D kopieren (`D:\21_Import-SD-Cards`)
2. Videos je SD-Karte aus DCIM-Struktur in flachen Ordner pro Tisch
   sammeln (bis zu 36 Files à ~2 GB, je 30 min)
3. Ergebnis: 24 Ordner Doppel + 24 Ordner Einzel
4. Merge vorbereiten — Umbenennung, ab 25 Videos „Part 2" (YouTube-Cap
   12 h = 24 × 30 min)
5. Merge durchfuehren, Dateiname YouTube-tauglich
6. YouTube-Upload
7. Originale archivieren, hochgeladene Videos loeschen

**Entscheidung:** Diese 7 Schritte sind die Referenz fuer Vollstaendigkeits-
Pruefungen. Abweichungen sind als „Luecke" zu dokumentieren.

**Konsequenz:** Zwei Luecken identifiziert (Luecke A und B, siehe naechste
Eintraege).

---

## 2026-05-24 — Luecke A: SD-Karten-Auto-Extraktion fehlt (Status: offen)

**Problem:** Die NAS-Pipeline erwartet `.MP4`-Dateien flach in `ETxx/`.
Kameras legen die Dateien aber in DCIM-Unterordner mit variierenden Namen
ab (`DCIM/100PANA/`, `DCIM/228XDPHH/`, ...). Schritt 2 des Original-
workflows („Videos rausziehen / flachziehen") ist nicht automatisiert.

**Aktueller Workaround:** Operator legt Dateien manuell flach in `ETxx/`.

**Entscheidung:**
* Fuer ersten End-to-End-Test akzeptiert.
* Auto-Extraktion als GitHub-Issue erfasst — Implementierung NACH
  erfolgreichem End-to-End-Test.

**Anforderungen an die spaetere Loesung:**
* Erkennt DCIM-Struktur rekursiv (egal wie der Unterordner heisst).
* Verschiebt nur `.MP4` / `.MTS`-Dateien, ignoriert Thumbnails / Metadaten.
* Macht das idempotent (mehrfaches Auslesen derselben Karte darf nicht
  zu Doppel-Dateien fuehren).

---

## 2026-05-25 — Luecke B BEHOBEN: Archiv-Flow nimmt jetzt `work_` mit auf

**Fix (Branch `fix/archive-originals-from-work`):**
* Neuer Helper `_archive_sources_for(config)` in `web/services.py` liefert
  `eingang_` + `work_` + `output_` als Archiv-Quellen.
* `build_archive_plan_for()` und `start_archive_async()` nutzen den
  Helper statt jeweils ein eigenes Dict.
* Wirkung: Original-Clips (umbenannt zu `video_*.mp4`, leben nach dem
  eingang→work-Move in `work_<disziplin>/ETxx/`) landen jetzt im
  permanenten HDD-Archiv, bevor das Tiering sie ins 7-Tage-Staging
  schiebt.
* `eingang_` bleibt als Safety-Net drin, fuer den seltenen Fall eines
  Run-Abbruchs vor dem Move.

**Testabdeckung:** `tests/test_archive_service.py` —
* `test_archive_sources_include_work_for_originals` (Helper-Vertrag)
* `test_archive_plan_walks_originals_from_work` (E2E: Datei in
  `work_/ET20/` wird vom Plan eingesammelt)

**Bewusst NICHT geaendert (Out-of-Scope dieser Aenderung):**
* Trennung von „Originale archivieren" und „Uploads loeschen" in zwei
  separate Operator-Aktionen. Heute: ein Knopf archiviert beides auf
  HDD und loescht von SSD. Falls separate Aktionen gewuenscht → eigenes
  Issue.
* Auto-Trigger des Archivs nach Upload-Erfolg. Heute manuell durch
  Operator.

**Urspruengliche Problembeschreibung (Historie):**
* Pipeline-Schritt 3 verschiebt `eingang_<disziplin>/ETxx` →
  `work_<disziplin>/ETxx` (atomarer Rename).
* Nach dem Run ist `eingang_<disziplin>/` leer, die Originale liegen in
  `work_<disziplin>/`.
* Der Archiv-Flow archivierte aber nur `eingang_` (leer) + `output_`.
* Tiering verschiebt `work_` und `output_` auf HDD-Staging, Retention 7
  Tage → danach geloescht.
* Konsequenz: Operator-Wunsch „Originale dauerhaft archivieren"
  (Schritt 8) war nicht erfuellt; Risiko nach echtem Turnier Original-
  Aufnahmen nach 7 Tagen zu verlieren.

---

## 2026-05-24 — Arbeitsweise: Option (a) — End-to-End-Test vor Refactoring

**Entscheidung:** Test mit 15 echten Panasonic-V777-Clips wird VOR dem
Fix von Luecke B durchgezogen.

**Begruendung:**
* Test-Material ist verzichtbar — 7-Tage-Verlust akzeptabel.
* Echtes Kameramaterial deckt Codec-/Timestamp-Probleme auf, die
  Synthetik-Clips nicht zeigen.
* Erster realer Datenpunkt fuer den B2-Estimator (Merge-Dauer).
* Reduziert Doppelarbeit, falls der Test ohnehin Bugs zeigt.

---

## (vor 2026-05-24) — Stream-Copy only, kein Re-Encoding

**Begruendung:** 1-2 TB pro Turnier, NAS ist I/O-bound. `ffmpeg -c copy`
macht aus 36 × 30 min einen 12h-Output in Minuten statt Stunden.

**Konsequenz:** Alle Quell-Clips eines Tisches muessen denselben Codec /
Profile / Container haben. Mischbetrieb (z.B. GoPro + Panasonic am
gleichen Tisch) kann beim Concat fehlschlagen — bisher nicht aufgetreten,
aber als Risiko zu beobachten.

---

## (vor 2026-05-24) — YouTube-Privacy-Default = private

**Begruendung:** Operator schaltet manuell im YouTube-Studio frei.
Verhindert, dass fehlerhafte oder unvollstaendige Uploads oeffentlich
sichtbar werden.

**Konsequenz:** Schritt 7 des Originalworkflows („Videos freigeben") ist
bewusst manuell gehalten. Kein Auto-Publish geplant.

---

## (vor 2026-05-24) — ETxx-Ordnerkonvention (ET + 2-stellige Tischnummer)

**Begruendung:** Eindeutige Tisch-Zuordnung allein aus dem Ordnernamen,
ohne separate Metadaten-Datei. Pipeline lehnt nicht-konforme Ordner ab —
harte Validierung verhindert Fehlzuordnungen.

**Konsequenz:** Operator muss SD-Karten-Inhalt in korrekt benannten
Ordnern ablegen (heute manuell, siehe Luecke A).

---

## (vor 2026-05-24) — 24-Clip-Limit pro Merge, automatisches Part-Splitting

**Abgelöst am 2026-12-29:** geteilt wird nach Länge, siehe oben.

**Begruendung:** YouTube-Cap = 12 h pro Video. 24 × 30 min = 12 h. Ab dem
25. Clip splittet `organize_folders` in `ETxx_1` / `ETxx_2`, der Output
bekommt `Part 1` / `Part 2` im Dateinamen.

---

## (vor 2026-05-24) — Container als root, Host-Port 8080

**Begruendung:** Synology-DSM-spezifisch — Port 5000+5001 sind DSM-intern
reserviert; Shared Folders haben uid-Mismatch ohne root-Container.

---

## (vor 2026-05-24) — Atomare File-Writes (Temp-File + `os.replace`)

**Begruendung:** Status-Dateien (`status_*.json`, `upload_status_*.json`)
duerfen nie halb-geschrieben gelesen werden — das Web-UI pollt alle 3 s.

**Konsequenz:** Jeder Status-Update geht ueber Temp-Datei →
`os.replace`. `fsync` nur bei terminalen Wechseln (Run done, Upload done),
um Disk-I/O niedrig zu halten.
