#!/usr/bin/env python3
"""
╔══════════════════════════════════════════════════════╗
║       Bahn-Verspätungs-Bot für Telegram              ║
║  Echtzeit-Info zu Zügen, Verspätungen & Alternativen ║
╚══════════════════════════════════════════════════════╝

Verwendete API: v6.db.transport.rest (kostenlos, kein API-Key nötig)
"""

import json
import logging
import os
import uuid
import asyncio
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from typing import Optional

import httpx
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application, CommandHandler, ContextTypes,
    ConversationHandler, MessageHandler, filters,
    CallbackQueryHandler
)
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

# ──────────────────────────────────────────
# Logging
# ──────────────────────────────────────────
logging.basicConfig(
    format="%(asctime)s │ %(name)s │ %(levelname)s │ %(message)s",
    level=logging.INFO,
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler("bahn_bot.log", encoding="utf-8")
    ]
)
logger = logging.getLogger(__name__)

# ──────────────────────────────────────────
# Konstanten
# ──────────────────────────────────────────
# config.json immer relativ zur bot.py-Datei suchen
CONFIG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")
TZ = ZoneInfo("Europe/Berlin")
DB_API = "https://v6.db.transport.rest"
HTTP_TIMEOUT = 20  # Sekunden

# Konversations-States
(
    STATE_ROUTE_FROM,
    STATE_ROUTE_TO,
    STATE_ROUTE_CONFIRM,
    STATE_SCHED_ROUTE,
    STATE_SCHED_TIME,
    STATE_SCHED_DAYS,
    STATE_SCHED_CONFIRM,
    STATE_DEL_ROUTE,
    STATE_DEL_SCHED,
    STATE_CHECK_ROUTE,
) = range(10)


# ══════════════════════════════════════════
# KONFIGURATION
# ══════════════════════════════════════════

def load_config() -> dict:
    """Lädt die Konfiguration aus config.json."""
    if os.path.exists(CONFIG_FILE):
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {
        "telegram_token": os.getenv("TELEGRAM_TOKEN", ""),
        "chat_ids": [],
        "routes": [],
        "schedules": [],
        "delay_threshold_minutes": 5,
    }


def save_config(config: dict):
    """Speichert die Konfiguration in config.json."""
    with open(CONFIG_FILE, "w", encoding="utf-8") as f:
        json.dump(config, f, ensure_ascii=False, indent=2)


# ══════════════════════════════════════════
# DEUTSCHE BAHN API
# ══════════════════════════════════════════

async def api_search_station(name: str) -> list[dict]:
    """
    Sucht Bahnhöfe anhand eines Namens.
    Filtert Bus-only-Haltestellen heraus und bevorzugt Bahn/S-Bahn/U-Bahn-Stationen.
    """
    async with httpx.AsyncClient(timeout=HTTP_TIMEOUT) as client:
        try:
            resp = await client.get(
                f"{DB_API}/locations",
                params={
                    "query": name,
                    "results": 10,
                    "stops": "true",
                    "addresses": "false",
                    "poi": "false",
                    "language": "de",
                }
            )
            resp.raise_for_status()
            all_stops = resp.json()

            # Bevorzuge Stationen mit Bahn/S-Bahn/U-Bahn/Tram-Produkten
            def station_score(s: dict) -> int:
                p = s.get("products") or {}
                score = 0
                if p.get("nationalExpress") or p.get("national"):
                    score += 10  # Fernverkehr (ICE/IC)
                if p.get("regionalExp") or p.get("regional"):
                    score += 8   # Regionalzug
                if p.get("suburban"):
                    score += 6   # S-Bahn
                if p.get("subway"):
                    score += 5   # U-Bahn
                if p.get("tram"):
                    score += 3   # Tram
                if p.get("bus"):
                    score += 1   # Bus (niedrigste Priorität)
                return score

            # Sortiere: höchster Score zuerst, reine Bus-Stationen ans Ende
            ranked = sorted(all_stops, key=station_score, reverse=True)

            # Entferne doppelte Namen (behalte besten Treffer)
            seen_names = set()
            unique = []
            for s in ranked:
                n = s.get("name", "")
                if n not in seen_names:
                    seen_names.add(n)
                    unique.append(s)

            return unique[:5]
        except Exception as e:
            logger.error(f"Fehler bei Bahnhofssuche '{name}': {e}")
            return []


async def api_search_journeys(
    from_id: str,
    to_id: str,
    departure: datetime,
    results: int = 5
) -> list[dict]:
    """
    Sucht Verbindungen zwischen zwei Bahnhöfen ab einem Zeitpunkt.
    Gibt Echtzeit-Daten inklusive Verspätungen zurück.
    """
    async with httpx.AsyncClient(timeout=HTTP_TIMEOUT) as client:
        try:
            resp = await client.get(
                f"{DB_API}/journeys",
                params={
                    "from": from_id,
                    "to": to_id,
                    "departure": departure.isoformat(),
                    "results": results,
                    "stopovers": "false",
                    "polylines": "false",
                    "language": "de",
                    # Alle Verkehrsmittel explizit aktivieren
                    "nationalExpress": "true",
                    "national": "true",
                    "regionalExp": "true",
                    "regional": "true",
                    "suburban": "true",
                    "subway": "true",
                    "tram": "true",
                    "bus": "true",
                    "ferry": "false",
                }
            )
            resp.raise_for_status()
            return resp.json().get("journeys", [])
        except Exception as e:
            logger.error(f"Fehler bei Verbindungssuche: {e}")
            return []


# ══════════════════════════════════════════
# NACHRICHTENFORMATIERUNG
# ══════════════════════════════════════════

def _format_time(iso_str: Optional[str]) -> str:
    """Formatiert ISO-Zeitstring zu HH:MM."""
    if not iso_str:
        return "?"
    try:
        dt = datetime.fromisoformat(iso_str)
        return dt.strftime("%H:%M")
    except Exception:
        return "?"


def _delay_minutes(delay_seconds: Optional[int]) -> int:
    """Wandelt Verspätung in Sekunden in Minuten um."""
    if not delay_seconds:
        return 0
    return round(delay_seconds / 60)


def _format_leg(leg: dict, num: int) -> str:
    """Formatiert einen einzelnen Streckenabschnitt (Leg)."""
    line = leg.get("line") or {}
    name = line.get("name") or "Fußweg"
    direction = leg.get("direction") or ""
    product = line.get("productName") or ""
    cancelled = leg.get("cancelled", False)

    origin = leg.get("origin") or {}
    destination = leg.get("destination") or {}
    origin_name = origin.get("name") or "?"
    dest_name = destination.get("name") or "?"

    dep = leg.get("departure") or leg.get("plannedDeparture")
    arr = leg.get("arrival") or leg.get("plannedArrival")
    dep_delay = _delay_minutes(leg.get("departureDelay"))
    arr_delay = _delay_minutes(leg.get("arrivalDelay"))

    dep_str = _format_time(dep)
    arr_str = _format_time(arr)

    # Icon je nach Verkehrsmittel
    p = product.lower()
    if "ice" in p or "ic" in p or "ec" in p:
        icon = "🚄"
    elif "re" in p or "rb" in p or "regional" in p:
        icon = "🚆"
    elif "s-bahn" in p or "s " in p or p.startswith("s"):
        icon = "🚇"
    elif "u-bahn" in p or "u " in p or p.startswith("u"):
        icon = "Ⓜ️"
    elif "bus" in p:
        icon = "🚌"
    elif "tram" in p or "straßenbahn" in p:
        icon = "🚋"
    elif leg.get("walking"):
        icon = "🚶"
    else:
        icon = "🚄"

    if cancelled:
        return f"  {num}️⃣ {icon} ~~{name}~~ *FÄLLT AUS*\n"

    # Richtung des Zugs
    dir_str = f" Ri. {direction}" if direction else ""

    # Verspätungs-Info
    delay_str = f" *(+{dep_delay})*" if dep_delay > 0 else ""

    msg = f"  {num}️⃣ {icon} *{name}*{dir_str}\n"
    msg += f"       {origin_name} {dep_str}{delay_str}"
    msg += f" → {dest_name} {arr_str}\n"

    return msg


def format_journey(journey: dict, num: int, label: str = "") -> str:
    """Formatiert eine komplette Verbindung mit allen Legs."""
    legs = journey.get("legs", [])
    if not legs:
        return ""

    first = legs[0]
    last = legs[-1]

    actual_dep = first.get("departure") or first.get("plannedDeparture")
    actual_arr = last.get("arrival") or last.get("plannedArrival")
    dep_delay = _delay_minutes(first.get("departureDelay"))
    arr_delay = _delay_minutes(last.get("arrivalDelay"))
    cancelled = any(leg.get("cancelled", False) for leg in legs)
    changes = len(legs) - 1

    dep_str = _format_time(actual_dep)
    arr_str = _format_time(actual_arr)

    # Kopfzeile
    if label:
        msg = f"\n*{label}*\n"
    else:
        msg = f"\n*Verbindung {num}:*\n"

    # Status
    if cancelled:
        msg += "🚫 *FÄLLT AUS*\n"
    elif dep_delay == 0 and arr_delay == 0:
        msg += f"✅ Pünktlich │ {dep_str} → {arr_str} Uhr │ {changes} Umstieg{'e' if changes != 1 else ''}\n"
    else:
        delay_info = f"+{dep_delay} Min." if dep_delay > 0 else "pünktlich"
        arr_info = f" (+{arr_delay})" if arr_delay > 0 else ""
        msg += f"⚠️ {delay_info} │ {dep_str} → {arr_str}{arr_info} Uhr │ {changes} Umstieg{'e' if changes != 1 else ''}\n"

    # Alle Legs einzeln
    for i, leg in enumerate(legs, 1):
        if leg.get("walking"):
            walk_dist = leg.get("distance")
            if walk_dist and walk_dist < 200:
                continue  # Kurze Fußwege überspringen
        msg += _format_leg(leg, i)

    return msg


# ══════════════════════════════════════════
# KERNFUNKTION: PRÜFEN & BENACHRICHTIGEN
# ══════════════════════════════════════════

async def check_and_notify(
    app: Application,
    route: dict,
    chat_id: str,
    config: dict,
    manual: bool = False
):
    """
    Prüft die nächsten Verbindungen für eine Route und sendet
    eine Telegram-Nachricht mit allen Alternativen.
    """
    now = datetime.now(TZ)

    logger.info(
        f"Prüfe Verbindung: {route['from_name']} → {route['to_name']} "
        f"(Chat: {chat_id})"
    )

    try:
        journeys = await api_search_journeys(
            route["from_id"], route["to_id"], now, results=8
        )
    except Exception as e:
        await app.bot.send_message(
            chat_id=chat_id,
            text=f"⚠️ Fehler beim Abrufen der Bahndaten:\n`{e}`",
            parse_mode="Markdown"
        )
        return

    if not journeys:
        await app.bot.send_message(
            chat_id=chat_id,
            text=(
                f"❌ Keine Verbindungen gefunden für:\n"
                f"*{route['from_name']}* → *{route['to_name']}*\n\n"
                f"_Abfrage: {now.strftime('%d.%m.%Y %H:%M')} Uhr_"
            ),
            parse_mode="Markdown"
        )
        return

    # ── Kopfzeile ──
    msg = f"🚆 *{route['from_name']} → {route['to_name']}*\n"
    msg += "━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"

    # ── Immer die nächsten 3 Verbindungen zeigen ──
    shown = 0
    for journey in journeys:
        if shown >= 3:
            break
        legs = journey.get("legs", [])
        if not legs:
            continue
        # Ausgefallene trotzdem zeigen (aber markiert)
        label_text = "Nächste Verbindung" if shown == 0 else f"Alternative {shown}"
        msg += format_journey(journey, shown + 1, label=label_text)
        shown += 1

    if shown == 0:
        msg += "\n_Keine passenden Verbindungen gefunden._"

    # ── Fußzeile ──
    label = "Manuelle Abfrage" if manual else "Automatische Abfrage"
    msg += f"\n_📡 {label}: {now.strftime('%d.%m.%Y %H:%M')} Uhr_"

    await app.bot.send_message(
        chat_id=chat_id,
        text=msg,
        parse_mode="Markdown"
    )


# ══════════════════════════════════════════
# VERGLEICHSFUNKTION
# ══════════════════════════════════════════

def format_comparison_result(comparison: dict, results: list, now: datetime, manual: bool) -> str:
    """Formatiert die Vergleichsnachricht für mehrere Startbahnhöfe."""
    msg = f"🗺️ *Wohin fahren? – Abfahrtsvergleich*\n"
    msg += "━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
    msg += f"📍 Ziel: *{comparison['to_name']}*\n\n"

    best_arr_dt = None
    best_label = None

    for i, res in enumerate(results):
        origin = res["origin"]
        journey = res.get("journey")
        drive_min = origin.get("drive_minutes", 0)
        letter = chr(65 + i)  # A, B, C ...

        msg += f"🚗 *Option {letter}: {origin['station_name']}* (~{drive_min} Min. Fahrt)\n"

        if not journey:
            msg += "   ❌ Keine Verbindung gefunden\n\n"
            continue

        legs = journey.get("legs", [])
        if not legs:
            msg += "   ❌ Keine Verbindungsdaten\n\n"
            continue

        first = legs[0]
        last = legs[-1]

        actual_dep = first.get("departure") or first.get("plannedDeparture")
        actual_arr = last.get("arrival") or last.get("plannedArrival")
        dep_delay = _delay_minutes(first.get("departureDelay"))
        arr_delay = _delay_minutes(last.get("arrivalDelay"))
        cancelled = any(leg.get("cancelled", False) for leg in legs)

        dep_str = _format_time(actual_dep)
        arr_str = _format_time(actual_arr)

        # Abfahrtszeit und Status
        if cancelled:
            msg += f"   🚫 Zug fällt aus! (geplant {dep_str})\n"
        elif dep_delay == 0:
            msg += f"   ✅ Abfahrt {dep_str} Uhr – pünktlich\n"
        else:
            msg += f"   ⚠️ Abfahrt {dep_str} Uhr *(+{dep_delay} Min. Verspätung)*\n"

        # Ankunft
        arr_info = f" *(+{arr_delay} Min.)*" if arr_delay > 0 else ""
        msg += f"   🏁 Ankunft: *{arr_str}* Uhr{arr_info}\n"

        # Zugname + Richtung (nur erster Leg)
        line = first.get("line") or {}
        train_name = line.get("name") or ""
        direction = first.get("direction") or ""
        if train_name:
            dir_str = f" → {direction}" if direction else ""
            msg += f"   🚆 {train_name}{dir_str}\n"

        msg += "\n"

        # Besten Kandidaten ermitteln
        if not cancelled and actual_arr:
            try:
                arr_dt = datetime.fromisoformat(actual_arr)
                if best_arr_dt is None or arr_dt < best_arr_dt:
                    best_arr_dt = arr_dt
                    best_label = f"Option {letter}: {origin['station_name']}"
            except Exception:
                pass

    # Empfehlung
    if best_label and len([r for r in results if r.get("journey")]) > 1:
        msg += f"⭐ *Empfehlung: {best_label}*\n"

    label = "Manuelle Abfrage" if manual else "Automatische Abfrage"
    msg += f"\n_📡 {label}: {now.strftime('%d.%m.%Y %H:%M')} Uhr_"
    return msg


async def check_comparison(
    app: Application,
    comparison: dict,
    chat_id: str,
    config: dict,
    manual: bool = False
):
    """Vergleicht Verbindungen von mehreren Startbahnhöfen zum gleichen Ziel."""
    now = datetime.now(TZ)

    logger.info(f"Starte Vergleich: {comparison['name']} (Chat: {chat_id})")

    results = []
    for origin in comparison.get("origins", []):
        drive_min = origin.get("drive_minutes", 0)
        # Früheste mögliche Abfahrt = jetzt + Fahrzeit zum Bahnhof
        earliest = now + timedelta(minutes=drive_min)

        journeys = await api_search_journeys(
            origin["station_id"],
            comparison["to_id"],
            earliest,
            results=3
        )

        best_journey = None
        for j in journeys:
            legs = j.get("legs", [])
            if legs and not any(leg.get("cancelled") for leg in legs):
                best_journey = j
                break

        results.append({
            "origin": origin,
            "journey": best_journey,
        })

    msg = format_comparison_result(comparison, results, now, manual)

    await app.bot.send_message(
        chat_id=chat_id,
        text=msg,
        parse_mode="Markdown"
    )


# ══════════════════════════════════════════
# SCHEDULER
# ══════════════════════════════════════════

def setup_scheduler(app: Application, scheduler: AsyncIOScheduler, config: dict):
    """Richtet alle geplanten Checks ein (Routen + Vergleiche)."""
    scheduler.remove_all_jobs()

    comparisons_by_id = {c["id"]: c for c in config.get("comparisons", [])}

    for sched in config.get("schedules", []):
        time_str = sched.get("time", "08:00")
        days = sched.get("days", "mon-fri")
        enabled = sched.get("enabled", True)
        sched_type = sched.get("type", "route")

        if not enabled:
            continue

        try:
            hour, minute = map(int, time_str.split(":"))
        except ValueError:
            logger.error(f"Ungültige Zeit '{time_str}', überspringe.")
            continue

        if sched_type == "comparison":
            comp_id = sched.get("comparison_id")
            comparison = comparisons_by_id.get(comp_id)
            if not comparison:
                logger.warning(f"Vergleich '{comp_id}' nicht gefunden, überspringe.")
                continue
            for chat_id in config.get("chat_ids", []):
                job_id = f"comp_{comp_id}_{time_str}_{chat_id}"
                scheduler.add_job(
                    check_comparison,
                    CronTrigger(hour=hour, minute=minute, day_of_week=days, timezone=TZ),
                    kwargs={"app": app, "comparison": comparison,
                            "chat_id": chat_id, "config": config},
                    id=job_id,
                    replace_existing=True,
                    misfire_grace_time=300
                )
                logger.info(f"✅ Vergleichs-Job: {comparison['name']} um {time_str} ({days})")

        else:
            route_id = sched.get("route_id")
            route = next(
                (r for r in config.get("routes", []) if r["id"] == route_id), None
            )
            if not route:
                logger.warning(f"Route '{route_id}' nicht gefunden, überspringe.")
                continue
            for chat_id in config.get("chat_ids", []):
                job_id = f"{route_id}_{time_str}_{chat_id}"
                scheduler.add_job(
                    check_and_notify,
                    CronTrigger(hour=hour, minute=minute, day_of_week=days, timezone=TZ),
                    kwargs={"app": app, "route": route,
                            "chat_id": chat_id, "config": config},
                    id=job_id,
                    replace_existing=True,
                    misfire_grace_time=300
                )
                logger.info(
                    f"✅ Job: {route['from_name']} → {route['to_name']} "
                    f"um {time_str} ({days})"
                )


# ══════════════════════════════════════════
# TELEGRAM-BEFEHLE
# ══════════════════════════════════════════

async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Begrüßungsnachricht und Chat-ID registrieren."""
    config = load_config()
    chat_id = str(update.effective_chat.id)

    if chat_id not in config.get("chat_ids", []):
        config.setdefault("chat_ids", []).append(chat_id)
        save_config(config)
        logger.info(f"Neue Chat-ID registriert: {chat_id}")

    text = (
        "🚆 *Bahn-Verspätungs-Bot*\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "Ich informiere dich automatisch über deine Bahnverbindungen "
        "und melde Verspätungen mit Alternativen.\n\n"
        "*📋 Befehle:*\n"
        "➕ /addroute – Neue Route hinzufügen\n"
        "📍 /routes – Alle Routen anzeigen\n"
        "⏰ /addschedule – Benachrichtigungszeit hinzufügen\n"
        "📅 /schedules – Alle Zeitpläne anzeigen\n"
        "🔍 /check – Jetzt manuell prüfen\n"
        "🗺️ /checkcomparison – Bahnhof-Vergleich jetzt prüfen\n"
        "🗑 /deleteroute – Route löschen\n"
        "🗑 /deleteschedule – Zeitplan löschen\n"
        "⚙️ /settings – Einstellungen\n"
        "ℹ️ /help – Hilfe anzeigen\n\n"
        f"_Deine Chat-ID: `{chat_id}`_"
    )
    await update.message.reply_text(text, parse_mode="Markdown")


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Hilfetext anzeigen."""
    text = (
        "ℹ️ *Hilfe – Bahn-Verspätungs-Bot*\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "*Wie es funktioniert:*\n"
        "1. Füge eine Route hinzu (/addroute)\n"
        "2. Lege Benachrichtigungszeiten fest (/addschedule)\n"
        "3. Der Bot prüft automatisch zur eingestellten Zeit\n"
        "4. Du bekommst eine Nachricht mit Echtzeit-Status\n\n"
        "*Verspätungs-Schwellenwert:*\n"
        "Alternativen werden ab einer Verspätung von "
        f"{load_config().get('delay_threshold_minutes', 5)} Minuten vorgeschlagen.\n"
        "Änderbar via /settings\n\n"
        "*Wochentage-Format:*\n"
        "`mon-fri` – Montag bis Freitag\n"
        "`mon,wed,fri` – Bestimmte Tage\n"
        "`mon-sun` – Täglich\n"
        "`sat,sun` – Wochenende\n\n"
        "*Tipp:* Mit /check kannst du jederzeit manuell prüfen!"
    )
    await update.message.reply_text(text, parse_mode="Markdown")


# ── Route hinzufügen (Konversation) ──

async def cmd_addroute(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Startet den Dialog zum Hinzufügen einer Route."""
    await update.message.reply_text(
        "📍 *Neue Route hinzufügen*\n\n"
        "Gib den *Startbahnhof* ein:\n"
        "_(z.B. München Hbf, Berlin Hbf, Hamburg-Altona)_",
        parse_mode="Markdown"
    )
    return STATE_ROUTE_FROM


def _make_station_label(s: dict) -> str:
    """Erstellt ein lesbares Label für eine Haltestelle inkl. Verkehrsmittel-Icons."""
    p = s.get("products") or {}
    icons = []
    if p.get("nationalExpress") or p.get("national"):
        icons.append("🚄")
    if p.get("regionalExp") or p.get("regional"):
        icons.append("🚆")
    if p.get("suburban"):
        icons.append("🚇")
    if p.get("subway"):
        icons.append("Ⓜ️")
    if p.get("tram"):
        icons.append("🚋")
    if icons:
        return f"{' '.join(icons)} {s['name']}"
    return s["name"]


async def state_route_from(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Sucht den Startbahnhof – zeigt immer eine Auswahl."""
    query = update.message.text.strip()
    await update.message.reply_text(f"🔍 Suche *{query}*...", parse_mode="Markdown")

    stations = await api_search_station(query)
    if not stations:
        await update.message.reply_text(
            "❌ Kein Bahnhof gefunden. Tipp: Versuche den genauen Namen,\n"
            "z.B. *Elmshorn* statt *Elmshorn Hbf*:",
            parse_mode="Markdown"
        )
        return STATE_ROUTE_FROM

    # Immer Auswahl anzeigen (nie automatisch nehmen)
    keyboard = [
        [InlineKeyboardButton(_make_station_label(s), callback_data=f"from__{s['id']}__{s['name']}")]
        for s in stations
    ]
    reply_markup = InlineKeyboardMarkup(keyboard)
    await update.message.reply_text(
        "🚉 Bitte wähle den richtigen *Startbahnhof*:\n"
        "_(Icons: 🚄 Fernzug │ 🚆 Regional │ 🚇 S-Bahn │ Ⓜ️ U-Bahn)_",
        parse_mode="Markdown",
        reply_markup=reply_markup
    )
    context.user_data["from_candidates"] = {s["id"]: s for s in stations}
    return STATE_ROUTE_FROM


async def callback_from_station(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Callback für Startbahnhof-Auswahl."""
    query = update.callback_query
    await query.answer()
    _, station_id, station_name = query.data.split("__", 2)
    candidates = context.user_data.get("from_candidates", {})
    context.user_data["from_station"] = candidates.get(station_id, {
        "id": station_id, "name": station_name
    })
    await query.edit_message_text(
        f"✅ Start: *{station_name}*\n\nGib nun den *Zielbahnhof* ein:",
        parse_mode="Markdown"
    )
    return STATE_ROUTE_TO


async def state_route_to(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Sucht den Zielbahnhof – zeigt immer eine Auswahl."""
    query = update.message.text.strip()
    await update.message.reply_text(f"🔍 Suche *{query}*...", parse_mode="Markdown")

    stations = await api_search_station(query)
    if not stations:
        await update.message.reply_text(
            "❌ Kein Bahnhof gefunden. Tipp: Versuche den genauen Namen,\n"
            "z.B. *Rödingsmarkt* statt *Rödingsmarkt U*:",
            parse_mode="Markdown"
        )
        return STATE_ROUTE_TO

    # Immer Auswahl anzeigen
    keyboard = [
        [InlineKeyboardButton(_make_station_label(s), callback_data=f"to__{s['id']}__{s['name']}")]
        for s in stations
    ]
    reply_markup = InlineKeyboardMarkup(keyboard)
    await update.message.reply_text(
        "🏁 Bitte wähle den richtigen *Zielbahnhof*:\n"
        "_(Icons: 🚄 Fernzug │ 🚆 Regional │ 🚇 S-Bahn │ Ⓜ️ U-Bahn)_",
        parse_mode="Markdown",
        reply_markup=reply_markup
    )
    context.user_data["to_candidates"] = {s["id"]: s for s in stations}
    return STATE_ROUTE_TO


async def callback_to_station(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Callback für Zielbahnhof-Auswahl."""
    query = update.callback_query
    await query.answer()
    _, station_id, station_name = query.data.split("__", 2)
    candidates = context.user_data.get("to_candidates", {})
    context.user_data["to_station"] = candidates.get(station_id, {
        "id": station_id, "name": station_name
    })
    from_name = context.user_data["from_station"]["name"]
    keyboard = [
        [InlineKeyboardButton("✅ Ja, speichern", callback_data="route_confirm_yes")],
        [InlineKeyboardButton("❌ Abbrechen", callback_data="route_confirm_no")],
    ]
    await query.edit_message_text(
        f"Route bestätigen?\n\n"
        f"🚉 *{from_name}*\n"
        f"   ↓\n"
        f"🏁 *{station_name}*",
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup(keyboard)
    )
    return STATE_ROUTE_CONFIRM


async def _confirm_route(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Zeigt Bestätigungsdialog für neue Route."""
    from_name = context.user_data["from_station"]["name"]
    to_name = context.user_data["to_station"]["name"]
    keyboard = [
        [InlineKeyboardButton("✅ Ja, speichern", callback_data="route_confirm_yes")],
        [InlineKeyboardButton("❌ Abbrechen", callback_data="route_confirm_no")],
    ]
    await update.message.reply_text(
        f"Route bestätigen?\n\n"
        f"🚉 *{from_name}*\n"
        f"   ↓\n"
        f"🏁 *{to_name}*",
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup(keyboard)
    )
    return STATE_ROUTE_CONFIRM


async def callback_route_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Speichert oder verwirft die neue Route."""
    query = update.callback_query
    await query.answer()

    if query.data == "route_confirm_no":
        await query.edit_message_text("❌ Abgebrochen. Keine Route gespeichert.")
        return ConversationHandler.END

    from_s = context.user_data["from_station"]
    to_s = context.user_data["to_station"]

    config = load_config()
    new_route = {
        "id": str(uuid.uuid4())[:8],
        "from_id": from_s["id"],
        "from_name": from_s["name"],
        "to_id": to_s["id"],
        "to_name": to_s["name"],
    }
    config.setdefault("routes", []).append(new_route)
    save_config(config)

    # Scheduler aktualisieren
    scheduler = context.application.bot_data.get("scheduler")
    if scheduler:
        setup_scheduler(context.application, scheduler, config)

    await query.edit_message_text(
        f"✅ Route gespeichert!\n\n"
        f"*{from_s['name']}* → *{to_s['name']}*\n"
        f"ID: `{new_route['id']}`\n\n"
        f"Füge jetzt einen Zeitplan hinzu mit /addschedule",
        parse_mode="Markdown"
    )
    return ConversationHandler.END


async def cmd_addroute_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Bricht den Route-Dialog ab."""
    await update.message.reply_text("❌ Abgebrochen.")
    return ConversationHandler.END


# ── Bahnhof-Vergleich manuell auslösen ──

async def cmd_checkcomparison(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Startet den Bahnhof-Vergleich sofort."""
    config = load_config()
    comparisons = config.get("comparisons", [])
    chat_id = str(update.effective_chat.id)

    if not comparisons:
        await update.message.reply_text(
            "❌ Kein Vergleich konfiguriert.\n"
            "Trage deinen Vergleich in der config.json ein oder wende dich an den Bot-Admin."
        )
        return

    if len(comparisons) == 1:
        await update.message.reply_text("🔍 Vergleiche Verbindungen...")
        await check_comparison(context.application, comparisons[0], chat_id, config, manual=True)
        return

    keyboard = [
        [InlineKeyboardButton(c["name"], callback_data=f"runcomp__{c['id']}")]
        for c in comparisons
    ]
    await update.message.reply_text(
        "🗺️ Welchen Vergleich prüfen?",
        reply_markup=InlineKeyboardMarkup(keyboard)
    )


async def callback_run_comparison(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    comp_id = query.data.split("__")[1]
    config = load_config()
    comparison = next((c for c in config.get("comparisons", []) if c["id"] == comp_id), None)
    chat_id = str(update.effective_chat.id)
    if not comparison:
        await query.edit_message_text("❌ Vergleich nicht gefunden.")
        return
    await query.edit_message_text("🔍 Vergleiche Verbindungen...")
    await check_comparison(context.application, comparison, chat_id, config, manual=True)


# ── Routen anzeigen ──

async def cmd_routes(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Zeigt alle gespeicherten Routen."""
    config = load_config()
    routes = config.get("routes", [])

    if not routes:
        await update.message.reply_text(
            "📭 Keine Routen gespeichert.\nFüge eine hinzu mit /addroute"
        )
        return

    text = "📍 *Gespeicherte Routen:*\n━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
    for r in routes:
        text += f"🔖 ID: `{r['id']}`\n"
        text += f"   🚉 {r['from_name']}\n"
        text += f"   ↓\n"
        text += f"   🏁 {r['to_name']}\n\n"

    await update.message.reply_text(text, parse_mode="Markdown")


# ── Zeitplan hinzufügen (Konversation) ──

async def cmd_addschedule(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Startet den Dialog zum Hinzufügen eines Zeitplans."""
    config = load_config()
    routes = config.get("routes", [])

    if not routes:
        await update.message.reply_text(
            "❌ Keine Routen vorhanden.\nFüge zuerst eine Route hinzu mit /addroute"
        )
        return ConversationHandler.END

    keyboard = [
        [InlineKeyboardButton(
            f"{r['from_name']} → {r['to_name']}",
            callback_data=f"sched_route__{r['id']}"
        )]
        for r in routes
    ]
    await update.message.reply_text(
        "⏰ *Neuen Zeitplan hinzufügen*\n\nWähle die Route:",
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup(keyboard)
    )
    return STATE_SCHED_ROUTE


async def callback_sched_route(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Route für Zeitplan ausgewählt."""
    query = update.callback_query
    await query.answer()
    route_id = query.data.split("__")[1]
    context.user_data["sched_route_id"] = route_id

    await query.edit_message_text(
        "🕐 *Uhrzeit eingeben*\n\n"
        "Format: `HH:MM` (z.B. `07:30`, `17:00`)",
        parse_mode="Markdown"
    )
    return STATE_SCHED_TIME


async def state_sched_time(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Uhrzeit für Zeitplan eingeben."""
    time_str = update.message.text.strip()

    # Validierung
    try:
        parts = time_str.split(":")
        if len(parts) != 2:
            raise ValueError
        hour, minute = int(parts[0]), int(parts[1])
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            raise ValueError
        context.user_data["sched_time"] = f"{hour:02d}:{minute:02d}"
    except ValueError:
        await update.message.reply_text(
            "❌ Ungültige Uhrzeit. Bitte im Format `HH:MM` eingeben:",
            parse_mode="Markdown"
        )
        return STATE_SCHED_TIME

    keyboard = [
        [InlineKeyboardButton("Mo–Fr (Werktage)", callback_data="days__mon-fri")],
        [InlineKeyboardButton("Mo–So (Täglich)", callback_data="days__mon-sun")],
        [InlineKeyboardButton("Sa+So (Wochenende)", callback_data="days__sat,sun")],
        [InlineKeyboardButton("Nur Montag", callback_data="days__mon")],
    ]
    await update.message.reply_text(
        "📅 *An welchen Tagen?*\nOder tippe ein eigenes Format\n"
        "_(z.B. `mon,wed,fri`)_:",
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup(keyboard)
    )
    return STATE_SCHED_DAYS


async def callback_sched_days(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Wochentage per Button ausgewählt."""
    query = update.callback_query
    await query.answer()
    days = query.data.split("__")[1]
    context.user_data["sched_days"] = days
    await query.edit_message_text(
        f"✅ Tage: *{days}*", parse_mode="Markdown"
    )
    return await _save_schedule(query.message, context, edit=False)


async def state_sched_days(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Wochentage manuell eingegeben."""
    days = update.message.text.strip().lower()
    context.user_data["sched_days"] = days
    return await _save_schedule(update.message, context, edit=False)


async def _save_schedule(message, context: ContextTypes.DEFAULT_TYPE, edit: bool):
    """Speichert den neuen Zeitplan."""
    config = load_config()
    route_id = context.user_data["sched_route_id"]
    time_str = context.user_data["sched_time"]
    days = context.user_data.get("sched_days", "mon-fri")

    route = next((r for r in config.get("routes", []) if r["id"] == route_id), None)
    route_label = f"{route['from_name']} → {route['to_name']}" if route else route_id

    new_sched = {
        "id": str(uuid.uuid4())[:8],
        "route_id": route_id,
        "time": time_str,
        "days": days,
        "enabled": True,
    }
    config.setdefault("schedules", []).append(new_sched)
    save_config(config)

    # Scheduler aktualisieren
    scheduler = context.application.bot_data.get("scheduler")
    if scheduler:
        setup_scheduler(context.application, scheduler, config)

    text = (
        f"✅ *Zeitplan gespeichert!*\n\n"
        f"📍 Route: {route_label}\n"
        f"🕐 Zeit: *{time_str}* Uhr\n"
        f"📅 Tage: *{days}*\n\n"
        f"ID: `{new_sched['id']}`"
    )
    await message.reply_text(text, parse_mode="Markdown")
    return ConversationHandler.END


async def cmd_addschedule_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("❌ Abgebrochen.")
    return ConversationHandler.END


# ── Zeitpläne anzeigen ──

async def cmd_schedules(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Zeigt alle Zeitpläne."""
    config = load_config()
    schedules = config.get("schedules", [])
    routes_by_id = {r["id"]: r for r in config.get("routes", [])}

    if not schedules:
        await update.message.reply_text(
            "📭 Keine Zeitpläne gespeichert.\n"
            "Füge einen hinzu mit /addschedule"
        )
        return

    text = "📅 *Aktive Zeitpläne:*\n━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
    for s in schedules:
        route = routes_by_id.get(s["route_id"])
        route_label = (
            f"{route['from_name']} → {route['to_name']}" if route
            else f"Route `{s['route_id']}`"
        )
        status = "✅" if s.get("enabled", True) else "⏸"
        text += (
            f"{status} `{s['id']}` – *{s['time']}* Uhr ({s['days']})\n"
            f"   📍 {route_label}\n\n"
        )

    await update.message.reply_text(text, parse_mode="Markdown")


# ── Manuelle Prüfung ──

async def cmd_check(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Startet manuelle Verbindungsprüfung."""
    config = load_config()
    routes = config.get("routes", [])
    chat_id = str(update.effective_chat.id)

    if not routes:
        await update.message.reply_text(
            "❌ Keine Routen vorhanden.\nFüge zuerst eine Route hinzu mit /addroute"
        )
        return ConversationHandler.END

    if len(routes) == 1:
        await update.message.reply_text("🔍 Prüfe Verbindung...")
        await check_and_notify(
            context.application, routes[0], chat_id, config, manual=True
        )
        return ConversationHandler.END

    keyboard = [
        [InlineKeyboardButton(
            f"{r['from_name']} → {r['to_name']}",
            callback_data=f"check__{r['id']}"
        )]
        for r in routes
    ]
    await update.message.reply_text(
        "🔍 *Manuelle Prüfung*\nWelche Route prüfen?",
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup(keyboard)
    )
    return STATE_CHECK_ROUTE


async def callback_check_route(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Führt die Prüfung für ausgewählte Route aus."""
    query = update.callback_query
    await query.answer()
    route_id = query.data.split("__")[1]

    config = load_config()
    route = next((r for r in config.get("routes", []) if r["id"] == route_id), None)
    chat_id = str(update.effective_chat.id)

    if not route:
        await query.edit_message_text("❌ Route nicht gefunden.")
        return ConversationHandler.END

    await query.edit_message_text("🔍 Prüfe Verbindung...")
    await check_and_notify(context.application, route, chat_id, config, manual=True)
    return ConversationHandler.END


# ── Route löschen ──

async def cmd_deleteroute(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Löscht eine Route."""
    config = load_config()
    routes = config.get("routes", [])

    if not routes:
        await update.message.reply_text("📭 Keine Routen vorhanden.")
        return ConversationHandler.END

    keyboard = [
        [InlineKeyboardButton(
            f"🗑 {r['from_name']} → {r['to_name']}",
            callback_data=f"delroute__{r['id']}"
        )]
        for r in routes
    ]
    keyboard.append([InlineKeyboardButton("❌ Abbrechen", callback_data="delroute__cancel")])

    await update.message.reply_text(
        "🗑 *Route löschen*\nWelche Route soll gelöscht werden?",
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup(keyboard)
    )
    return STATE_DEL_ROUTE


async def callback_delete_route(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Führt die Löschung aus."""
    query = update.callback_query
    await query.answer()
    route_id = query.data.split("__")[1]

    if route_id == "cancel":
        await query.edit_message_text("❌ Abgebrochen.")
        return ConversationHandler.END

    config = load_config()
    before = len(config.get("routes", []))
    config["routes"] = [r for r in config.get("routes", []) if r["id"] != route_id]
    config["schedules"] = [
        s for s in config.get("schedules", []) if s["route_id"] != route_id
    ]
    after = len(config["routes"])
    save_config(config)

    scheduler = context.application.bot_data.get("scheduler")
    if scheduler:
        setup_scheduler(context.application, scheduler, config)

    if before > after:
        await query.edit_message_text(
            f"✅ Route `{route_id}` und zugehörige Zeitpläne wurden gelöscht.",
            parse_mode="Markdown"
        )
    else:
        await query.edit_message_text("❌ Route nicht gefunden.")

    return ConversationHandler.END


# ── Zeitplan löschen ──

async def cmd_deleteschedule(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Löscht einen Zeitplan."""
    config = load_config()
    schedules = config.get("schedules", [])
    routes_by_id = {r["id"]: r for r in config.get("routes", [])}

    if not schedules:
        await update.message.reply_text("📭 Keine Zeitpläne vorhanden.")
        return ConversationHandler.END

    keyboard = []
    for s in schedules:
        route = routes_by_id.get(s["route_id"])
        label = f"🗑 {s['time']} – {route['from_name']} → {route['to_name']}" if route else f"🗑 {s['id']}"
        keyboard.append([InlineKeyboardButton(label, callback_data=f"delsched__{s['id']}")])
    keyboard.append([InlineKeyboardButton("❌ Abbrechen", callback_data="delsched__cancel")])

    await update.message.reply_text(
        "🗑 *Zeitplan löschen*\nWelcher Zeitplan soll gelöscht werden?",
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup(keyboard)
    )
    return STATE_DEL_SCHED


async def callback_delete_schedule(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Führt die Löschung aus."""
    query = update.callback_query
    await query.answer()
    sched_id = query.data.split("__")[1]

    if sched_id == "cancel":
        await query.edit_message_text("❌ Abgebrochen.")
        return ConversationHandler.END

    config = load_config()
    before = len(config.get("schedules", []))
    config["schedules"] = [s for s in config.get("schedules", []) if s["id"] != sched_id]
    save_config(config)

    scheduler = context.application.bot_data.get("scheduler")
    if scheduler:
        setup_scheduler(context.application, scheduler, config)

    if before > len(config["schedules"]):
        await query.edit_message_text(f"✅ Zeitplan `{sched_id}` gelöscht.", parse_mode="Markdown")
    else:
        await query.edit_message_text("❌ Zeitplan nicht gefunden.")

    return ConversationHandler.END


# ── Einstellungen ──

async def cmd_settings(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Zeigt aktuelle Einstellungen."""
    config = load_config()
    threshold = config.get("delay_threshold_minutes", 5)
    routes_count = len(config.get("routes", []))
    schedules_count = len(config.get("schedules", []))

    keyboard = [
        [InlineKeyboardButton(
            f"Schwellenwert: {threshold} Min. → ändern",
            callback_data="settings__threshold"
        )]
    ]

    text = (
        "⚙️ *Einstellungen*\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"📍 Routen: *{routes_count}*\n"
        f"⏰ Zeitpläne: *{schedules_count}*\n"
        f"⚠️ Verspätungs-Schwellenwert: *{threshold} Minuten*\n"
        f"   _(Ab dieser Verspätung werden Alternativen vorgeschlagen)_\n"
    )
    await update.message.reply_text(
        text, parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup(keyboard)
    )


async def callback_settings_threshold(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Ändert den Schwellenwert."""
    query = update.callback_query
    await query.answer()
    keyboard = [
        [InlineKeyboardButton(f"{m} Min.", callback_data=f"threshold__{m}") for m in [1, 3, 5]],
        [InlineKeyboardButton(f"{m} Min.", callback_data=f"threshold__{m}") for m in [10, 15, 20]],
    ]
    await query.edit_message_text(
        "⚙️ *Verspätungs-Schwellenwert wählen:*\n"
        "_(Ab welcher Verspätung sollen Alternativen vorgeschlagen werden?)_",
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup(keyboard)
    )


async def callback_set_threshold(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Speichert den neuen Schwellenwert."""
    query = update.callback_query
    await query.answer()
    minutes = int(query.data.split("__")[1])
    config = load_config()
    config["delay_threshold_minutes"] = minutes
    save_config(config)
    await query.edit_message_text(
        f"✅ Schwellenwert auf *{minutes} Minuten* gesetzt.",
        parse_mode="Markdown"
    )


# ══════════════════════════════════════════
# HAUPTPROGRAMM
# ══════════════════════════════════════════

async def post_init(app: Application):
    """Wird nach dem Start des Event-Loops aufgerufen – Scheduler hier starten."""
    config = load_config()
    scheduler = AsyncIOScheduler(timezone=TZ)
    app.bot_data["scheduler"] = scheduler
    setup_scheduler(app, scheduler, config)
    scheduler.start()
    logger.info("✅ Scheduler gestartet")


async def post_shutdown(app: Application):
    """Scheduler sauber beenden."""
    scheduler = app.bot_data.get("scheduler")
    if scheduler and scheduler.running:
        scheduler.shutdown(wait=False)
        logger.info("🛑 Scheduler gestoppt")


def main():
    """Startet den Bot."""
    config = load_config()
    token = config.get("telegram_token") or os.getenv("TELEGRAM_TOKEN")

    if not token:
        print(
            "❌ Kein Telegram-Token gefunden!\n"
            "Bitte trage deinen Token in config.json ein:\n"
            '   "telegram_token": "DEIN_TOKEN_HIER"\n\n'
            "Erstelle einen Bot über @BotFather in Telegram."
        )
        return

    logger.info("🚆 Starte Bahn-Verspätungs-Bot...")

    # Application aufbauen – Scheduler wird in post_init gestartet (nach Event-Loop)
    app = (
        Application.builder()
        .token(token)
        .post_init(post_init)
        .post_shutdown(post_shutdown)
        .build()
    )

    # ── ConversationHandler: Route hinzufügen ──
    route_conv = ConversationHandler(
        entry_points=[CommandHandler("addroute", cmd_addroute)],
        states={
            STATE_ROUTE_FROM: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, state_route_from),
                CallbackQueryHandler(callback_from_station, pattern="^from__"),
            ],
            STATE_ROUTE_TO: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, state_route_to),
                CallbackQueryHandler(callback_to_station, pattern="^to__"),
            ],
            STATE_ROUTE_CONFIRM: [
                CallbackQueryHandler(callback_route_confirm, pattern="^route_confirm_"),
            ],
        },
        fallbacks=[CommandHandler("cancel", cmd_addroute_cancel)],
        allow_reentry=True,
        per_message=False,
    )

    # ── ConversationHandler: Zeitplan hinzufügen ──
    sched_conv = ConversationHandler(
        entry_points=[CommandHandler("addschedule", cmd_addschedule)],
        states={
            STATE_SCHED_ROUTE: [
                CallbackQueryHandler(callback_sched_route, pattern="^sched_route__"),
            ],
            STATE_SCHED_TIME: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, state_sched_time),
            ],
            STATE_SCHED_DAYS: [
                CallbackQueryHandler(callback_sched_days, pattern="^days__"),
                MessageHandler(filters.TEXT & ~filters.COMMAND, state_sched_days),
            ],
        },
        fallbacks=[CommandHandler("cancel", cmd_addschedule_cancel)],
        allow_reentry=True,
        per_message=False,
    )

    # ── ConversationHandler: Manuelle Prüfung ──
    check_conv = ConversationHandler(
        entry_points=[CommandHandler("check", cmd_check)],
        states={
            STATE_CHECK_ROUTE: [
                CallbackQueryHandler(callback_check_route, pattern="^check__"),
            ],
        },
        fallbacks=[CommandHandler("cancel", cmd_addroute_cancel)],
        allow_reentry=True,
        per_message=False,
    )

    # ── ConversationHandler: Route löschen ──
    delroute_conv = ConversationHandler(
        entry_points=[CommandHandler("deleteroute", cmd_deleteroute)],
        states={
            STATE_DEL_ROUTE: [
                CallbackQueryHandler(callback_delete_route, pattern="^delroute__"),
            ],
        },
        fallbacks=[CommandHandler("cancel", cmd_addroute_cancel)],
        allow_reentry=True,
        per_message=False,
    )

    # ── ConversationHandler: Zeitplan löschen ──
    delsched_conv = ConversationHandler(
        entry_points=[CommandHandler("deleteschedule", cmd_deleteschedule)],
        states={
            STATE_DEL_SCHED: [
                CallbackQueryHandler(callback_delete_schedule, pattern="^delsched__"),
            ],
        },
        fallbacks=[CommandHandler("cancel", cmd_addroute_cancel)],
        allow_reentry=True,
        per_message=False,
    )

    # Handler registrieren
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("routes", cmd_routes))
    app.add_handler(CommandHandler("schedules", cmd_schedules))
    app.add_handler(CommandHandler("settings", cmd_settings))
    app.add_handler(CommandHandler("checkcomparison", cmd_checkcomparison))
    app.add_handler(CallbackQueryHandler(callback_run_comparison, pattern="^runcomp__"))
    app.add_handler(route_conv)
    app.add_handler(sched_conv)
    app.add_handler(check_conv)
    app.add_handler(delroute_conv)
    app.add_handler(delsched_conv)

    # Settings-Callbacks
    app.add_handler(CallbackQueryHandler(callback_settings_threshold, pattern="^settings__threshold"))
    app.add_handler(CallbackQueryHandler(callback_set_threshold, pattern="^threshold__"))

    logger.info("✅ Bot läuft – Warte auf Nachrichten...")

    # Python 3.10+ erstellt keinen Event-Loop mehr automatisch – wir machen es selbst
    import asyncio
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        app.run_polling(drop_pending_updates=True)
    finally:
        loop.close()


if __name__ == "__main__":
    main()
