# 🚆 Bahn-Verspätungs-Bot – Setup-Anleitung

## Was macht der Bot?

- Benachrichtigt dich automatisch zu frei wählbaren Uhrzeiten über deine Bahnverbindung
- Zeigt an, ob der Zug **pünktlich** ist oder wie viele **Minuten Verspätung** er hat
- Schlägt bei Verspätung **schnellere Alternativverbindungen** vor
- Nutzt die kostenlose DB-API (`v6.db.transport.rest`) – **kein API-Key nötig**

---

## Schritt 1: Telegram-Bot erstellen

1. Öffne Telegram und suche nach **@BotFather**
2. Sende: `/newbot`
3. Gib deinem Bot einen Namen, z.B. `Mein Bahn Bot`
4. Gib einen Benutzernamen ein (muss auf `bot` enden), z.B. `mein_bahn_verspätung_bot`
5. BotFather schickt dir einen **Token** – sieht so aus:
   ```
   1234567890:ABCdefGHIjklMNOpqrSTUvwxYZ
   ```
6. Kopiere diesen Token

---

## Schritt 2: Token eintragen

Öffne die Datei `config.json` und ersetze `DEIN_TOKEN_HIER` mit deinem Token:

```json
{
  "telegram_token": "1234567890:ABCdefGHIjklMNOpqrSTUvwxYZ",
  "chat_ids": [],
  "routes": [],
  "schedules": [],
  "delay_threshold_minutes": 5
}
```

---

## Schritt 3: Python & Pakete installieren

Du benötigst **Python 3.11 oder neuer**.

### Python installieren (falls nötig)
- Windows: https://www.python.org/downloads/
- Mac: `brew install python` oder https://www.python.org/downloads/

### Pakete installieren

Öffne ein Terminal/Eingabeaufforderung im Ordner des Bots und führe aus:

```bash
pip install -r requirements.txt
```

---

## Schritt 4: Bot starten

```bash
python bot.py
```

Du siehst dann:
```
✅ Scheduler gestartet
✅ Bot läuft – Warte auf Nachrichten...
```

---

## Schritt 5: Bot einrichten (in Telegram)

Öffne dein Telegram und schreibe deinem Bot:

### `/start`
Registriert deine Chat-ID und zeigt alle Befehle.

### `/addroute`
Fügt eine Route hinzu. Der Bot fragt dich:
- **Startbahnhof** (z.B. `München Hbf`)
- **Zielbahnhof** (z.B. `Augsburg Hbf`)

Wenn mehrere Bahnhöfe gefunden werden, kannst du den richtigen auswählen.

### `/addschedule`
Legt fest, wann du benachrichtigt werden willst:
- Route auswählen
- Uhrzeit eingeben (z.B. `07:30`)
- Wochentage auswählen (z.B. Mo–Fr)

### `/check`
Führt eine sofortige manuelle Prüfung durch.

---

## Befehle im Überblick

| Befehl | Beschreibung |
|--------|-------------|
| `/start` | Bot starten & Chat-ID registrieren |
| `/addroute` | Neue Route hinzufügen |
| `/routes` | Alle Routen anzeigen |
| `/addschedule` | Benachrichtigungszeit hinzufügen |
| `/schedules` | Alle Zeitpläne anzeigen |
| `/check` | Jetzt manuell prüfen |
| `/deleteroute` | Route löschen |
| `/deleteschedule` | Zeitplan löschen |
| `/settings` | Einstellungen (Verspätungs-Schwellenwert) |
| `/help` | Hilfe anzeigen |

---

## Wochentage-Format

| Eingabe | Bedeutung |
|---------|-----------|
| `mon-fri` | Montag bis Freitag |
| `mon-sun` | Täglich |
| `sat,sun` | Nur Wochenende |
| `mon,wed,fri` | Montag, Mittwoch, Freitag |
| `tue-thu` | Dienstag bis Donnerstag |

---

## Beispiel-Ablauf

```
Du:  /addroute
Bot: Gib den Startbahnhof ein:
Du:  München Hbf
Bot: ✅ Gefunden: München Hbf
     Gib nun den Zielbahnhof ein:
Du:  Nürnberg
Bot: [Auswahl: Nürnberg Hbf / Nürnberg Nord / ...]
Du:  [klickt Nürnberg Hbf]
Bot: ✅ Route gespeichert!

Du:  /addschedule
Bot: Wähle die Route:
Du:  [klickt München → Nürnberg]
Bot: Uhrzeit eingeben:
Du:  07:15
Bot: An welchen Tagen?
Du:  [klickt Mo–Fr]
Bot: ✅ Zeitplan gespeichert!
```

Jeden Werktag um 07:15 Uhr bekommst du dann:

```
🚆 München Hbf → Nürnberg Hbf
━━━━━━━━━━━━━━━━━━━━━━━━━━━━
⚠️ Verspätung: +8 Minuten
🕐 Abfahrt: ~~07:22~~ → 07:30 Uhr
🏁 Ankunft: 08:45 Uhr (+8 Min.)
🚄 ICE 1234
🔄 Umstiege: 0

📋 Frühere Alternativen:
🔀 Alternative 1: 07:18 → 08:35 Uhr
   🚄 ICE 726

📡 Automatische Abfrage: 09.04.2026 07:15 Uhr
```

---

## Bot dauerhaft laufen lassen

Damit der Bot auch läuft wenn das Terminal geschlossen ist:

### Windows: Als Hintergrundprozess
```bat
start /B python bot.py
```
Oder erstelle eine `.bat`-Datei mit diesem Inhalt und starte sie beim Windows-Autostart.

### Mac/Linux: Mit nohup
```bash
nohup python bot.py &
```

### Als Windows-Dienst (empfohlen für Dauerbetrieb)
Verwende [NSSM](https://nssm.cc/) um den Bot als Windows-Dienst zu registrieren.

---

## Verspätungs-Schwellenwert anpassen

Mit `/settings` kannst du einstellen, ab wie vielen Minuten Verspätung Alternativen vorgeschlagen werden (Standard: 5 Minuten).

---

## Daten & Datenschutz

- Alle Daten (Routen, Zeitpläne, Token) werden lokal in `config.json` gespeichert
- Die DB-API (`v6.db.transport.rest`) ist kostenlos und benötigt keinen Account
- Es werden keine persönlichen Daten an externe Server übermittelt (außer Bahnhofssuchen an die DB-API)

---

## Fehlerbehebung

**Bot antwortet nicht?**
- Prüfe ob `python bot.py` noch läuft
- Stelle sicher dass du `/start` geschickt hast

**Keine Verbindungen gefunden?**
- Prüfe die Bahnhofsnamen (exakte Schreibweise verwenden)
- Teste mit `/check`

**Paket-Fehler beim Installieren?**
- Python 3.11+ wird benötigt: `python --version`
- Versuche: `pip3 install -r requirements.txt`
