"""
Föhnindex für die Vorhersageseite: zwei Vortage, heute und drei Prognosetage, stündlich.

Föhn am Alpenrand (Johnny, 18.12.): Druckunterschied Süd minus Nord über die Alpen und
Südwind in 700 hPa (rund 3000 m) über dem Hauptkamm. Klassische Paare:
  Bozen – Innsbruck   (Wipptal, Föhn bricht bis Innsbruck durch)
  Bozen – München     (Föhn bis ins bayerische Alpenvorland)
  Lugano – Zürich     (Schweizer Föhn, Westallgäu/Bodensee)
Luftdruck auf Meereshöhe (pressure_msl) und 700-hPa-Wind aus ECMWF IFS 0,25° über die
Open-Meteo-Forecast-API (past_days=2: kurzfristige Läufe für die Vortage). Ein Abruf mit
sechs Orten, rund 6 Einheiten.

Föhnindex je Stunde (Johnny 19.12., Richtwerte, noch nicht an Messungen geprüft), m = größerer
Unterschied aus Bozen–München und Lugano–Zürich (Bozen–Innsbruck liegt im Modellgitter schon ohne
Föhn bei rund +4 hPa und zählt nicht mit):
  1 schwach (Föhn am Hauptkamm, kaum in den Tälern): m ≥ 6 hPa
  2 mäßig (Föhn bis in die Alpentäler):    m ≥ 7 hPa und Südanteil 700 hPa ≥ 35 km/h
  3 stark (Föhn bis ins Alpenvorland):  m ≥ 10 hPa und Südanteil 700 hPa ≥ 55 km/h
Wind in km/h; 850 hPa über Garmisch zeigt, ob der Südwind am Alpenrand unten ankommt.

Ergebnis: daten/foehn/aktuell.json (alle 5 h neu, rund 30 Einheiten am Tag), verifiziere.py legt es als _site/d/foehn.json ab.
Aufruf:  python sammle_foehn.py
"""
import json
import math
import sys
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path

BASIS = Path(__file__).resolve().parent
ZIEL = BASIS / "daten" / "foehn"
DATEI = ZIEL / "aktuell.json"
MODELL = "ecmwf_ifs025"
ORTE = {
    "Bozen": (46.50, 11.35),
    "Innsbruck": (47.26, 11.39),
    "München": (48.14, 11.58),
    "Lugano": (46.00, 8.96),
    "Zürich": (47.46, 8.55),
    "Brenner": (47.00, 11.51),
    "Garmisch": (47.48, 11.06),
}
PAARE = [("Bozen", "Innsbruck"), ("Bozen", "München"), ("Lugano", "Zürich")]
WIND_ORT = "Brenner"
WIND850_ORT = "Garmisch"   # Alpenrand: kommt der Südwind in 1500 m unten an?
VARS = ["pressure_msl", "wind_speed_700hPa", "wind_direction_700hPa", "wind_speed_850hPa", "wind_direction_850hPa"]


def url():
    lat = ",".join(str(v[0]) for v in ORTE.values())
    lon = ",".join(str(v[1]) for v in ORTE.values())
    q = {"latitude": lat, "longitude": lon, "hourly": ",".join(VARS), "models": MODELL,
         "past_days": 2, "forecast_days": 4, "wind_speed_unit": "kmh", "timezone": "GMT"}
    return "https://api.open-meteo.com/v1/forecast?" + urllib.parse.urlencode(q, safe=",")


def suedanteil(ff, dd):
    """Südkomponente (Wind aus Süd positiv), Einheit wie ff."""
    if ff is None or dd is None:
        return None
    return -ff * math.cos(math.radians(dd))


def stufe(dp, s700):
    """Föhnindex 0–3 aus den Druckunterschieden {paar: hPa} und dem 700-hPa-Südanteil."""
    rand = [v for k, v in dp.items() if k != "Bozen–Innsbruck" and v is not None]
    m, s = max(rand, default=-99), (s700 if s700 is not None else -99)
    if m >= 10 and s >= 55:
        return 3
    if m >= 7 and s >= 35:
        return 2
    if m >= 6:
        return 1
    return 0


def baue(antwort, jetzt=None):
    """Aus der Open-Meteo-Antwort (Liste, Reihenfolge wie ORTE) die Seitendaten bauen."""
    jetzt = jetzt or datetime.now(timezone.utc)
    h = {name: a["hourly"] for name, a in zip(ORTE, antwort)}
    zeiten = h["Bozen"]["time"]
    dp = {}
    for sued, nord in PAARE:
        ps, pn = h[sued]["pressure_msl"], h[nord]["pressure_msl"]
        dp[f"{sued}–{nord}"] = [None if a is None or b is None else round(a - b, 1) for a, b in zip(ps, pn)]
    ff = h[WIND_ORT]["wind_speed_700hPa"]
    dd = h[WIND_ORT]["wind_direction_700hPa"]
    index = [stufe({k: v[i] for k, v in dp.items()}, suedanteil(ff[i], dd[i])) for i in range(len(zeiten))]
    return {
        "erstellt": jetzt.strftime("%Y-%m-%dT%H:%MZ"),
        "jetzt": jetzt.strftime("%Y-%m-%dT%H:%MZ"),
        "modell": "ECMWF IFS 0,25°",
        "zeiten": [t + "Z" for t in zeiten],
        "dp": dp,
        "einheit": "km/h",
        "wind700": {WIND_ORT: {"ff": [None if v is None else round(v) for v in ff], "dd": dd}},
        "wind850": {WIND850_ORT: {"ff": [None if v is None else round(v) for v in h[WIND850_ORT]["wind_speed_850hPa"]],
                                  "dd": h[WIND850_ORT]["wind_direction_850hPa"]}},
        "index": index,
    }


def main():
    import sammle_openmeteo as om
    # ECMWF rechnet alle 6 h neu: öfter als alle 5 h abrufen bringt nichts
    if DATEI.exists():
        try:
            vorher = json.loads(DATEI.read_text(encoding="utf-8"))
            alt = datetime.strptime(vorher["erstellt"], "%Y-%m-%dT%H:%MZ")
            # Dateien ohne 850 hPa (vor PR #109) gleich ersetzen
            if "wind850" in vorher and (datetime.now(timezone.utc) - alt.replace(tzinfo=timezone.utc)).total_seconds() < 5 * 3600:
                print("Föhnindex: letzter Abruf jünger als 5 h, übersprungen")
                return
        except (KeyError, ValueError):
            pass
    if not om.buche(len(ORTE), "Föhnindex"):
        print("Föhnindex: Kontingent reicht nicht, übersprungen")
        return
    try:
        antwort = om.hole_json(url())
    except Exception as e:  # Seite zeigt dann den letzten Stand
        print("Föhnindex: Abruf fehlgeschlagen:", e)
        return
    daten = baue(antwort)
    ZIEL.mkdir(parents=True, exist_ok=True)
    DATEI.write_text(json.dumps(daten, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    st = max(daten["index"]) if daten["index"] else 0
    print(f"Föhnindex: {len(daten['zeiten'])} Stunden, höchste Stufe {st}")


if __name__ == "__main__":
    if len(sys.argv) > 1:  # Testaufruf mit gespeicherter Antwort: python sammle_foehn.py antwort.json
        print(json.dumps(baue(json.loads(Path(sys.argv[1]).read_text(encoding="utf-8")))))
    else:
        main()
