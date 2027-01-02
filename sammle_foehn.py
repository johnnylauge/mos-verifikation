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
  2 mäßig (Föhn bis in die Alpentäler):    m ≥ 8 hPa und Südanteil 700 hPa ≥ 35 km/h
  3 stark (Föhn bis ins Alpenvorland):  m ≥ 10 hPa und Südanteil 700 hPa ≥ 55 km/h
Wind in km/h. 850 hPa über Garmisch war kurz dabei (PR #109), brachte im 0,25°-Gitter nichts (Johnny 19.12.).

Ergebnis: daten/foehn/aktuell.json (alle 5 h neu, rund 30 Einheiten am Tag), verifiziere.py legt es als _site/d/foehn.json ab.

Archiv fürs Lauge-MOS (Föhn-Merkmal, Johnny 2.1.): daten/foehn/tage.csv, je Abruftag und Zieltag die Tageswerte
06–18 UTC (größter Druckunterschied am Alpenrand, größter 700-hPa-Südanteil, höchste Stufe) und über den ganzen Tag.
Fehlt die Rückschau, holt ein einmaliger Abruf 92 Tage (past_days, rund 40 Einheiten), Zeilen mit lauf "rueck".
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
ARCHIV = ZIEL / "tage.csv"
ARCHIV_KOPF = ["lauf", "datum", "m_max", "s700_max", "stufe_max", "m_tag", "stufe_tag"]
MODELL = "ecmwf_ifs025"
ORTE = {
    "Bozen": (46.50, 11.35),
    "Innsbruck": (47.26, 11.39),
    "München": (48.14, 11.58),
    "Lugano": (46.00, 8.96),
    "Zürich": (47.46, 8.55),
    "Brenner": (47.00, 11.51),
}
PAARE = [("Bozen", "Innsbruck"), ("Bozen", "München"), ("Lugano", "Zürich")]
WIND_ORT = "Brenner"
VARS = ["pressure_msl", "wind_speed_700hPa", "wind_direction_700hPa"]


def url(past_days=2, forecast_days=4):
    lat = ",".join(str(v[0]) for v in ORTE.values())
    lon = ",".join(str(v[1]) for v in ORTE.values())
    q = {"latitude": lat, "longitude": lon, "hourly": ",".join(VARS), "models": MODELL,
         "past_days": past_days, "forecast_days": forecast_days, "wind_speed_unit": "kmh", "timezone": "GMT"}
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
    if m >= 8 and s >= 35:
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
        "index": index,
    }


def rand_max(dp, i):
    """Größerer Druckunterschied am Alpenrand (ohne Bozen–Innsbruck) in Stunde i."""
    v = [r[i] for k, r in dp.items() if k != "Bozen–Innsbruck" and r[i] is not None]
    return max(v) if v else None


def tageswerte(daten, lauf):
    """Tageswerte je Zieltag aus baue(): Liste von Zeilen wie ARCHIV_KOPF."""
    ff, dd = daten["wind700"][WIND_ORT]["ff"], daten["wind700"][WIND_ORT]["dd"]
    tage = {}
    for i, t in enumerate(daten["zeiten"]):
        tag, std = t[:10], int(t[11:13])
        m, s = rand_max(daten["dp"], i), suedanteil(ff[i], dd[i])
        d = tage.setdefault(tag, {"m": [], "s": [], "st": [], "mt": [], "stt": []})
        d["mt"].append(m)
        d["stt"].append(daten["index"][i])
        if 6 <= std <= 18:
            d["m"].append(m)
            d["s"].append(s)
            d["st"].append(daten["index"][i])
    mx = lambda a: None if not [x for x in a if x is not None] else max(x for x in a if x is not None)
    zeilen = []
    for tag, d in sorted(tage.items()):
        if len(d["stt"]) < 20:       # angebrochene Tage am Rand weglassen
            continue
        r = lambda v: "" if v is None else str(round(v, 1))
        zeilen.append([lauf, tag, r(mx(d["m"])), r(mx(d["s"])), str(mx(d["st"]) or 0), r(mx(d["mt"])), str(mx(d["stt"]) or 0)])
    return zeilen


def archiviere(zeilen):
    """Zeilen in tage.csv ergänzen (gleicher lauf und datum wird ersetzt)."""
    import csv
    alt = {}
    if ARCHIV.exists():
        with ARCHIV.open(encoding="utf-8") as f:
            for r in csv.reader(f, delimiter=";"):
                if r and r[0] != "lauf":
                    alt[(r[0], r[1])] = r
    for z in zeilen:
        alt[(z[0], z[1])] = z
    with ARCHIV.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(ARCHIV_KOPF)
        for k in sorted(alt):
            w.writerow(alt[k])


def rueckschau(om):
    """Einmalig 92 Tage Föhndaten (kurzfristige Läufe) fürs Archiv holen."""
    if ARCHIV.exists() and "rueck;" in ARCHIV.read_text(encoding="utf-8"):
        return
    if not om.buche(40, "Föhn-Rückschau"):
        print("Föhn-Rückschau: Kontingent reicht nicht, nächster Lauf")
        return
    try:
        antwort = om.hole_json(url(past_days=92, forecast_days=1))
    except Exception as e:
        print("Föhn-Rückschau: Abruf fehlgeschlagen:", e)
        return
    zeilen = tageswerte(baue(antwort), "rueck")
    archiviere(zeilen)
    print(f"Föhn-Rückschau: {len(zeilen)} Tage im Archiv")


def main():
    import sammle_openmeteo as om
    ZIEL.mkdir(parents=True, exist_ok=True)
    rueckschau(om)
    # ECMWF rechnet alle 6 h neu: öfter als alle 5 h abrufen bringt nichts
    if DATEI.exists():
        try:
            vorher = json.loads(DATEI.read_text(encoding="utf-8"))
            alt = datetime.strptime(vorher["erstellt"], "%Y-%m-%dT%H:%MZ")
            # Dateien in Knoten oder mit 850 hPa (PR #109) gleich ersetzen
            if vorher.get("einheit") == "km/h" and "wind850" not in vorher and (datetime.now(timezone.utc) - alt.replace(tzinfo=timezone.utc)).total_seconds() < 5 * 3600:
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
    archiviere(tageswerte(daten, daten["erstellt"][:10]))
    st = max(daten["index"]) if daten["index"] else 0
    print(f"Föhnindex: {len(daten['zeiten'])} Stunden, höchste Stufe {st}")


if __name__ == "__main__":
    if len(sys.argv) > 1:  # Testaufruf mit gespeicherter Antwort: python sammle_foehn.py antwort.json
        print(json.dumps(baue(json.loads(Path(sys.argv[1]).read_text(encoding="utf-8")))))
    else:
        main()
