# 🚀 Railway Deployment – Schritt-für-Schritt

## Übersicht
Der Bot läuft auf Railway in der Cloud — dein Laptop muss nicht mehr an sein.
Der Telegram-Token kommt als sichere Umgebungsvariable, nicht aus der Datei.

---

## Schritt 1: GitHub Repository erstellen

1. Gehe auf **https://github.com/new**
2. Repository-Name: z.B. `bahn-bot`
3. Sichtbarkeit: **Private** (wichtig — enthält deine Chat-IDs!)
4. Klicke **Create repository**

---

## Schritt 2: Bot-Dateien auf GitHub hochladen

Öffne ein Terminal im Bot-Ordner:

```bash
cd ~/Documents/Claude/Projects/Bahnverspätungs\ assistent

# Git initialisieren
git init
git add .
git commit -m "Erster Commit: Bahn-Verspätungs-Bot"

# Mit GitHub verbinden (URL aus deinem neuen Repo kopieren)
git remote add origin https://github.com/DEIN-USERNAME/bahn-bot.git
git branch -M main
git push -u origin main
```

---

## Schritt 3: Railway Account & Projekt

1. Gehe auf **https://railway.app**
2. Klicke **Login with GitHub** — mit deinem GitHub-Account anmelden
3. Klicke **New Project**
4. Wähle **Deploy from GitHub repo**
5. Wähle dein `bahn-bot` Repository aus
6. Railway erkennt das Dockerfile automatisch und startet den Build

---

## Schritt 4: Telegram Token als Umgebungsvariable setzen

1. Im Railway-Projekt auf deinen Service klicken
2. Oben auf **Variables** klicken
3. Klicke **New Variable**
4. Name: `TELEGRAM_TOKEN`
5. Value: `8345839798:AAFYTy8I93STUxhA80LqA9cDXVxvoC8JXGk`
6. Klicke **Add**
7. Railway startet den Bot automatisch neu

---

## Schritt 5: Prüfen ob es läuft

1. Im Railway-Projekt auf **Deployments** klicken
2. Klicke auf das neueste Deployment
3. Klicke auf **View Logs**
4. Du solltest sehen:
   ```
   ✅ Scheduler gestartet
   ✅ Bot läuft – Warte auf Nachrichten...
   ```
5. Schreibe `/start` in Telegram — der Bot antwortet!

---

## Config-Änderungen (z.B. neue Route)

Da Railway aus GitHub deployed, musst du Änderungen an `config.json` in GitHub pushen:

```bash
cd ~/Documents/Claude/Projects/Bahnverspätungs\ assistent
git add config.json
git commit -m "config: neue Route hinzugefügt"
git push
```
Railway deployed automatisch innerhalb von ~2 Minuten.

---

## Kosten

Railway bietet **5$ Guthaben pro Monat kostenlos**.
Ein kleiner Python-Bot verbraucht ca. **0.50–1.00$/Monat** — du bist dauerhaft kostenlos abgedeckt.

---

## Troubleshooting

**Bot antwortet nicht?**
→ Railway → Deployments → Logs prüfen

**"No TELEGRAM_TOKEN"?**
→ Variables tab in Railway — Token korrekt eingetragen?

**Build schlägt fehl?**
→ Logs in Railway zeigen den genauen Fehler
