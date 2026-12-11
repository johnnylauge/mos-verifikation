"""
Bestimmt für jeden vergangenen Tag die Großwetterlage über Deutschland aus frei
verfügbaren Daten. Die Werte erscheinen nicht auf der Webseite, sie fließen nur
in die Begründungen der Tagesanalyse (analyse.py) ein.

Quellen (alle frei, Open-Meteo, nicht-kommerziell):
  - Analysenahe Modellfelder (api.open-meteo.com, past_days): Bodendruck über
    Mitteleuropa, Geopotential 925/500 hPa, Wind 700 hPa, Temperatur 850 hPa,
    Bewölkung (gesamt/tief), CAPE, Temperatur 2 m.
  - Satellit (satellite-api.open-meteo.com, EUMETSAT): Globalstrahlung im
    Verhältnis zur Strahlung am Oberrand der Atmosphäre (Klarheitsindex).

Daraus:
  - Wetterlage nach Jenkinson-Collison (objektive Lamb-Klassifikation aus dem
    Bodendruckfeld, 16 Gitterpunkte um 50° N / 10° O): Strömungsrichtung,
    Stärke, Zyklonalität.
  - Kürzel nach dem Schema der objektiven DWD-Wetterlagenklassifikation:
    Anströmrichtung 700 hPa (NO/SO/SW/NW/XX), Zyklonalität 925 und 500 hPa
    (A/Z), feucht/trocken (F/T) aus der relativen Feuchte 700 hPa.
  - Luftmasse, Front-/Luftmassenwechsel, nächtliche und Tagesbewölkung,
    Hochnebel, Inversion, Labilität, Druckgradient.

Ergebnis: daten/wetterlage/wetterlage.json  {"JJJJ-MM-TT": {...}, ...}
Nur Python-Standardbibliothek. Aufruf:  python sammle_wetterlage.py
"""
import json
import math
import sys
import time
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

BASIS = Path(__file__).resolve().parent
ZIEL = BASIS / "daten" / "wetterlage" / "wetterlage.json"
API = "https://api.open-meteo.com/v1/forecast"
SAT = "https://satellite-api.open-meteo.com/v1/archive"
TAGE_MAX = 92      # so weit reicht past_days bei Open-Meteo (nur beim ersten Lauf)
TAGE_NORMAL = 3    # danach nur die letzten Tage nachladen, spart Open-Meteo-Kontingent

# Jenkinson-Collison-Gitter, Mitte 50° N / 10° O (Punkte 1..16 nach Jones et al. 1993)
JC_MITTE = (50.0, 10.0)
_L0, _O0 = JC_MITTE
JC_PUNKTE = [(_L0 + 10, _O0 - 5), (_L0 + 10, _O0 + 5)] + \
    [(_L0 + 5, _O0 + d) for d in (-15, -5, 5, 15)] + \
    [(_L0, _O0 + d) for d in (-15, -5, 5, 15)] + \
    [(_L0 - 5, _O0 + d) for d in (-15, -5, 5, 15)] + \
    [(_L0 - 10, _O0 - 5), (_L0 - 10, _O0 + 5)]

# 3x3-Gitter über Deutschland (Reihenfolge: Nord->Süd, West->Ost), Abstand 3°
DE_LAT = (54.0, 51.0, 48.0)
DE_LON = (7.0, 10.0, 13.0)
DE_PUNKTE = [(la, lo) for la in DE_LAT for lo in DE_LON]
DE_STUNDE = ["pressure_msl", "geopotential_height_925hPa", "geopotential_height_500hPa",
             "wind_speed_700hPa", "wind_direction_700hPa", "relative_humidity_700hPa",
             "temperature_850hPa", "temperature_2m", "cloud_cover", "cloud_cover_low",
             "cape", "wind_gusts_10m", "precipitation"]

RICHTUNG = {"N": "Nord", "NE": "Nordost", "E": "Ost", "SE": "Südost",
            "S": "Süd", "SW": "Südwest", "W": "West", "NW": "Nordwest"}


def hole_json(url, versuche=4):
    for i in range(versuche):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "mos-verifikation/1.0"})
            with urllib.request.urlopen(req, timeout=180) as r:
                return json.loads(r.read())
        except Exception as e:  # noqa
            code = getattr(e, "code", None)
            if i == versuche - 1:
                raise
            warte = 65 if code == 429 else 15
            print(f"  Fehler {code or e}, warte {warte} s")
            time.sleep(warte)


def anfrage(basis, punkte, **p):
    p["latitude"] = ",".join(f"{la:g}" for la, _ in punkte)
    p["longitude"] = ",".join(f"{lo:g}" for _, lo in punkte)
    p["timezone"] = "UTC"
    antwort = hole_json(basis + "?" + urllib.parse.urlencode(p, safe=","))
    return antwort if isinstance(antwort, list) else [antwort]


def stundenreihe(antwort):
    """-> [{var: {zeit: wert}}] je Punkt"""
    aus = []
    for x in antwort:
        h = x.get("hourly", {})
        zeiten = h.get("time", [])
        aus.append({v: {t: w for t, w in zip(zeiten, werte) if w is not None}
                    for v, werte in h.items() if v != "time"})
    return aus


def zeiten(tag, a, b):
    t0 = datetime(tag.year, tag.month, tag.day)
    return [(t0 + timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M") for h in range(a, b + 1)]


def mittel(xs):
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else None


def r(x, n=1):
    return None if x is None else round(x, n)


def jenkinson_collison(p):
    """p: Liste mit 16 Bodendruckwerten (hPa). -> dict mit Typ, Richtung, F, Z"""
    p = [None] + p  # 1-basiert wie in der Literatur
    phi = math.radians(_L0)
    sc = 1 / math.cos(phi)
    zs1 = math.sin(phi) / math.sin(phi - math.radians(5))
    zs2 = math.sin(phi) / math.sin(phi + math.radians(5))
    zsc = 1 / (2 * math.cos(phi) ** 2)
    W = 0.5 * (p[12] + p[13]) - 0.5 * (p[4] + p[5])
    S = sc * (0.25 * (p[5] + 2 * p[9] + p[13]) - 0.25 * (p[4] + 2 * p[8] + p[12]))
    ZW = zs1 * (0.5 * (p[15] + p[16]) - 0.5 * (p[8] + p[9])) - zs2 * (0.5 * (p[8] + p[9]) - 0.5 * (p[1] + p[2]))
    ZS = zsc * (0.25 * (p[6] + 2 * p[10] + p[14]) - 0.25 * (p[5] + 2 * p[9] + p[13])
                - 0.25 * (p[4] + 2 * p[8] + p[12]) + 0.25 * (p[3] + 2 * p[7] + p[11]))
    F = math.hypot(W, S)
    Z = ZW + ZS
    herkunft = math.degrees(math.atan2(-W, -S)) % 360  # Richtung, aus der die Strömung kommt
    sektor = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"][int(((herkunft + 22.5) % 360) // 45)]
    if F < 6 and abs(Z) < 6:
        typ = "U"
    elif abs(Z) < F:
        typ = sektor
    elif abs(Z) > 2 * F:
        typ = "C" if Z > 0 else "A"
    else:
        typ = ("C" if Z > 0 else "A") + sektor
    return {"typ": typ, "richtung": sektor, "herkunft_grad": round(herkunft), "F": round(F, 1), "Z": round(Z, 1)}


def jc_name(typ):
    if typ == "U":
        return "flache, gradientschwache Druckverteilung"
    if typ == "A":
        return "Hochdrucklage (antizyklonal)"
    if typ == "C":
        return "Tiefdrucklage (zyklonal)"
    if typ[0] in "AC" and len(typ) > 1:
        return f"{RICHTUNG[typ[1:]]}lage, {'antizyklonal' if typ[0] == 'A' else 'zyklonal'}"
    return f"{RICHTUNG[typ]}lage"


def laplace(z):
    """z: 9 Werte (3x3, Abstand 3°) -> Laplace in der Mitte (m / (100 km)^2); > 0 = Trog/zyklonal"""
    dy = 3 * 111.2
    dx = 3 * 111.2 * math.cos(math.radians(DE_LAT[1]))
    c = z[4]
    return ((z[3] + z[5] - 2 * c) / dx ** 2 + (z[1] + z[7] - 2 * c) / dy ** 2) * 1e4


def dwd_kuerzel(wind, z925, z500, rf700):
    """Kürzel nach dem Schema der objektiven DWD-Wetterlagenklassifikation (angenähert)."""
    u = [-s * math.sin(math.radians(d)) for s, d in wind]
    v = [-s * math.cos(math.radians(d)) for s, d in wind]
    um, vm = mittel(u), mittel(v)
    betrag = math.hypot(um, vm)
    skalar = mittel([s for s, _ in wind])
    herkunft = math.degrees(math.atan2(-um, -vm)) % 360
    quadrant = ["NO", "SO", "SW", "NW"][min(int(herkunft // 90), 3)]
    # gleiche Quadranten zählen (DWD: mind. 2/3 der Punkte)
    q_punkt = [["NO", "SO", "SW", "NW"][min(int((math.degrees(math.atan2(-a, -b)) % 360) // 90), 3)] for a, b in zip(u, v)]
    if betrag < 4 or q_punkt.count(quadrant) < 6 or betrag < 0.5 * skalar:
        quadrant = "XX"
    c925 = "Z" if laplace(z925) > 0 else "A"
    c500 = "Z" if laplace(z500) > 0 else "A"
    feucht = "F" if rf700 is not None and rf700 >= 60 else "T"
    return {"kuerzel": quadrant + c925 + c500 + feucht, "anstroemung": quadrant, "wind700": round(betrag, 1),
            "zykl925": round(laplace(z925), 2), "zykl500": round(laplace(z500), 2), "rf700": r(rf700, 0)}


def tag_auswerten(tag, jc, de, sat):
    erg = {}
    # --- Jenkinson-Collison aus dem Tagesmittel des Bodendrucks
    p = [mittel([pt["pressure_msl"].get(t) for t in zeiten(tag, 0, 23)]) for pt in jc]
    if all(x is not None for x in p):
        j = jenkinson_collison(p)
        j["name"] = jc_name(j["typ"])
        erg["jc"] = j

    def feld(var, a=0, b=23, f=mittel):
        return [f([pt.get(var, {}).get(t) for t in zeiten(tag, a, b)]) for pt in de]

    # --- DWD-Schema (12 UTC)
    try:
        wind = [(pt["wind_speed_700hPa"][z] / 3.6, pt["wind_direction_700hPa"][z])
                for pt in de for z in [zeiten(tag, 12, 12)[0]]]
        z925 = [pt["geopotential_height_925hPa"][zeiten(tag, 12, 12)[0]] for pt in de]
        z500 = [pt["geopotential_height_500hPa"][zeiten(tag, 12, 12)[0]] for pt in de]
        erg["dwd"] = dwd_kuerzel(wind, z925, z500, mittel(feld("relative_humidity_700hPa", 12, 12)))
    except Exception as e:  # noqa
        print(f"  {tag}: DWD-Schema nicht bestimmbar ({e})")

    # --- Luftmasse und Wechsel
    t850 = mittel(feld("temperature_850hPa"))
    t850_vt = mittel(feld("temperature_850hPa", -24, -1))
    erg["t850"] = r(t850)
    erg["t850_aenderung"] = r(t850 - t850_vt) if t850 is not None and t850_vt is not None else None
    # Temperatursprung innerhalb des Tages (Frontdurchgang)
    t_verlauf = [mittel([pt.get("temperature_850hPa", {}).get(t) for pt in de]) for t in zeiten(tag, 0, 23)]
    t_verlauf = [x for x in t_verlauf if x is not None]
    erg["t850_spanne"] = r(max(t_verlauf) - min(t_verlauf)) if t_verlauf else None

    # --- Bewölkung: Nacht 18-06 UTC (wie Tmin-Fenster), Tag 06-18 UTC
    erg["wolken_nacht"] = r(mittel(feld("cloud_cover", -6, 6)), 0)
    erg["wolken_tag"] = r(mittel(feld("cloud_cover", 6, 18)), 0)
    erg["wolken_tief_tag"] = r(mittel(feld("cloud_cover_low", 6, 18)), 0)
    nacht = feld("cloud_cover", -6, 6)
    erg["klar_nacht_anteil"] = r(sum(1 for x in nacht if x is not None and x < 30) / len(nacht), 2)
    tief = feld("cloud_cover_low", 6, 18)
    erg["hochnebel_anteil"] = r(sum(1 for x in tief if x is not None and x >= 75) / len(tief), 2)

    # --- Inversion: T850 minus T2m am Morgen (06 UTC), > 0 = Inversion
    inv = [pt.get("temperature_850hPa", {}).get(zeiten(tag, 6, 6)[0], None) for pt in de]
    t2 = [pt.get("temperature_2m", {}).get(zeiten(tag, 6, 6)[0], None) for pt in de]
    d = [a - b for a, b in zip(inv, t2) if a is not None and b is not None]
    erg["inversion_06"] = r(mittel(d))

    # --- Labilität, Wind, Druckgradient, Niederschlag
    erg["cape_max"] = r(max([x for x in feld("cape", 0, 23, lambda xs: max([y for y in xs if y is not None], default=None)) if x is not None], default=None), 0)
    boe = [x for x in feld("wind_gusts_10m", 0, 23, lambda xs: max([y for y in xs if y is not None], default=None)) if x is not None]
    erg["boe_max_modell"] = r(max(boe) / 3.6) if boe else None
    pm = [x for x in feld("pressure_msl") if x is not None]
    erg["druck_spanne_de"] = r(max(pm) - min(pm)) if pm else None
    erg["druck_mittel_de"] = r(mittel(pm))
    erg["rr_modell"] = r(mittel(feld("precipitation", 6, 29, lambda xs: sum(y for y in xs if y is not None))))

    # --- Satellit: Klarheitsindex = Globalstrahlung / Strahlung am Oberrand
    if sat:
        kt = []
        for pt in sat:
            g = [pt.get("shortwave_radiation", {}).get(t) for t in zeiten(tag, 0, 23)]
            o = [pt.get("terrestrial_radiation", {}).get(t) for t in zeiten(tag, 0, 23)]
            paare = [(a, b) for a, b in zip(g, o) if a is not None and b is not None]
            if len(paare) >= 20 and sum(b for _, b in paare) > 0:
                kt.append(sum(a for a, _ in paare) / sum(b for _, b in paare))
        if len(kt) >= 5:
            erg["sat_klarheit"] = r(mittel(kt), 2)
            erg["sat_klarheit_nord"] = r(mittel(kt[:3]), 2)
            erg["sat_klarheit_sued"] = r(mittel(kt[6:]), 2)
    return erg


def main():
    alt = json.loads(ZIEL.read_text(encoding="utf-8")) if ZIEL.exists() else {}
    gestern = (datetime.now(timezone.utc) - timedelta(days=1)).date()
    if gestern.isoformat() in alt and "--immer" not in sys.argv:
        print(f"Wetterlage für {gestern} schon vorhanden, nichts zu tun.")
        return 0
    vorhanden = [k for k in alt if not k.startswith("_")]
    TAGE = TAGE_MAX if len(vorhanden) < 30 else TAGE_NORMAL

    print("Lade Bodendruck Mitteleuropa (Jenkinson-Collison) ...")
    jc = stundenreihe(anfrage(API, JC_PUNKTE, hourly="pressure_msl", past_days=TAGE, forecast_days=1))
    print("Lade Felder über Deutschland ...")
    de = stundenreihe(anfrage(API, DE_PUNKTE, hourly=",".join(DE_STUNDE), past_days=TAGE, forecast_days=1))
    sat = None
    try:
        print("Lade Satellitenstrahlung (EUMETSAT) ...")
        start = gestern - timedelta(days=TAGE - 1)
        sat = stundenreihe(anfrage(SAT, DE_PUNKTE, hourly="shortwave_radiation,terrestrial_radiation",
                                   models="satellite_radiation_seamless",
                                   start_date=start.isoformat(), end_date=gestern.isoformat()))
    except Exception as e:  # noqa
        print("  Satellit nicht verfügbar:", e)

    neu = dict(alt)
    tag = gestern - timedelta(days=TAGE - 2 if TAGE > TAGE_NORMAL else TAGE - 1)
    n = 0
    while tag <= gestern:
        try:
            erg = tag_auswerten(tag, jc, de, sat)
        except Exception as e:  # noqa
            print(f"  {tag}: {e}")
            erg = None
        if erg and "jc" in erg:
            # ältere Satellitenwerte behalten, falls diesmal nicht geladen
            vorher = alt.get(tag.isoformat(), {})
            for k in ("sat_klarheit", "sat_klarheit_nord", "sat_klarheit_sued"):
                if k not in erg and k in vorher:
                    erg[k] = vorher[k]
            neu[tag.isoformat()] = erg
            n += 1
        tag += timedelta(days=1)
    neu["_stand"] = datetime.now(timezone.utc).isoformat(timespec="minutes")
    ZIEL.parent.mkdir(parents=True, exist_ok=True)
    ZIEL.write_text(json.dumps(dict(sorted(neu.items())), ensure_ascii=False, indent=0), encoding="utf-8")
    g = neu.get(gestern.isoformat(), {})
    print(f"{n} Tage ausgewertet. Gestern: {g.get('jc', {}).get('name')} | DWD-Schema {g.get('dwd', {}).get('kuerzel')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
