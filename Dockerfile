FROM python:3.11-slim

WORKDIR /app

# Abhängigkeiten zuerst installieren (Docker-Cache nutzen)
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Bot-Dateien kopieren
COPY . .

CMD ["python", "bot.py"]
