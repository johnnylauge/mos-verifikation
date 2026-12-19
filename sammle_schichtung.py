"""
Temperatur in 850 und 925 hPa für die Niederschlagsart (Johnny 19.12.: wegen gefrierendem Regen).

Liegt über bodennaher Kaltluft eine warme Schicht (über 0 °C in 850 oder 925 hPa), schmilzt Schnee im
Fallen und gefriert am kalten Boden wieder: gefrierender Regen. Ohne warme Schicht entscheidet die
Feuchttemperatur am Boden (aus Temperatur und Taupunkt) zwischen Schnee, Schneeregen und Regen.

ECMWF IFS 0,25° über die Open-Meteo-Forecast-API (Druckflächen gibt es dort, nicht bei Previous Runs),
stündlich für heute bis +3 Tage auf einem 1°-Gitter über Deutschland (80 Punkte). Höchstens alle 11 h,
je Abruf ~80 Einheiten. Ergebnis: daten/stunden/schichtung.json
  {"erstellt", "gitter": [[lat, lon], ...], "zeiten": ["JJJJ-MM-TTTHH", ...], "t850": [[...] je Punkt], "t925": [...]}
Aufruf:  python sammle_schichtung.py
"""
import json
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path

BASIS = Path(__file__).resolve().parent
DATEI = BASIS / "daten" / "stunden" / "schichtung.json"
GITTER = [(47.5 + i, 6.0 + j) for i in range(8) for j in range(10)]
MODELL = "ecmwf_ifs025"


def main():
    import sammle_openmeteo as om
    if DATEI.exists():
        try:
            alt = datetime.strptime(json.loads(DATEI.read_text(encoding="utf-8"))["erstellt"], "%Y-%m-%dT%H:%MZ")
            if (datetime.now(timezone.utc) - alt.replace(tzinfo=timezone.utc)).total_seconds() < 11 * 3600:
                print("Schichtung 850/925 hPa: letzter Abruf jünger als 11 h, übersprungen")
                return
        except (KeyError, ValueError):
            pass
    if not om.buche(om.einheiten(len(GITTER), 2, 4), "Schichtung 850/925", om.reserve_updates()):
        return
    q = {"latitude": ",".join(f"{a:.2f}" for a, _ in GITTER), "longitude": ",".join(f"{b:.2f}" for _, b in GITTER),
         "hourly": "temperature_850hPa,temperature_925hPa", "models": MODELL, "forecast_days": 4, "timezone": "GMT"}
    try:
        antwort = om.hole_json("https://api.open-meteo.com/v1/forecast?" + urllib.parse.urlencode(q, safe=","))
    except Exception as e:  # Seite nimmt dann den letzten Stand oder rechnet ohne
        print("Schichtung 850/925 hPa: Abruf fehlgeschlagen:", e)
        return
    antwort = antwort if isinstance(antwort, list) else [antwort]
    zeiten = [t[:13] for t in antwort[0]["hourly"]["time"]]
    daten = {"erstellt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%MZ"), "modell": "ECMWF IFS 0,25°",
             "gitter": [list(p) for p in GITTER], "zeiten": zeiten,
             "t850": [a["hourly"].get("temperature_850hPa") for a in antwort],
             "t925": [a["hourly"].get("temperature_925hPa") for a in antwort]}
    DATEI.parent.mkdir(parents=True, exist_ok=True)
    DATEI.write_text(json.dumps(daten, separators=(",", ":")), encoding="utf-8")
    print(f"Schichtung 850/925 hPa: {len(GITTER)} Punkte, {len(zeiten)} Stunden")


if __name__ == "__main__":
    main()
