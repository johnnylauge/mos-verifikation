"""
Lauge-MOS-Tipp für das Wetterturnier (wetterturnier.de), Städte Berlin und Leipzig.

Leipzig (Johnny 19.12.): gewertet gegen Schkeuditz/Leipzig-Halle (WMO 10469, DWD 02932)
und Leipzig-Holzhausen (WMO 10471, DWD 02928), sonst alles wie Berlin.

Gewertet wird gegen Berlin-Dahlem (WMO 10381, DWD 00403) und Potsdam (WMO 10379,
DWD 03987): Ein Tipp zwischen den beiden Messungen zählt als Treffer. Deshalb wird
für beide Stationen getrennt gerechnet und die Mitte als Tipp ausgegeben.

Parameter je Tag (Samstag, Sonntag; Abgabe Freitag 15 UTC):
  Sd1   Sonnenschein 11–12 UTC in min
  Sd24  relative Sonnenscheindauer 0–24 UTC in % der astronomisch möglichen
  dd12  Windrichtung 12 UTC in Grad (auf 10 gerundet)
  ff12  Windgeschwindigkeit 12 UTC in m/s
  fx24  stärkste Böe 0–24 UTC in m/s
  PPP12 Luftdruck auf Meereshöhe 12 UTC in hPa
  Tmin  18 UTC (Vortag) bis 06 UTC, Tmax 06–18 UTC, T12, Td12 (12 UTC) in °C
  RR1   größte Stundenmenge 0–24 UTC, RR24 Tagessumme 0–24 UTC in mm

Vorgehen (wie Stufe 1 des Lauge-MOS): Für jede Größe und jeden Vorlauf werden die
Stundenwerte von DWD-MOSMIX und mehreren Open-Meteo-Modellen auf das Turnier-
Zeitfenster gebracht, je Modell und Station mit dem exponentiell gewichteten Fehler
der letzten Wochen bias-korrigiert und mit 1/MSE gewichtet gemittelt. Die Tageswerte
des Lauge-MOS (Tmax, RR24, fx24, Sd24) gehen als zusätzliches "Modell" ein.
Gelernt wird nur aus Tagen, deren Messung vor dem Ausgabetag vorlag (kein Lookahead).

Messungen: DWD-CDC Stunden- und 10-Minuten-Werte (recent).
Ergebnis: daten/turnier/tipp_<Samstag>.json für Berlin, tipp_leipzig_<Samstag>.json für Leipzig
(verifiziere.py legt den neuesten als _site/d/turnier.json ab).
Aufruf: python turnier.py (vor verifiziere.py; nutzt die gespeicherten Lauge-MOS-Werte in daten/lauge)
"""
import csv
import gzip
import io
import json
import math
import os
import re
import sys
import time
import urllib.request
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

BASIS = Path(__file__).resolve().parent
ZIEL = BASIS / "daten" / "turnier"

STAEDTE = {
    # stadt: {dwd_id: (wmo, name, lat, lon, hoehe)}; Turnierstationen laut wetterturnier.de
    "berlin": {
        "00403": ("10381", "Berlin-Dahlem", 52.4537, 13.3017, 51),
        "03987": ("10379", "Potsdam", 52.3812, 13.0622, 81),
    },
    "leipzig": {
        "02932": ("10469", "Leipzig/Halle (Schkeuditz)", 51.4347, 12.2396, 131),
        "02928": ("10471", "Leipzig-Holzhausen", 51.3151, 12.4462, 138),
    },
}
STADT_NAMEN = {"berlin": "Berlin", "leipzig": "Leipzig"}
STADT = "berlin"
STATIONEN = dict(STAEDTE[STADT])
PRAEFIX = ""          # Berlin behält die alten Dateinamen, Leipzig bekommt "leipzig_"
GROESSEN = ["Sd1", "Sd24", "dd12", "ff12", "fx24", "PPP12", "Tmin", "T12", "Tmax", "Td12", "RR1", "RR24"]
EINHEIT = {"Sd1": "min", "Sd24": "%", "dd12": "°", "ff12": "m/s", "fx24": "m/s", "PPP12": "hPa",
           "Tmin": "°C", "T12": "°C", "Tmax": "°C", "Td12": "°C", "RR1": "mm", "RR24": "mm"}
NAMEN = {"Sd1": "Sonne 11–12 UTC", "Sd24": "Sonne relativ", "dd12": "Windrichtung 12 UTC",
         "ff12": "Wind 12 UTC", "fx24": "Böe max.", "PPP12": "Luftdruck 12 UTC", "Tmin": "Tmin 18–06 UTC",
         "T12": "Temperatur 12 UTC", "Tmax": "Tmax 06–18 UTC", "Td12": "Taupunkt 12 UTC",
         "RR1": "Niederschlag max. 1 h", "RR24": "Niederschlag 24 h"}
GRENZEN = {"Sd1": (0, 60), "Sd24": (0, 100), "ff12": (0, None), "fx24": (0, None), "RR1": (0, None),
           "RR24": (0, None)}

OM_MODELLE = {
    "icon_eu": "ICON-EU",
    "icon_d2": "ICON-D2",
    "ecmwf_ifs": "ECMWF-IFS",
    "ecmwf_aifs025_single": "ECMWF-AIFS",
    "gfs_global": "GFS",
    "ukmo_global_deterministic_10km": "UKMO",
    "meteofrance_seamless": "Météo-France",
    "knmi_seamless": "KNMI",
}
OM_VARS = ["temperature_2m", "dew_point_2m", "pressure_msl", "wind_speed_10m", "wind_direction_10m",
           "wind_gusts_10m", "precipitation", "sunshine_duration"]
VORLAEUFE = (1, 2, 3)
LERN_TAGE = 90
LAMBDA = 0.95
SCHRUMPF = 5          # Bias wird bei n Paaren mit n/(n+SCHRUMPF) gewichtet
MIN_PAARE = 5

CDC = "https://opendata.dwd.de/climate_environment/CDC/observations_germany/climate/"
MOSMIX_EINZEL = ("https://opendata.dwd.de/weather/local_forecasts/mos/MOSMIX_L/single_stations/"
                 "{wmo}/kml/MOSMIX_L_LATEST_{wmo}.kmz")
MOS_ELEMENTE = ["TTT", "Td", "PPPP", "DD", "FF", "FX1", "SunD1", "RR1c"]
NS_KML = "{http://www.opengis.net/kml/2.2}"
NS_DWD = "{https://opendata.dwd.de/weather/lib/pointforecast_dwd_extension_V1_0.xsd}"

JETZT = datetime.now(timezone.utc)
if os.environ.get("TURNIER_JETZT"):
    JETZT = datetime.fromisoformat(os.environ["TURNIER_JETZT"]).replace(tzinfo=timezone.utc)


# ---------------------------------------------------------------- Hilfen
def hole(url, versuche=4, timeout=120):
    for i in range(versuche):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "mos-verifikation/1.0"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except Exception as e:  # noqa
            code = getattr(e, "code", None)
            if code == 404 or i == versuche - 1:
                raise
            time.sleep(65 if code == 429 else 10)


CACHE = ZIEL / "cache"   # nicht im Repo, wird über actions/cache zwischen den Läufen gehalten


def alt(pfad, stunden):
    """True, wenn die Datei fehlt oder ihr Abruf (laut cache/stand.json) älter ist als stunden."""
    stand = lies_json(CACHE / "stand.json", {}) or {}
    t = stand.get(pfad.name)
    if not pfad.exists() or not t:
        return True
    return (JETZT - datetime.fromisoformat(t)).total_seconds() > stunden * 3600


def merke(pfad):
    stand = lies_json(CACHE / "stand.json", {}) or {}
    stand[pfad.name] = JETZT.isoformat()
    schreibe_json(CACHE / "stand.json", stand)


def zeit(s):
    return datetime.strptime(s[:13], "%Y-%m-%dT%H").replace(tzinfo=timezone.utc)


def zstr(t):
    return t.strftime("%Y-%m-%dT%H")


def schreibe_json(pfad, obj):
    pfad.parent.mkdir(parents=True, exist_ok=True)
    pfad.write_text(json.dumps(obj, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")


def lies_json(pfad, standard=None):
    try:
        return json.loads(pfad.read_text(encoding="utf-8"))
    except Exception:  # noqa
        return standard


def tageslaenge_min(lat, tag):
    n = tag.timetuple().tm_yday
    dekl = math.radians(23.44) * math.sin(math.radians(360 / 365 * (n - 81)))
    x = -math.tan(math.radians(lat)) * math.tan(dekl)
    return 24 / math.pi * math.acos(max(-1.0, min(1.0, x))) * 60


def zahl(x):
    try:
        f = float(x)
    except (TypeError, ValueError):
        return None
    if f <= -998 or math.isnan(f):
        return None
    return f


# ---------------------------------------------------------------- Messungen (CDC)
STUNDEN_PRODUKTE = {
    # Ordner, Kürzel, {Spalte: Name}
    "air_temperature": ("TU", {"TT_TU": "t"}),
    "dew_point": ("TD", {"TD": "td"}),
    "pressure": ("P0", {"P": "p"}),
    "wind": ("FF", {"F": "ff", "D": "dd"}),
    "extreme_wind": ("FX", {"FX_911": "fx"}),
    "sun": ("SD", {"SD_SO": "sd"}),
    "precipitation": ("RR", {"R1": "rr"}),
}
ZEHN_PRODUKTE = {
    "extreme_temperature": ("extrema_temp", {"TX_10": "tx", "TN_10": "tn"}),
    "extreme_wind": ("extrema_wind", {"FX_10": "fx"}),
    "precipitation": ("nieder", {"RWS_10": "rr"}),
}


def lies_cdc_zip(roh, spalten, zehn=False):
    """{zeit_str: {name: wert}}; Zeit = Ende des Intervalls in UTC."""
    out = {}
    zf = zipfile.ZipFile(io.BytesIO(roh))
    namen = [n for n in zf.namelist() if n.lower().startswith("produkt")]
    if not namen:
        return out
    text = zf.read(namen[0]).decode("latin-1")
    zeilen = text.splitlines()
    kopf = [k.strip() for k in zeilen[0].split(";")]
    idx = {s: kopf.index(s) for s in spalten if s in kopf}
    i_t = kopf.index("MESS_DATUM")
    for z in zeilen[1:]:
        p = z.split(";")
        if len(p) < len(kopf) - 1:
            continue
        md = p[i_t].strip()
        try:
            if zehn:
                t = datetime.strptime(md[:12], "%Y%m%d%H%M")
            else:
                t = datetime.strptime(md[:10], "%Y%m%d%H")
        except ValueError:
            continue
        if t < (JETZT.replace(tzinfo=None) - timedelta(days=LERN_TAGE + 10)):
            continue
        werte = {}
        for s, i in idx.items():
            w = zahl(p[i].strip())
            if w is not None:
                werte[spalten[s]] = w
        if werte:
            out[t.strftime("%Y-%m-%dT%H:%M" if zehn else "%Y-%m-%dT%H")] = werte
    return out


def hole_messungen():
    """Stundenwerte und 10-min-Extreme beider Stationen, einmal je 6 h neu geladen."""
    pfad = CACHE / f"{PRAEFIX}messungen.json.gz"
    if not alt(pfad, 6):
        with gzip.open(pfad, "rt", encoding="utf-8") as f:
            return json.load(f)
    alles = {}
    for sid in STATIONEN:
        st, zehn = {}, {}
        for ordner, (kurz, spalten) in STUNDEN_PRODUKTE.items():
            url = f"{CDC}hourly/{ordner}/recent/stundenwerte_{kurz}_{sid}_akt.zip"
            try:
                for t, w in lies_cdc_zip(hole(url), spalten).items():
                    st.setdefault(t, {}).update(w)
            except Exception as e:  # noqa
                print(f"  Turnier: {ordner} {sid} nicht ladbar: {e}")
        for ordner, (kurz, spalten) in ZEHN_PRODUKTE.items():
            url = f"{CDC}10_minutes/{ordner}/recent/10minutenwerte_{kurz}_{sid}_akt.zip"
            try:
                for t, w in lies_cdc_zip(hole(url, timeout=300), spalten, zehn=True).items():
                    zehn.setdefault(t, {}).update(w)
            except Exception as e:  # noqa
                print(f"  Turnier: 10 min {ordner} {sid} nicht ladbar: {e}")
        alles[sid] = {"h": st, "z": zehn}
        print(f"  Turnier: Messungen {sid}: {len(st)} Stunden, {len(zehn)} 10-min-Werte")
    pfad.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(pfad, "wt", encoding="utf-8") as f:
        json.dump(alles, f, separators=(",", ":"))
    merke(pfad)
    return alles


def ziel_werte(mess, tag):
    """Turnier-Messwerte eines Tages für eine Station (None, wenn unvollständig)."""
    h, z = mess.get("h", {}), mess.get("z", {})
    t0 = datetime(tag.year, tag.month, tag.day)

    def hw(stunde, name):
        return h.get((t0 + timedelta(hours=stunde)).strftime("%Y-%m-%dT%H"), {}).get(name)

    def reihe(a, b, name):
        w = [hw(s, name) for s in range(a, b + 1)]
        return None if any(x is None for x in w) else w

    def zehn(a_min, b_min, name):
        """10-min-Werte mit Ende in (a, b] Minuten nach Tagesbeginn."""
        out = []
        for m in range(a_min + 10, b_min + 1, 10):
            w = z.get((t0 + timedelta(minutes=m)).strftime("%Y-%m-%dT%H:%M"), {}).get(name)
            if w is None:
                return None
            out.append(w)
        return out

    e = {}
    x = hw(12, "sd")
    if x is not None:
        e["Sd1"] = x
    s = reihe(1, 24, "sd")
    if s is not None:
        e["Sd24"] = 100 * sum(s) / tageslaenge_min(STATIONEN_LAT.get(mess.get("_sid"), 52.4), tag)
    for name, g in (("dd", "dd12"), ("ff", "ff12"), ("p", "PPP12"), ("t", "T12"), ("td", "Td12")):
        x = hw(12, name)
        if x is not None:
            e[g] = x
    # Extreme bevorzugt aus 10-min-Werten, sonst Stundenwerte
    s = zehn(-6 * 60, 6 * 60, "tn")
    e_tmin = min(s) if s else (min(r) if (r := reihe(-6, 6, "t")) else None)
    if e_tmin is not None:
        e["Tmin"] = e_tmin
    s = zehn(6 * 60, 18 * 60, "tx")
    e_tmax = max(s) if s else (max(r) if (r := reihe(6, 18, "t")) else None)
    if e_tmax is not None:
        e["Tmax"] = e_tmax
    s = zehn(0, 24 * 60, "fx")
    e_fx = max(s) if s else (max(r) if (r := reihe(1, 24, "fx")) else None)
    if e_fx is not None:
        e["fx24"] = e_fx
    s = zehn(0, 24 * 60, "rr")
    if s:
        e["RR24"] = sum(s)
        e["RR1"] = max(sum(s[i:i + 6]) for i in range(len(s) - 5))
    else:
        r = reihe(1, 24, "rr")
        if r is not None:
            e["RR24"] = sum(r)
            e["RR1"] = max(r)
    return e


STATIONEN_LAT = {sid: s[2] for st in STAEDTE.values() for sid, s in st.items()}


def setze_stadt(stadt):
    """Stationen und Dateinamen auf eine Turnierstadt umstellen."""
    global STADT, PRAEFIX
    STADT = stadt
    PRAEFIX = "" if stadt == "berlin" else f"{stadt}_"
    STATIONEN.clear()
    STATIONEN.update(STAEDTE[stadt])
    QUELLEN["mosmix"].clear()
    QUELLEN["lauge"].clear()


# ---------------------------------------------------------------- Vorhersagen
def tag_aus_stunden(reihen, tag, lat):
    """reihen: {zeit_str (Ende der Stunde): {t, td, p, ff, dd, fx, rr, sd(min)}} -> Turniergrößen."""
    t0 = datetime(tag.year, tag.month, tag.day)

    def w(stunde, name):
        return reihen.get((t0 + timedelta(hours=stunde)).strftime("%Y-%m-%dT%H"), {}).get(name)

    def reihe(a, b, name):
        x = [w(s, name) for s in range(a, b + 1)]
        return None if any(v is None for v in x) else x

    e = {}
    if (x := w(12, "sd")) is not None:
        e["Sd1"] = x
    if (s := reihe(1, 24, "sd")) is not None:
        e["Sd24"] = 100 * sum(s) / tageslaenge_min(lat, tag)
    for name, g in (("dd", "dd12"), ("ff", "ff12"), ("p", "PPP12"), ("t", "T12"), ("td", "Td12")):
        if (x := w(12, name)) is not None:
            e[g] = x
    if (s := reihe(-6, 6, "t")) is not None:
        e["Tmin"] = min(s)
    if (s := reihe(6, 18, "t")) is not None:
        e["Tmax"] = max(s)
    if (s := reihe(1, 24, "fx")) is not None:
        e["fx24"] = max(s)
    if (s := reihe(1, 24, "rr")) is not None:
        e["RR24"] = sum(s)
        e["RR1"] = max(s)
    return e


def om_reihen(antwort, suffix=""):
    """Open-Meteo-Antwort -> {modellname: {zeit_str: werte}}."""
    h = antwort.get("hourly", {})
    zeiten = h.get("time", [])
    out = {}
    abb = {"temperature_2m": "t", "dew_point_2m": "td", "pressure_msl": "p", "wind_speed_10m": "ff",
           "wind_direction_10m": "dd", "wind_gusts_10m": "fx", "precipitation": "rr", "sunshine_duration": "sd"}
    for kurz, name in OM_MODELLE.items():
        r = {}
        for var, k in abb.items():
            werte = h.get(f"{var}{suffix}_{kurz}")
            if werte is None:
                continue
            for t, x in zip(zeiten, werte):
                if x is None:
                    continue
                if k == "sd":
                    x = x / 60.0
                r.setdefault(t[:13], {})[k] = x
        if r:
            out[name] = r
    return out


def om_url(api, sid, extra, vars_):
    wmo, name, lat, lon, hoehe = STATIONEN[sid]
    return (f"{api}?latitude={lat}&longitude={lon}&elevation={hoehe}"
            f"&hourly={','.join(vars_)}&models={','.join(OM_MODELLE)}"
            f"&timezone=UTC&wind_speed_unit=ms{extra}")


def hole_om_verlauf():
    """Vergangene Läufe (Vorlauf 1–3 Tage) stündlich je Station; voll beim ersten Mal, dann 7 Tage."""
    pfad = CACHE / f"{PRAEFIX}openmeteo_verlauf.json.gz"
    alt_daten = {}
    if pfad.exists():
        with gzip.open(pfad, "rt", encoding="utf-8") as f:
            alt_daten = json.load(f)
        if not alt(pfad, 20):
            return alt_daten
    tage = 7 if alt_daten else LERN_TAGE
    vars_ = [f"{v}_previous_day{L}" for v in OM_VARS for L in VORLAEUFE]
    for sid in STATIONEN:
        url = om_url("https://previous-runs-api.open-meteo.com/v1/forecast", sid,
                     f"&past_days={tage}&forecast_days=1", vars_)
        try:
            antwort = json.loads(hole(url, timeout=300))
        except Exception as e:  # noqa
            print(f"  Turnier: Open-Meteo-Verlauf {sid} nicht ladbar: {e}")
            continue
        for L in VORLAEUFE:
            for modell, r in om_reihen(antwort, f"_previous_day{L}").items():
                ziel = alt_daten.setdefault(sid, {}).setdefault(str(L), {}).setdefault(modell, {})
                ziel.update(r)
        # Grenze 600 Einheiten/Minute
        time.sleep(20)
    grenze = zstr(JETZT - timedelta(days=LERN_TAGE + 5))
    for sid in alt_daten.values():
        for L in sid.values():
            for modell in L:
                L[modell] = {t: w for t, w in L[modell].items() if t >= grenze}
    pfad.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(pfad, "wt", encoding="utf-8") as f:
        json.dump(alt_daten, f, separators=(",", ":"))
    merke(pfad)
    print(f"  Turnier: Open-Meteo-Verlauf ({tage} Tage) aktualisiert")
    return alt_daten


def hole_om_aktuell():
    """Aktuelle Läufe, höchstens alle 2 Stunden neu."""
    pfad = CACHE / f"{PRAEFIX}openmeteo_aktuell.json"
    daten = lies_json(pfad, {})
    if daten and not alt(pfad, 1.5):
        return daten
    neu = {}
    for sid in STATIONEN:
        url = om_url("https://api.open-meteo.com/v1/forecast", sid, "&past_days=0&forecast_days=5", OM_VARS)
        try:
            neu[sid] = om_reihen(json.loads(hole(url)))
        except Exception as e:  # noqa
            print(f"  Turnier: Open-Meteo aktuell {sid} nicht ladbar: {e}")
            return daten
    neu["_abruf"] = JETZT.strftime("%Y-%m-%dT%H:%MZ")
    schreibe_json(pfad, neu)
    merke(pfad)
    return neu


def lies_mosmix_kmz(roh):
    zf = zipfile.ZipFile(io.BytesIO(roh))
    kml = [n for n in zf.namelist() if n.lower().endswith(".kml")][0]
    root = zf.read(kml)
    issue, zeiten, werte = None, [], {}
    import xml.etree.ElementTree as ET
    for el in ET.fromstring(root).iter():
        if el.tag == NS_DWD + "IssueTime":
            issue = el.text.strip()
        elif el.tag == NS_DWD + "ForecastTimeSteps":
            zeiten = [t.text.strip() for t in el.findall(NS_DWD + "TimeStep")]
        elif el.tag == NS_DWD + "Forecast":
            e = el.get(NS_DWD + "elementName")
            if e in MOS_ELEMENTE:
                werte[e] = el.findtext(NS_DWD + "value").split()
    return issue, zeiten, werte


def mosmix_reihe(zeiten, werte):
    out = {}
    for i, t in enumerate(zeiten):
        r = {}
        for e, k, f in (("TTT", "t", lambda x: x - 273.15), ("Td", "td", lambda x: x - 273.15),
                        ("PPPP", "p", lambda x: x / 100), ("FF", "ff", float), ("DD", "dd", float),
                        ("FX1", "fx", float), ("RR1c", "rr", float), ("SunD1", "sd", lambda x: x / 60)):
            v = werte.get(e)
            if v is None or i >= len(v) or v[i] == "-":
                continue
            r[k] = f(float(v[i]))
        if r:
            out[t[:13]] = r
    return out


def hole_mosmix():
    """Jeden neuen MOSMIX-Lauf beider Stationen speichern (daten/turnier/mosmix/<wmo>_<lauf>.json.gz)."""
    ordner = ZIEL / "mosmix"
    ordner.mkdir(parents=True, exist_ok=True)
    for sid, (wmo, *_r) in STATIONEN.items():
        try:
            issue, zeiten, werte = lies_mosmix_kmz(hole(MOSMIX_EINZEL.format(wmo=wmo)))
        except Exception as e:  # noqa
            print(f"  Turnier: MOSMIX {wmo} nicht ladbar: {e}")
            continue
        lauf = re.sub(r"\D", "", issue or "")[:10]
        pfad = ordner / f"{wmo}_{lauf}.json.gz"
        if lauf and not pfad.exists():
            with gzip.open(pfad, "wt", encoding="utf-8") as f:
                json.dump(mosmix_reihe(zeiten, werte), f, separators=(",", ":"))
            print(f"  Turnier: MOSMIX {wmo} Lauf {lauf} gespeichert")


def mosmix_laeufe(sid):
    """{lauf_datetime: reihen} aus den Einzelstations-Dateien und der allgemeinen MOSMIX-Sammlung (09 UTC)."""
    wmo = STATIONEN[sid][0]
    laeufe = {}
    for pfad in sorted((BASIS / "daten" / "mosmix").glob("MOSMIX_L_*.csv.gz")):
        lauf = datetime.strptime(pfad.name[9:19], "%Y%m%d%H").replace(tzinfo=timezone.utc)
        if lauf < JETZT - timedelta(days=LERN_TAGE + 5):
            continue
        r = {}
        with gzip.open(pfad, "rt", encoding="utf-8") as f:
            for z in csv.DictReader(f, delimiter=";"):
                if z["station"] != wmo:
                    continue
                w = {}
                for e, k, fn in (("TTT", "t", lambda x: x - 273.15), ("FF", "ff", float), ("FX1", "fx", float),
                                 ("RR1c", "rr", float), ("SunD1", "sd", lambda x: x / 60)):
                    if z.get(e):
                        w[k] = fn(float(z[e]))
                r[z["zeit"][:13]] = w
        if r:
            laeufe[lauf] = r
    for pfad in sorted((ZIEL / "mosmix").glob(f"{wmo}_*.json.gz")):
        lauf = datetime.strptime(pfad.name.split("_")[1][:10], "%Y%m%d%H").replace(tzinfo=timezone.utc)
        with gzip.open(pfad, "rt", encoding="utf-8") as f:
            laeufe[lauf] = json.load(f)  # vollständiger als die allgemeine Sammlung
    return laeufe


def lauge_werte(sid, L):
    """Tageswerte des Lauge-MOS je Datum für Vorlauf L, umgerechnet auf Turniergrößen."""
    ordner = BASIS / "daten" / "lauge" if L == 1 else BASIS / "daten" / "lauge" / f"tag{L}"
    out = {}
    for pfad in sorted(ordner.glob("20*.csv.gz")):
        with gzip.open(pfad, "rt", encoding="utf-8") as f:
            for z in csv.DictReader(f, delimiter=";"):
                if z["station"] != sid:
                    continue
                tag = date.fromisoformat(z["datum"])
                e = {}
                for g, k in (("Tmax", "tmax"), ("RR24", "rr"), ("fx24", "fx")):
                    if zahl(z.get(k)) is not None:
                        e[g] = zahl(z[k])
                if zahl(z.get("sd")) is not None:
                    e["Sd24"] = 100 * zahl(z["sd"]) * 60 / tageslaenge_min(STATIONEN[sid][2], tag)
                if z.get("erstellt"):
                    e["_erstellt"] = z["erstellt"]   # wann das Lauge-MOS gerechnet wurde (nur zur Anzeige)
                out[z["datum"]] = e
    return out


# ---------------------------------------------------------------- Lernen und Kombinieren
def winkel_diff(a, b):
    return (a - b + 180) % 360 - 180


def kombiniere(kandidaten, verlauf, g, ausgabe_tag):
    """kandidaten: {modell: wert}; verlauf: {modell: [(datum, vorhersage, messung)]}.
    Rückgabe: (wert, {modell: (gewicht, bias, n)})."""
    stats = {}
    for m in kandidaten:
        paare = sorted(p for p in verlauf.get(m, []) if p[0] < ausgabe_tag)
        sw = sb = 0.0
        n = 0
        for datum, f, y in paare:
            gew = LAMBDA ** (ausgabe_tag - datum).days
            d = winkel_diff(y, f) if g == "dd12" else (y - f)
            sw += gew
            sb += gew * d
            n += 1
        bias = (sb / sw) * n / (n + SCHRUMPF) if sw and g != "dd12" else 0.0
        sq = 0.0
        for datum, f, y in paare:
            gew = LAMBDA ** (ausgabe_tag - datum).days
            d = winkel_diff(y, f) if g == "dd12" else (y - f - bias)
            sq += gew * d * d
        mse = sq / sw if sw else None
        stats[m] = [mse, bias, n]
    gute = sorted(s[0] for s in stats.values() if s[0] is not None and s[2] >= MIN_PAARE)
    ersatz = gute[len(gute) // 2] if gute else 1.0
    gewichte = {}
    for m, (mse, bias, n) in stats.items():
        if n < MIN_PAARE or mse is None:
            mse, bias = ersatz, 0.0
        gewichte[m] = (1.0 / max(mse, 1e-3), bias, n)
    summe = sum(w for w, _b, _n in gewichte.values())
    if not summe:
        return None, {}
    if g == "dd12":
        x = sum(w * math.sin(math.radians(kandidaten[m])) for m, (w, _b, _n) in gewichte.items())
        y = sum(w * math.cos(math.radians(kandidaten[m])) for m, (w, _b, _n) in gewichte.items())
        wert = math.degrees(math.atan2(x, y)) % 360
    else:
        wert = sum(w * (kandidaten[m] + b) for m, (w, b, _n) in gewichte.items()) / summe
    return wert, {m: (round(w / summe, 3), round(b, 2), n) for m, (w, b, n) in gewichte.items()}


def begrenze(g, x):
    lo, hi = GRENZEN.get(g, (None, None))
    if lo is not None:
        x = max(lo, x)
    if hi is not None:
        x = min(hi, x)
    return x


def runde(g, x):
    if x is None:
        return None
    if g == "dd12":
        r = int(round(x / 10.0)) * 10
        return 360 if r in (0, 360) else r
    if g in ("Sd1", "Sd24"):
        return int(round(x))
    return round(x, 1)


def lauf_vor(laeufe, ausgabe, nur_zeit=False):
    """Neuester MOSMIX-Lauf, der zum Ausgabezeitpunkt vorlag (~1,5 h nach Laufbeginn)."""
    ok = [l for l in laeufe if l + timedelta(hours=1, minutes=30) <= ausgabe and l >= ausgabe - timedelta(hours=18)]
    if nur_zeit:
        return max(ok) if ok else None
    return laeufe[max(ok)] if ok else None


# Welche Läufe in den Tipp eingingen (Johnny 18.12.: auf der Seite zeigen)
QUELLEN = {"mosmix": {}, "lauge": {}}


def rechne(messungen, om_verlauf, om_aktuell, ausgabe, tage):
    """Tipp für die Turniertage (Liste von date) zur Ausgabezeit."""
    heute = ausgabe.date()
    ergebnis = {"stationen": {}, "tage": [t.isoformat() for t in tage]}
    pro_station = {}
    for sid, (wmo, name, lat, lon, hoehe) in STATIONEN.items():
        mess = dict(messungen.get(sid, {}))
        mess["_sid"] = sid
        mos = mosmix_laeufe(sid)
        # Messungen je Tag (nur vor dem Ausgabetag gelernt)
        ziele = {}
        for k in range(1, LERN_TAGE + 1):
            d = heute - timedelta(days=k)
            z = ziel_werte(mess, d)
            if z:
                ziele[d] = z
        pro_station[sid] = {}
        for tag in tage:
            L = (tag - heute).days
            Lh = min(max(L, 1), max(VORLAEUFE))
            # Kandidaten für den Zieltag
            kand = {}
            for modell, r in (om_aktuell.get(sid) or {}).items():
                kand[modell] = tag_aus_stunden(r, tag, lat)
            r = lauf_vor(mos, ausgabe)
            if r:
                kand["DWD-MOSMIX"] = tag_aus_stunden(r, tag, lat)
                QUELLEN["mosmix"][sid] = lauf_vor(mos, ausgabe, nur_zeit=True).strftime("%Y-%m-%dT%HZ")
            lauge = lauge_werte(sid, Lh)
            if tag.isoformat() in lauge:
                kand["Lauge-MOS (Tag)"] = lauge[tag.isoformat()]
                if lauge[tag.isoformat()].get("_erstellt"):
                    QUELLEN["lauge"][tag.isoformat()] = lauge[tag.isoformat()]["_erstellt"]
            # Verlauf: gleiche Quelle, gleicher Vorlauf, frühere Tage
            verlauf = {}
            for modell, rr in (om_verlauf.get(sid, {}).get(str(Lh)) or {}).items():
                for d, z in ziele.items():
                    f = tag_aus_stunden(rr, d, lat)
                    for g, y in z.items():
                        if g in f:
                            verlauf.setdefault((modell, g), []).append((d, f[g], y))
            for d, z in ziele.items():
                # MOSMIX: Lauf, der Lh Tage vor d zur selben Uhrzeit vorlag
                aus_d = datetime(d.year, d.month, d.day, ausgabe.hour, ausgabe.minute,
                                 tzinfo=timezone.utc) - timedelta(days=Lh)
                rm = lauf_vor(mos, aus_d)
                if rm:
                    f = tag_aus_stunden(rm, d, lat)
                    for g, y in z.items():
                        if g in f:
                            verlauf.setdefault(("DWD-MOSMIX", g), []).append((d, f[g], y))
                f = lauge.get(d.isoformat())
                if f:
                    for g, y in z.items():
                        if g in f:
                            verlauf.setdefault(("Lauge-MOS (Tag)", g), []).append((d, f[g], y))
            werte = {}
            for g in GROESSEN:
                k = {m: v[g] for m, v in kand.items() if g in v}
                if not k:
                    continue
                vl = {m: verlauf.get((m, g), []) for m in k}
                x, gew = kombiniere(k, vl, g, heute)
                if x is None:
                    continue
                werte[g] = {"wert": begrenze(g, x), "gewichte": gew,
                            "modelle": {m: round(v, 2) for m, v in k.items()}}
            pro_station[sid][tag.isoformat()] = werte
        ergebnis["stationen"][sid] = {"wmo": wmo, "name": name, "lernTage": len(ziele)}
    # Tipp = Mitte der beiden Stationen
    tipp = {}
    for tag in tage:
        t = tag.isoformat()
        zeile = {}
        for g in GROESSEN:
            w = [pro_station[s][t][g]["wert"] for s in STATIONEN if g in pro_station[s].get(t, {})]
            if not w:
                continue
            if g == "dd12":
                x = math.degrees(math.atan2(sum(math.sin(math.radians(a)) for a in w),
                                            sum(math.cos(math.radians(a)) for a in w))) % 360
            else:
                x = sum(w) / len(w)
            zeile[g] = {"tipp": runde(g, x),
                        "stationen": {s: runde(g, pro_station[s][t][g]["wert"]) for s in STATIONEN
                                      if g in pro_station[s].get(t, {})}}
            # Ruhig/umlaufend: bei sehr schwachem Wind Hinweis mitgeben
            if g == "dd12":
                ff = [pro_station[s][t]["ff12"]["wert"] for s in STATIONEN if "ff12" in pro_station[s].get(t, {})]
                if ff and sum(ff) / len(ff) < 0.5:
                    zeile[g]["hinweis"] = "fast windstill (0 = still, 990 = umlaufend)"
        tipp[t] = zeile
    ergebnis["tipp"] = tipp
    ergebnis["details"] = pro_station
    return ergebnis


def main():
    ZIEL.mkdir(parents=True, exist_ok=True)
    hole_mosmix_alle()
    for stadt in STAEDTE:
        setze_stadt(stadt)
        try:
            tipp_stadt()
        except Exception as e:  # noqa  eine Stadt darf die andere nicht aufhalten
            print(f"Turnier {STADT_NAMEN[stadt]}: fehlgeschlagen: {e}")
    return 0


def hole_mosmix_alle():
    for stadt in STAEDTE:
        setze_stadt(stadt)
        hole_mosmix()
    setze_stadt("berlin")


def tipp_stadt():
    """Gerechnet wird nur freitags: ab 12 UTC der erste Tipp, ab 14 UTC ein Update (Abgabe 15 UTC).
    An den anderen Tagen werden nur die MOSMIX-Läufe gesammelt (Lernmaterial, MOSMIX hat kein Archiv)."""
    heute = JETZT.date()
    sa = heute + timedelta(days=1)
    tage = [sa, sa + timedelta(days=1)]
    abgabe = datetime(heute.year, heute.month, heute.day, 15, tzinfo=timezone.utc)
    pfad = ZIEL / f"tipp_{PRAEFIX}{sa.isoformat()}.json"
    alt_erg = lies_json(pfad, {}) or {}
    if os.environ.get("TURNIER_TEST"):  # Probelauf an beliebigen Tagen: morgen und übermorgen
        stufe = "test"
    elif heute.weekday() != 4 or JETZT.hour < 12 or JETZT > abgabe:
        print(f"Turnier {STADT_NAMEN[STADT]}: kein Rechenzeitpunkt (Freitag 12–15 UTC), nur MOSMIX gesammelt")
        return 0
    else:
        stufe = "12" if JETZT.hour < 14 else "14"
        if alt_erg.get("stufe") == stufe:
            print(f"Turnier {STADT_NAMEN[STADT]}: Tipp der Stufe {stufe} UTC liegt schon vor")
            return 0
    messungen = hole_messungen()
    om_verlauf = hole_om_verlauf()
    om_aktuell = hole_om_aktuell()
    erg = rechne(messungen, om_verlauf, om_aktuell, JETZT, tage)
    erg["erstellt"] = JETZT.strftime("%Y-%m-%dT%H:%MZ")
    erg["stufe"] = stufe
    erg["stadt"] = STADT_NAMEN[STADT]
    erg["openmeteoAbruf"] = om_aktuell.get("_abruf")
    erg["quellen"] = {"mosmix": sorted(set(QUELLEN["mosmix"].values())), "lauge": QUELLEN["lauge"],
                      "openmeteo": om_aktuell.get("_abruf")}
    erg["abgabe"] = abgabe.strftime("%Y-%m-%dT%H:%MZ")
    erg["abgabeTipp"] = {"erstellt": erg["erstellt"], "tipp": erg["tipp"], "quellen": erg["quellen"]}
    schreibe_json(pfad, erg)
    print(f"Turnier {STADT_NAMEN[STADT]}: Tipp ({stufe} UTC) gespeichert ({pfad.name})")
    for t, z in erg["tipp"].items():
        print(f"Turnier {STADT_NAMEN[STADT]} {t}: " + ", ".join(f"{g} {z[g]['tipp']}" for g in GROESSEN if g in z))
    return 0


if __name__ == "__main__":
    sys.exit(main())
