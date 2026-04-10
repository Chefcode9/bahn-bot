#!/usr/bin/env python3
"""
Stationen finden – führe dieses Skript aus um die korrekten
Station-IDs für deinen Bot zu ermitteln.

Verwendung:
    python3 find_stations.py
"""

import httpx


def search(query: str):
    with httpx.Client(timeout=10) as client:
        resp = client.get(
            "https://v6.db.transport.rest/locations",
            params={"query": query, "results": 8, "stops": "true",
                    "addresses": "false", "poi": "false"},
            headers={"User-Agent": "BahnBot/1.0"}
        )
        return resp.json()


def product_icons(p: dict) -> str:
    icons = []
    if p.get("nationalExpress") or p.get("national"):
        icons.append("🚄 ICE/IC")
    if p.get("regionalExp") or p.get("regional"):
        icons.append("🚆 Regional")
    if p.get("suburban"):
        icons.append("🚇 S-Bahn")
    if p.get("subway"):
        icons.append("Ⓜ️  U-Bahn")
    if p.get("tram"):
        icons.append("🚋 Tram")
    if p.get("bus") and not icons:
        icons.append("🚌 Bus")
    return ", ".join(icons) if icons else "❓ unbekannt"


def main():
    print("=" * 55)
    print("  DB Stations-Suche")
    print("=" * 55)

    for query in ["Elmshorn", "Pinneberg Bahnhof", "Rödingsmarkt Hamburg"]:
        print(f"\n🔍 Suche: '{query}'")
        print("-" * 55)
        try:
            results = search(query)
            if not results:
                print("  ❌ Keine Ergebnisse")
                continue
            for i, s in enumerate(results):
                p = s.get("products") or {}
                icons = product_icons(p)
                print(f"  [{i+1}] ID: {s['id']}")
                print(f"      Name: {s['name']}")
                print(f"      Typ:  {icons}")
                print()
        except Exception as e:
            print(f"  ❌ Fehler: {e}")

    print("=" * 55)
    print("Kopiere die IDs der richtigen Stationen und")
    print("trage sie in config.json ein.")
    print("=" * 55)


if __name__ == "__main__":
    main()
