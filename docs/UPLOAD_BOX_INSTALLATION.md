# Upload-Box: einen frischen Raspberry Pi einrichten

Dauert rund 30 Minuten, davon 15 am Pi. Nochmals starten geht jederzeit, das
Skript macht dort weiter, wo du warst.

**Du brauchst:** Raspberry Pi 5 mit Netzteil, Touch Display 2, eine microSD-Karte
(ab 16 GB), die externe SSD, ein Netzwerkkabel, einen PC, dein Tailscale-Konto
und deine Anmeldung für Relive.

**Vorher erledigt sein muss:** Tailscale läuft auf der NAS, und die Regel für die
Box ist eingetragen (Abschnitt «Tailscale» unten). Das ist einmalig.

## 1 von 3  microSD-Karte beschreiben (am PC)

a) «Raspberry Pi Imager» von raspberrypi.com installieren und starten.
b) Gerät: «Raspberry Pi 5». System: «Raspberry Pi OS (other)», dann
   «Raspberry Pi OS Lite (64-bit)». Speicher: deine microSD-Karte.
c) Bei den Einstellungen: Name `sts-box`, einen Benutzer mit Passwort anlegen,
   Zeitzone Europe/Zurich, SSH einschalten.
d) Schreiben, die Karte in den Pi stecken.

Läuft auf dem Pi schon ein Raspberry Pi OS mit Desktop, geht es auch damit. Das
Skript fragt dann, ob es den Desktop beim Start ausschalten darf.

## 2 von 3  Anschliessen

a) Touch Display anschliessen (Hochformat, keine Einstellung nötig).
b) SSD an einen blauen USB-Anschluss, den USB-Verteiler mit den drei Docks an
   den anderen blauen.
c) Netzwerkkabel zum Router, dann Strom.

## 3 von 3  Einrichten

Am PC eine Eingabeaufforderung öffnen und mit dem Pi verbinden:
`ssh BENUTZER@sts-box.local` (Benutzer aus Schritt 1). Dort eingeben:

```bash
curl -fsSL https://raw.githubusercontent.com/MichaelSaetteli/SwissTablesoccerRelive/main/deploy/box/install.sh | sudo bash
```

Das Skript führt durch sechs Schritte: Programme, SSD, Tailscale, Anmeldung bei
Relive, Autostart, Kontrolle. Die SSD formatiert es nur, wenn du das Wort
FORMATIEREN eintippst; eine SSD, die es schon eingerichtet hat, lässt es in Ruhe.

Am Schluss steht auf dem Touchscreen «Karten einstecken».

## Tailscale (einmalig)

Die Box baut die Verbindung selbst auf, am Router ist nichts einzustellen. Der
persönliche Plan ist gratis und für nicht kommerzielle Nutzung.

**Auf der NAS erledigt am 29.12.2026.** So ist es eingerichtet:

1. Tailscale auf der NAS: Paket für DSM 7 (`x86_64`) von
   <https://pkgs.tailscale.com/stable/>, im Paket-Zentrum über «Manuelle
   Installation». Die Version im Paket-Zentrum unterstützt der Hersteller nicht mehr.
2. In der Tailscale-Verwaltung unter «Access controls» stehen diese Regeln. Die
   mitgelieferte Regel «alle dürfen alles» ist weg, sonst wirkt die Einschränkung
   nicht:

```json
{
  "tagOwners": {
    "tag:upload-box": ["autogroup:admin"],
    "tag:relive-nas": ["autogroup:admin"]
  },
  "grants": [
    {"src": ["autogroup:admin"], "dst": ["*"], "ip": ["*"]},
    {"src": ["tag:upload-box"], "dst": ["tag:relive-nas"], "ip": ["tcp:8080"]}
  ],
  "ssh": [
    {"action": "accept", "src": ["autogroup:admin"], "dst": ["tag:upload-box"],
     "users": ["autogroup:nonroot", "root"]}
  ]
}
```

3. Die NAS hat die Rolle `tag:relive-nas`, und «Key expiry» ist für sie
   ausgeschaltet. Die Rolle allein genügt dafür nicht, wenn sie erst nach dem
   Verbinden dazukommt: Die Anmeldung würde sonst nach 6 Monaten ablaufen.

Damit erreicht die Box nur Relive auf der NAS und sonst nichts, und die NAS von
sich aus gar kein Gerät. Du erreichst beide von überall. Die Box bekommt ihre
Rolle beim Einrichten, ihre Anmeldung läuft darum nicht ab.

## Betrieb

* **Updates** kommen von selbst: Die Box schaut jede Stunde, ob es auf `main`
  etwas Neues gibt. Sie wartet, bis nicht kopiert und nicht hochgeladen wird.
  Antwortet die neue Version nicht, geht sie auf die alte zurück und versucht
  diese Version nie wieder. Die laufende Version steht in Relive, Tab «System».
* **WLAN:** auf dem Touchscreen unten rechts «WLAN einrichten». Vom Handy aus geht
  das absichtlich nicht. Netze mit Firmen-Anmeldung oder mit einer Anmeldeseite im
  Browser gehen nicht, dafür das Kabel nehmen.
* **Tempo zuhause:** Hängt die Box im selben Netz wie die NAS, am besten am Kabel,
  schickt sie die Videos direkt dorthin. Das ist schneller als über Tailscale und
  geht von selbst. Welchen Weg sie nimmt, steht im Protokoll (erster Befehl unten)
  als `Way to the NAS: direct` oder `configured address` (über Tailscale).
* **Von fern hineinschauen** (PC mit Tailscale): `ssh root@sts-upload-box`

| Wozu | Befehl auf der Box |
|---|---|
| Was läuft gerade? | `journalctl -u sts-upload-box -n 100` |
| Neu starten | `systemctl restart sts-upload-box` |
| Update sofort | `systemctl start sts-upload-box-update` |
| Bildschirm neu starten | `systemctl restart sts-upload-box-screen` |

## Gut zu wissen

* Die Anmeldung für Relive liegt auf der Box in einer Datei, die nur root lesen
  darf, aber unverschlüsselt. Kommt die Box weg: Passwort von Relive ändern und die
  Box in der Tailscale-Verwaltung entfernen.
* Zuhause gehen Passwort und Videos unverschlüsselt durchs Heimnetz, wie beim
  Öffnen von Relive über die Heimadresse. Unterwegs ist alles verschlüsselt.
* Was auf `main` kommt, läuft innert einer Stunde auf der Box, mit allen Rechten.
* Wurde die Box von einem anderen Branch eingerichtet (`... | sudo bash -s -- <branch>`),
  folgt sie diesem. Zurück auf `main`: den normalen Befehl nochmals starten.
