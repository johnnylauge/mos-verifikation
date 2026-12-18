"""Register 1 der Synoptik-Mappe: Was messen die DWD-Stationen gerade?

Quelle: DWD-Stundenmeldungen ("POI", frei, opendata.dwd.de/weather/weather_reports/poi/),
eine CSV je Station mit den letzten rund 24 Stunden: Temperatur, Taupunkt, Feuchte, Wind, Böen,
Niederschlag (1/3/6/12/24 h), Tmax/Tmin über 12 h, Schnee, Sonne, Bewölkung, Sicht, Druck,
aktuelles Wetter sowie die Werte des Vortags (Tmax, Tmin, Böe, Sonne).

Genommen werden alle MOSMIX-Stationen (daten/mosmix_stationen.csv), die in einem deutschen
Bundesland liegen (Punkt-in-Fläche mit bl_paths.json, so kommt auch das BL-Kürzel zustande).

Ablage: daten/beob/aktuell.json (nicht im Repo, wird bei jedem Lauf neu geholt);
verifiziere.py legt sie als _site/d/beob.json neben beobachtung.html.
"""
import csv
import gzip
import json
import math
import re
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import sammle_zehn

BASIS = Path(__file__).resolve().parent
ZIEL = BASIS / "daten" / "beob"
POI = "https://opendata.dwd.de/weather/weather_reports/poi/"
STUNDEN = 25          # so viele Termine (volle Stunden) zurück
SPEICHER = ZIEL / "cache" / "stunden.json.gz"   # Stundenwerte der letzten Tage (GitHub-Actions-Cache, nicht im Repo)
# Stundenwerte, die sammle_zehn.py als Ersatz braucht, wenn 10-min-Werte fehlen (Kürzel aus AKTUELL)
MERKEN = ["t", "fx1", "rr1", "sd1", "sh", "tx12", "tn12", "rr6", "rr12"]

# Kürzel -> Spalte der POI-CSV (englische Kopfzeile)
AKTUELL = {
    "t": "dry_bulb_temperature_at_2_meter_above_ground",
    "td": "dew_point_temperature_at_2_meter_above_ground",
    "rf": "relative_humidity",
    "t5": "temperature_at_5_cm_above_ground",
    "tx12": "maximum_temperature_last_12_hours_2_meters_above_ground",
    "tn12": "minimum_temperature_last_12_hours_2_meters_above_ground",
    "tn5": "minimum_temperature_last_12_hours_5_cm_above_ground",
    "ff": "mean_wind_speed_during last_10_min_at_10_meters_above_ground",
    "dd": "mean_wind_direction_during_last_10 min_at_10_meters_above_ground",
    "fx1": "maximum_wind_speed_last_hour",
    "fx6": "maximum_wind_speed_during_last_6_hours",
    "rr1": "precipitation_amount_last_hour",
    "rr3": "precipitation_amount_last_3_hours",
    "rr6": "precipitation_amount_last_6_hours",
    "rr12": "precipitation_last_12_hours",
    "rr24": "precipitation_amount_last_24_hours",
    "sh": "total_snow_depth",
    "nsh": "depth_of_new_snow",
    "sd1": "total_time_of_sunshine_during_last_hour",
    "n": "cloud_cover_total",
    "vv": "horizontal_visibility",
    "wb": "height_of_base_of_lowest_cloud_above_station",
    "p": "pressure_reduced_to_mean_sea_level",
    "ww": "present_weather",
}
VORTAG = {
    "tx": "maximum_of_temperature_for_previous_day",
    "tn": "minimum_of_temperature_for_previous_day",
    "tn5": "minimum_of_temperature_at_5_cm_above_ground_for_previous_day",
    "tm": "daily_mean_of_temperature_previous_day",
    "fx": "maximum_wind_speed_for_previous_day",
    "sd": "total_time_of_sunshine_past_day",
}


# ---------------------------------------------------------------- Bundesländer
def _flaechen():
    """[(Name, [Ring, ...])] aus bl_paths.json (SVG-Pfade, nur M/L/Z, Kartenkoordinaten)."""
    out = []
    for b in json.loads((BASIS / "bl_paths.json").read_text(encoding="utf-8")):
        ringe = []
        for teil in re.split(r"(?=M)", b["d"]):
            pts = [(float(x), float(y)) for x, y in re.findall(r"(-?[\d.]+),(-?[\d.]+)", teil)]
            if len(pts) >= 3:
                ringe.append(pts)
        out.append((b["n"], ringe))
    return out


def _px(lat, lon):
    """Gleiche Projektion wie auf der Seite."""
    k = math.cos(math.radians(51.2))
    return (lon - 5.5) * k * 100, (55.2 - lat) * 100


def _drin(x, y, ring):
    innen = False
    j = len(ring) - 1
    for i in range(len(ring)):
        xi, yi = ring[i]
        xj, yj = ring[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi) + xi:
            innen = not innen
        j = i
    return innen


def bundesland(lat, lon, flaechen):
    x, y = _px(lat, lon)
    for name, ringe in flaechen:
        if sum(_drin(x, y, r) for r in ringe) % 2:
            return name
    # Küste/Grenze: knapp daneben (bis ~2 km) noch dem nächsten Land zuordnen
    best = None
    for name, ringe in flaechen:
        for r in ringe:
            for px_, py_ in r[::3]:
                d = (px_ - x) ** 2 + (py_ - y) ** 2
                if best is None or d < best[0]:
                    best = (d, name)
    return best[1] if best and best[0] <= 2.0 ** 2 else None


# ---------------------------------------------------------------- Laden
def hole(url, versuche=3):
    for i in range(versuche):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "mos-verifikation/1.0"})
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.read()
        except Exception as e:  # noqa
            if getattr(e, "code", None) == 404:
                return None
            if i == versuche - 1:
                raise
            time.sleep(3)


def _zahl(s):
    s = s.strip()
    if not s or s.startswith("---"):
        return None
    try:
        return float(s.replace(",", "."))
    except ValueError:
        return None


def lies_poi(text):
    """[(datetime UTC, {spalte: wert})] neueste zuerst."""
    zeilen = text.splitlines()
    if len(zeilen) < 4:
        return []
    kopf = [k.strip() for k in zeilen[0].split(";")]
    out = []
    for z in zeilen[3:]:
        p = z.split(";")
        if len(p) < len(kopf):
            continue
        try:
            zeit = datetime.strptime(p[0] + " " + p[1], "%d.%m.%y %H:%M").replace(tzinfo=timezone.utc)
        except ValueError:
            continue
        out.append((zeit, {k: _zahl(v) for k, v in zip(kopf[2:], p[2:])}))
    return out


def stationen():
    """Alle MOSMIX-Stationen in Deutschland, die eine POI-Datei haben."""
    liste = hole(POI).decode("utf-8", "replace")
    vorhanden = {m.rstrip("_") for m in re.findall(r'href="([A-Z0-9_]+)-BEOB\.csv"', liste)}
    fl = _flaechen()
    out = []
    with open(BASIS / "daten" / "mosmix_stationen.csv", encoding="utf-8") as f:
        for r in csv.DictReader(f, delimiter=";"):
            if r["station"] not in vorhanden:
                continue
            lat, lon = float(r["lat"]), float(r["lon"])
            land = bundesland(lat, lon, fl)
            if land:
                out.append({"id": r["station"], "name": r["name"].title(), "land": land,
                            "lat": lat, "lon": lon, "hoehe": float(r["hoehe"])})
    return out


def _ascii(t):
    t = t.lower()
    for a, b in (("ä", "ae"), ("ö", "oe"), ("ü", "ue"), ("ß", "ss")):
        t = t.replace(a, b)
    return t


# Umlaut-Namen, die in keiner aktiven DWD-Klimastation vorkommen
NAMEN_EXTRA = {"Luedge": "Lügde", "Hoellgraben": "Höllgraben"}


def dwd_namen(st):
    """MOSMIX schreibt Namen in Großbuchstaben ohne Umlaute (BAD DUERKHEIM). Ersetzt sie durch den
    Namen der DWD-Klimastation am selben Ort (≤ 3 km, ≤ 100 m), wenn das erste Wort passt; sonst
    werden nur Wörter umgeschrieben, die es in den DWD-Stationsnamen mit Umlaut gibt (Kues und Uelzen bleiben)."""
    try:
        import verifiziere
        cdc = list(verifiziere.lade_cdc_stationen().values())
    except Exception as e:  # noqa
        print("DWD-Stationsnamen nicht verfügbar:", e)
        return
    woerter = {}
    for c in cdc:
        for w in re.findall(r"[^\W\d_]+", c["name"]):
            if re.search("[äöüßÄÖÜ]", w):
                woerter.setdefault(_ascii(w), w)
    erstes = lambda t: (re.findall(r"[a-z]+", _ascii(t)) or [""])[0]
    k = math.cos(math.radians(51))
    n_ort = n_wort = 0
    for s in st:
        best = None
        for c in cdc:
            if abs(c["lat"] - s["lat"]) > 0.05 or abs(c["lon"] - s["lon"]) > 0.08:
                continue
            d = 111.2 * math.hypot(c["lat"] - s["lat"], (c["lon"] - s["lon"]) * k)
            if d <= 3 and abs(c["hoehe"] - s["hoehe"]) <= 100 and erstes(c["name"]) == erstes(s["name"]) \
                    and (best is None or d < best[0]):
                best = (d, c["name"])
        if best:
            n_ort += best[1] != s["name"]
            s["name"] = best[1]
            continue
        neu = re.sub(r"[^\W\d_]+", lambda m: (lambda u: u[0].upper() + u[1:] if m.group(0)[0].isupper() else u)(
            woerter[m.group(0).lower()]) if m.group(0).lower() in woerter else m.group(0), s["name"])
        neu = NAMEN_EXTRA.get(neu, neu)
        n_wort += neu != s["name"]
        s["name"] = neu
    print(f"Stationsnamen: {n_ort} über die DWD-Station am selben Ort, {n_wort} über Umlaut-Wörter korrigiert")


def _datei(sid):
    # Kurze MOSMIX-Kennungen (z. B. A191) stehen mit Unterstrich auf 5 Zeichen aufgefüllt da
    return POI + sid.ljust(5, "_") + "-BEOB.csv"


# ---------------------------------------------------------------- Zwischenspeicher der Stundenwerte
def lade_speicher():
    try:
        with gzip.open(SPEICHER, "rt", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def schreibe_speicher(sp, jetzt):
    grenze = (jetzt - timedelta(days=4)).strftime("%Y%m%d%H")
    sp = {sid: {h: w for h, w in st.items() if h >= grenze} for sid, st in sp.items()}
    SPEICHER.parent.mkdir(parents=True, exist_ok=True)
    neu = json.dumps(sp, separators=(",", ":"), sort_keys=True)
    alt = None
    try:
        with gzip.open(SPEICHER, "rt", encoding="utf-8") as f:
            alt = f.read()
    except OSError:
        pass
    if neu != alt:
        with gzip.open(SPEICHER, "wt", encoding="utf-8") as f:
            f.write(neu)
    return sp


# ---------------------------------------------------------------- Klimamittel 1991–2020
def klima_hinweis(n, nah_km):
    """Kurzer Text fürs Mouseover, wenn das Klimamittel nicht aus der eigenen langen Reihe stammt (sonst None)."""
    if n is None:
        return None
    teile = []
    if nah_km is not None:
        teile.append(f"übernommen von {n.get('name') or 'Nachbarstation'} ({nah_km:.0f} km), höhenkorrigiert")
    if n.get("bezug") and not n.get("tag"):
        r = min(n.get("r", {}).values(), default=None)
        teile.append(f"geschätzt über {n.get('bezug_name') or n['bezug']} ({n.get('abstand', '?')} km"
                     + (f", r = {r:.2f}".replace(".", ",") if r is not None else "") + ")")
    return "Klimamittel " + "; ".join(teile) if teile else None


def klima(st, tage):
    """{"tage": [...], "tx"/"tn"/"tm": [[je Station] je Tag]} für die Stationsliste st (Dicts mit id, lat, lon, hoehe).

    Zuordnung zu den Klimastationen: über die Kennung (CDC) oder den Ort (≤ 3 km, ≤ 100 m Höhenunterschied);
    sonst die nächste Klimastation bis 20 km (≤ 300 m Höhenunterschied), umgerechnet mit 0,65 K je 100 m.
    """
    try:
        import klima_normale
        klima_normale.main()
        normale = klima_normale.lade()
    except Exception as e:  # noqa
        print("Klimamittel nicht verfügbar:", e)
        return None
    k = math.cos(math.radians(51))
    zu, n_ort, n_nah, cdc, hinweis = [], 0, 0, [], []
    for s in st:
        n, dh, nah_km = normale.get(s["id"]), 0.0, None
        cdc.append(s["id"] if n is not None else None)
        if n is None:
            nah = None
            for nid, c in normale.items():
                if abs(c["lat"] - s["lat"]) > 0.2 or abs(c["lon"] - s["lon"]) > 0.3:
                    continue
                d = 111.2 * math.hypot(c["lat"] - s["lat"], (c["lon"] - s["lon"]) * k)
                h = abs(c["hoehe"] - s["hoehe"])
                if d <= 20 and h <= 300:
                    # gleicher Ort zuerst, sonst nach Abstand plus Höhenunterschied (100 m zählen wie 5 km)
                    rang = (0 if d <= 3 and h <= 100 else 1, d + h / 20)
                    if nah is None or rang < nah[0]:
                        nah = (rang, nid, d)
            if nah:
                n = normale[nah[1]]
                if nah[0][0]:
                    dh = (n["hoehe"] - s["hoehe"]) * 0.0065   # tiefer gelegen = wärmer
                    nah_km = nah[2]
                    n_nah += 1
                else:
                    n_ort += 1
                    cdc[-1] = nah[1]   # Klimastation am selben Ort: ihre Tageswerte gehen in den 28-Tage-Verlauf
        zu.append((n, dh))
        hinweis.append(klima_hinweis(n, nah_km))
    aus = {"tage": [t.isoformat() for t in tage]}
    for g in ("tx", "tn", "tm"):
        aus[g] = [[(lambda v: None if v is None else round(v + dh, 1))(klima_normale.wert_n(n, g, t)) if n else None for n, dh in zu] for t in tage]
    aus["cdc"] = cdc
    aus["hinweis"] = hinweis
    n_id = sum(n is not None for n, _ in zu) - n_ort - n_nah
    print(f"Klimamittel: {n_id + n_ort + n_nah} von {len(st)} Stationen ({n_id} über die Kennung, {n_ort} am selben Ort, "
          f"{n_nah} über die nächste Klimastation mit Höhenkorrektur)")
    return aus


# ---------------------------------------------------------------- Abweichung vom Klimamittel, letzte 28 Tage
KL_RECENT = "https://opendata.dwd.de/climate_environment/CDC/observations_germany/climate/daily/kl/recent/"
VERLAUF = ZIEL / "cache" / "verlauf.json.gz"
VERLAUF_TAGE = 28
VERLAUF_STAND = 2   # erhöhen, wenn sich die Klimamittel ändern (Zwischenspeicher wird dann neu gerechnet)


def verlauf(cids, jetzt):
    """{"tage": [28 Daten bis gestern], "st": {cdc: {"tx"/"tn"/"tm": [Abweichung in K oder None]}}}.

    Quelle: DWD-Tageswerte KL (recent), Abweichung vom Klimamittel 1991–2020 derselben Station.
    Wird einmal je Tag neu geholt (sobald gestern in KL steht), sonst aus dem Zwischenspeicher.
    """
    import io
    import zipfile
    import klima_normale
    gestern = (jetzt.date() - timedelta(days=1)).isoformat()
    try:
        with gzip.open(VERLAUF, "rt", encoding="utf-8") as f:
            alt = json.load(f)
    except (OSError, ValueError):
        alt = None
    if alt and alt.get("stand") == VERLAUF_STAND and len(set(cids) - set(alt.get("gefragt", []))) <= 20 and (
            alt.get("letzter", "") >= gestern or jetzt.timestamp() - alt.get("geholt", 0) < 3 * 3600):
        return {"tage": alt["tage"], "st": {c: alt["st"][c] for c in cids if c in alt["st"]}}
    normale = klima_normale.lade()
    tage = [jetzt.date() - timedelta(days=i) for i in range(VERLAUF_TAGE, 0, -1)]
    ab = tage[0].strftime("%Y%m%d")

    def eins(cid):
        try:
            roh = hole(KL_RECENT + f"tageswerte_KL_{cid}_akt.zip")
        except Exception as e:  # noqa
            print("  KL", cid, e)
            return cid, None
        if not roh:
            return cid, None
        zf = zipfile.ZipFile(io.BytesIO(roh))
        name = [n for n in zf.namelist() if n.startswith("produkt_klima_tag")][0]
        kopf, w = None, {}
        for z in zf.read(name).decode("latin-1").splitlines():
            t = [x.strip() for x in z.split(";")]
            if kopf is None:
                kopf = t
                continue
            if len(t) < len(kopf) or t[1] < ab:
                continue
            d = dict(zip(kopf, t))
            w[t[1]] = {g: (None if d.get(sp) in (None, "", "-999") else float(d[sp]))
                       for g, sp in (("tx", "TXK"), ("tn", "TNK"), ("tm", "TMK"))}
        return cid, w

    with ThreadPoolExecutor(16) as ex:
        roh = dict(ex.map(eins, sorted(set(cids))))
    st = {}
    for cid, w in roh.items():
        if not w or cid not in normale:
            continue
        n = normale[cid]
        def abw(g, t):
            m, k = (w.get(t.strftime("%Y%m%d")) or {}).get(g), klima_normale.wert_n(n, g, t)
            return None if m is None or k is None else round(m - k, 1)
        st[cid] = {g: [abw(g, t) for t in tage] for g in ("tx", "tn", "tm")}
    letzter = max((t for t in tage if any(v["tm"][tage.index(t)] is not None for v in st.values())), default=tage[-1])
    aus = {"tage": [t.isoformat() for t in tage], "st": st}
    print(f"Verlauf Klimaabweichung: {len(st)} von {len(set(cids))} Stationen, letzter Tag {letzter}")
    VERLAUF.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(VERLAUF, "wt", encoding="utf-8") as f:
        json.dump({**aus, "stand": VERLAUF_STAND, "letzter": letzter.isoformat(), "gefragt": sorted(set(cids)), "geholt": jetzt.timestamp()}, f, separators=(",", ":"))
    return aus


def main(jetzt=None):
    jetzt = jetzt or datetime.now(timezone.utc)
    st = stationen()
    dwd_namen(st)
    print(f"Beobachtung: {len(st)} Stationen in Deutschland mit Stundenmeldung")

    def eins(s):
        try:
            roh = hole(_datei(s["id"]))
        except Exception as e:  # noqa
            print("  ", s["id"], e)
            return s["id"], []
        return s["id"], lies_poi(roh.decode("latin-1")) if roh else []

    with ThreadPoolExecutor(8) as ex:
        daten = dict(ex.map(eins, st))

    st = [s for s in st if daten.get(s["id"])]
    neueste = max((z[0][0] for z in daten.values() if z), default=None)
    if not neueste:
        print("Beobachtung: keine Meldungen")
        return 1
    termine = [neueste - timedelta(hours=h) for h in range(STUNDEN)]
    werte = {k: [[None] * len(st) for _ in termine] for k in AKTUELL}
    tpos = {t: i for i, t in enumerate(termine)}
    vortag = {k: [None] * len(st) for k in VORTAG}
    roh_vt = [{} for _ in st]           # je Station: {kürzel: (tag, wert)} aus der neuesten Meldung damit
    zaehler = {}
    for si, s in enumerate(st):
        for zeit, w in daten[s["id"]]:
            ti = tpos.get(zeit)
            if ti is not None:
                for k, spalte in AKTUELL.items():
                    v = w.get(spalte)
                    if v is not None:
                        werte[k][ti][si] = round(v, 1)
            for k, spalte in VORTAG.items():
                v = w.get(spalte)
                if v is not None and k not in roh_vt[si]:
                    tag = (zeit - timedelta(days=1)).date().isoformat()
                    roh_vt[si][k] = (tag, round(v, 1))
                    zaehler[tag] = zaehler.get(tag, 0) + 1
    # Vortag = das Datum, für das die meisten Stationen gemeldet haben; ältere Einzelwerte fallen weg
    vt = max(zaehler, key=zaehler.get) if zaehler else None
    for si, r in enumerate(roh_vt):
        for k, (tag, v) in r.items():
            if tag == vt:
                vortag[k][si] = v
    # Stundenwerte für die Zeiträume merken (auch was der letzte Lauf noch hatte, die POI-Datei reicht nur 25 h zurück)
    sp = lade_speicher()
    for s in st:
        ziel = sp.setdefault(s["id"], {})
        for zeit, w in daten[s["id"]]:
            reihe = [w.get(AKTUELL[k]) for k in MERKEN]
            if any(v is not None for v in reihe):
                ziel[zeit.strftime("%Y%m%d%H")] = reihe
    sp = schreibe_speicher(sp, jetzt)
    # Wolkenuntergrenze in m, Sicht in km, Schnee in cm: so lassen; Wetter (ww) als ganze Zahl
    for ti in range(len(termine)):
        werte["ww"][ti] = [None if v is None else int(v) for v in werte["ww"][ti]]
        werte["dd"][ti] = [None if v is None else int(v) for v in werte["dd"][ti]]
    aus = {
        "erstellt": jetzt.strftime("%Y-%m-%dT%H:%MZ"),
        "stationen": [[s["id"], s["name"], s["land"], round(s["lat"], 3), round(s["lon"], 3), s["hoehe"]] for s in st],
        "termine": [t.strftime("%Y-%m-%dT%H:%MZ") for t in termine],
        # Termine, an denen keine Station die Größe meldet (z. B. Tmax außerhalb 06/18 UTC), als null: spart gut die Hälfte
        "werte": {k: [r if any(v is not None for v in r) else None for r in w] for k, w in werte.items()},
        "vortag": {"datum": vt, "werte": vortag},
        # Höchst-/Tiefstwerte, Summen und Spitzen für 00–06, 06–18, 00–24 UTC (heute, gestern), aus den 10-min-Werten
        "zeitraeume": sammle_zehn.main(st, sp, jetzt),
    }
    tage = [jetzt.date() - timedelta(days=i) for i in range(3)]
    aus["klima"] = klima(st, tage)
    zst = aus["zeitraeume"]["stationen"]
    aus["zeitraeume"]["klima"] = klima([{"id": z[0], "lat": z[3], "lon": z[4], "hoehe": z[5]} for z in zst], tage)
    try:
        cids = [c for kl in (aus["klima"], aus["zeitraeume"]["klima"]) if kl for c in kl["cdc"] if c]
        aus["verlauf"] = verlauf(cids, jetzt)
    except Exception as e:  # noqa
        print("Verlauf Klimaabweichung fehlgeschlagen:", e)
    ZIEL.mkdir(parents=True, exist_ok=True)
    (ZIEL / "aktuell.json").write_text(json.dumps(aus, separators=(",", ":"), ensure_ascii=False), encoding="utf-8")
    n0 = sum(v is not None for v in werte["t"][0])
    print(f"Beobachtung: neuester Termin {aus['termine'][0]} ({n0} Stationen mit Temperatur), Vortag {vt}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
