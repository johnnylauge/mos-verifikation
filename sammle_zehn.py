"""Zeiträume für Register 1 (Beobachtung): Extreme und Summen aus den 10-Minuten-Werten des DWD.

Johnny: Höchst- und Tiefstwerte (und andere Größen) für 00–06 UTC, 06–18 UTC und den ganzen Tag,
heute und gestern, und das Ganze archivieren.

Quelle: CDC 10_minutes/*/now (frei, alle 10 Minuten neu, je Station eine Datei, nur der laufende Tag):
  extreme_temperature  TX_10, TN_10   (~465 Stationen)  -> Höchst- und Tiefstwert
  precipitation        RWS_10         (~1370 Stationen) -> Niederschlagssumme
  extreme_wind         FX_10 (m/s)    (~276 Stationen)  -> Spitzenböe (km/h)
  solar                SD_10 (h)      (~68 Stationen)   -> Sonnenstunden

Weil eine Datei nur den laufenden Tag enthält, werden die Werte stundenweise in einem Zwischenspeicher
(GitHub-Actions-Cache) gesammelt. Fehlt eine Stunde (z. B. zwischen dem letzten Lauf vor Mitternacht und
00 UTC), springt die Stundenmeldung (POI) der Station am selben Ort ein, und für 06–18 UTC gelten deren
echte 12-h-Extreme mit. Abgeschlossene Tage landen als kleine Datei in daten/beob/tage/JJJJ/.
"""
import gzip
import io
import json
import math
import re
import time
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASIS = Path(__file__).resolve().parent
ZIEL = BASIS / "daten" / "beob"
SPEICHER = ZIEL / "cache" / "zehn.json.gz"
ARCHIV = ZIEL / "tage"
CDC = "https://opendata.dwd.de/climate_environment/CDC/observations_germany/climate/10_minutes/"
LAENDER = {"Baden-Württemberg", "Bayern", "Berlin", "Brandenburg", "Bremen", "Hamburg", "Hessen",
           "Mecklenburg-Vorpommern", "Niedersachsen", "Nordrhein-Westfalen", "Rheinland-Pfalz", "Saarland",
           "Sachsen", "Sachsen-Anhalt", "Schleswig-Holstein", "Thüringen"}
# Ordner, Kürzel der Stationsliste, Spalten -> (Größe, Umrechnung)
QUELLEN = {
    "extreme_temperature": ("tx", {"TX_10": ("tx", 1.0), "TN_10": ("tn", 1.0)}),
    "precipitation": ("rr", {"RWS_10": ("rr", 1.0)}),
    "extreme_wind": ("fx", {"FX_10": ("fx", 3.6)}),
    "solar": ("sd", {"SD_10": ("sd", 1.0)}),
}
GROESSEN = ("tx", "tn", "rr", "fx", "sd")
FENSTER = [("00-06", 0, 6), ("06-18", 6, 18), ("00-24", 0, 24)]
EINHEITEN = {"tx": "°C", "tn": "°C", "rr": "mm", "fx": "km/h", "sd": "h"}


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


# ---------------------------------------------------------------- Stationen
def lies_beschreibung(text, ab):
    """{cdc_id: {...}} aus zehn_now_*_Beschreibung_Stationen.txt; nur deutsche Länder, nur noch aktive."""
    out = {}
    for z in text.splitlines()[2:]:
        p = z.split()
        if len(p) < 9 or not p[0].isdigit() or p[2] < ab:
            continue
        land = p[-2]
        if land not in LAENDER:
            continue
        out[p[0].zfill(5)] = {"name": " ".join(p[6:-2]), "land": land, "hoehe": float(p[3]),
                              "lat": float(p[4]), "lon": float(p[5])}
    return out


def _text(roh):
    try:
        return roh.decode("utf-8")
    except UnicodeDecodeError:
        return roh.decode("latin-1")


# ---------------------------------------------------------------- 10-Minuten-Dateien
def lies_zehn(roh, spalten):
    """{größe: {JJJJMMTTHH: [wert, anzahl]}} je Stunde (Intervall (HH-1, HH]) aus einer now-Datei."""
    zf = zipfile.ZipFile(io.BytesIO(roh))
    namen = [n for n in zf.namelist() if n.lower().startswith("produkt")]
    if not namen:
        return {}
    zeilen = zf.read(namen[0]).decode("latin-1").splitlines()
    kopf = [k.strip() for k in zeilen[0].split(";")]
    i_t = kopf.index("MESS_DATUM")
    idx = {sp: kopf.index(sp) for sp in spalten if sp in kopf}
    out = {}
    for z in zeilen[1:]:
        p = [x.strip() for x in z.split(";")]
        if len(p) < len(kopf):
            continue
        md = p[i_t]
        if len(md) < 12:
            continue
        # Zeitstempel = Ende des 10-min-Intervalls; xx:00 gehört zur Stunde davor
        st = datetime.strptime(md[:12], "%Y%m%d%H%M")
        stunde = (st if st.minute == 0 else st.replace(minute=0) + timedelta(hours=1)).strftime("%Y%m%d%H")
        for sp, i in idx.items():
            try:
                v = float(p[i])
            except ValueError:
                continue
            if v <= -998:
                continue
            g, f = spalten[sp]
            v *= f
            alt = out.setdefault(g, {}).get(stunde)
            if alt is None:
                out[g][stunde] = [v, 1]
            else:
                alt[0] = max(alt[0], v) if g in ("tx", "fx") else min(alt[0], v) if g == "tn" else alt[0] + v
                alt[1] += 1
    return out


def lade_zehn(jetzt):
    """({größe: {cdc_id: {stunde: [wert, anzahl]}}}, {cdc_id: stationsdaten})."""
    ab = (jetzt - timedelta(days=3)).strftime("%Y%m%d")
    stationen, auftraege = {}, []
    for ordner, (kurz, spalten) in QUELLEN.items():
        url = f"{CDC}{ordner}/now/"
        liste = hole(url)
        if not liste:
            continue
        liste = _text(liste)
        beschr = re.search(r'href="(zehn_now_[a-z]+_Beschreibung_Stationen\.txt)"', liste)
        st = lies_beschreibung(_text(hole(url + beschr.group(1))), ab) if beschr else {}
        for name in re.findall(r'href="([^"]+_now\.zip)"', liste):
            sid = re.search(r"_(\d{5})_now\.zip$", name)
            if sid and sid.group(1) in st:
                stationen.setdefault(sid.group(1), st[sid.group(1)])
                auftraege.append((url + name, sid.group(1), spalten))

    def eins(a):
        url, sid, spalten = a
        try:
            roh = hole(url)
            return sid, lies_zehn(roh, spalten) if roh else {}
        except Exception:  # noqa
            return sid, {}

    neu = {}
    with ThreadPoolExecutor(16) as ex:
        for sid, erg in ex.map(eins, auftraege):
            for g, stunden in erg.items():
                neu.setdefault(g, {}).setdefault(sid, {}).update(stunden)
    n = {g: len(v) for g, v in neu.items()}
    print(f"10-Minuten-Werte: {len(auftraege)} Dateien, Stationen je Größe {n}")
    return neu, stationen


def lade_speicher():
    try:
        with gzip.open(SPEICHER, "rt", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def mische(sp, neu, jetzt):
    """Neue Stunden übernehmen, wenn sie mindestens so viele 10-min-Werte haben; älter als 4 Tage weg."""
    grenze = (jetzt - timedelta(days=4)).strftime("%Y%m%d%H")
    for g, stationen in neu.items():
        for sid, stunden in stationen.items():
            ziel = sp.setdefault(g, {}).setdefault(sid, {})
            for h, w in stunden.items():
                if h not in ziel or w[1] >= ziel[h][1]:
                    ziel[h] = [round(w[0], 2), w[1]]
    sp = {g: {sid: {h: w for h, w in st.items() if h >= grenze} for sid, st in s.items()} for g, s in sp.items()}
    SPEICHER.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(SPEICHER, "wt", encoding="utf-8") as f:
        json.dump(sp, f, separators=(",", ":"), sort_keys=True)
    return sp


# ---------------------------------------------------------------- Zeiträume
def partner(stationen, poi):
    """cdc_id -> POI-Kennung derselben Station (≤ 3 km, ≤ 100 m Höhenunterschied)."""
    out = {}
    for cid, c in stationen.items():
        best = None
        for p in poi:
            if abs(p["lat"] - c["lat"]) > 0.05 or abs(p["lon"] - c["lon"]) > 0.08:
                continue
            d = 111.2 * math.hypot(p["lat"] - c["lat"], (p["lon"] - c["lon"]) * math.cos(math.radians(c["lat"])))
            if d <= 3 and abs(p["hoehe"] - c["hoehe"]) <= 100 and (best is None or d < best[0]):
                best = (d, p["id"])
        if best:
            out[cid] = best[1]
    return out


def zeitraum(sp, cid, poi_std, tag, a, b, jetzt, mit_anteil=False):
    """{größe: wert} für eine Station, tag von a bis b UTC (laufend: bis jetzt).

    poi_std: Stundenwerte der Stundenmeldung derselben Station (sammle_beob.MERKEN) oder {}.
    """
    t0 = datetime(tag.year, tag.month, tag.day, tzinfo=timezone.utc)
    vergangen = int((jetzt - t0).total_seconds() // 600) - 3   # 10-min-Intervalle, die schon da sein können
    soll = min(b * 6, vergangen) - a * 6
    if soll <= 0:
        return ({}, {}) if mit_anteil else {}
    letzte = min(b, a + math.ceil(soll / 6))
    stunden = [(t0 + timedelta(hours=h)).strftime("%Y%m%d%H") for h in range(a + 1, letzte + 1)]
    from sammle_beob import MERKEN

    def poi(h, k):
        x = poi_std.get(h)
        return None if x is None else x[MERKEN.index(k)]

    out, anteil = {}, {}
    for g in GROESSEN:
        reihe = (sp.get(g) or {}).get(cid, {})
        werte, n, n10 = [], 0, 0
        for h in stunden:
            w = reihe.get(h)
            if w and w[1] >= 5:
                werte.append(w[0]); n += w[1]; n10 += w[1]
                continue
            # Ersatz aus der Stundenmeldung, falls die 10-min-Werte dieser Stunde fehlen
            k = {"tx": "t", "tn": "t", "rr": "rr1", "fx": "fx1", "sd": "sd1"}[g]
            v = poi(h, k)
            if v is not None:
                werte.append(v / 60 if g == "sd" else v); n += 6
            elif w:
                werte.append(w[0]); n += w[1]; n10 += w[1]
        if not werte or n < 0.75 * soll:
            continue
        if g == "tx":
            v = max(werte)
        elif g == "tn":
            v = min(werte)
        elif g == "fx":
            v = max(werte)
        else:
            v = sum(werte)
        # echte 12-h-Extreme der Stundenmeldung (06–18 UTC, gemeldet um 18 UTC)
        h18 = (t0 + timedelta(hours=18)).strftime("%Y%m%d%H")
        if a <= 6 and letzte >= 18 and g in ("tx", "tn"):
            x = poi(h18, "tx12" if g == "tx" else "tn12")
            if x is not None:
                v = max(v, x) if g == "tx" else min(v, x)
        out[g] = round(v) if g == "fx" else round(v, 1)
        anteil[g] = n10 / soll
    if mit_anteil:
        return out, anteil
    return out


def berechne(sp, stationen, partner_, poi_sp, jetzt, tage):
    """{(tag, fenster): {cdc_id: {größe: wert}}}"""
    out = {}
    for tag in tage:
        for name, a, b in FENSTER:
            erg = {}
            for cid in stationen:
                z, anteil = zeitraum(sp, cid, poi_sp.get(partner_.get(cid), {}), tag, a, b, jetzt, mit_anteil=True)
                if z:
                    erg[cid] = (z, anteil)
            if erg:
                out[(tag, name)] = erg
    return out


def archiviere(erg, stationen, jetzt):
    """Abgeschlossene Tage (ab 07 UTC des Folgetags) als daten/beob/tage/JJJJ/JJJJ-MM-TT.json.gz (~15 kB).

    Neu geschrieben wird nur, wenn mehr Werte dazukommen als schon in der Datei stehen.
    """
    for tag in sorted({t for t, _ in erg}):
        if jetzt < datetime(tag.year, tag.month, tag.day, 7, tzinfo=timezone.utc) + timedelta(days=1):
            continue
        inhalt = {}
        for (t, fenster), werte in erg.items():
            if t == tag:
                # ins Archiv nur, was überwiegend aus 10-min-Werten stammt (nicht nur aus dem Stundenersatz)
                for cid, (w, anteil) in werte.items():
                    w = {g: v for g, v in w.items() if anteil.get(g, 0) >= 0.5}
                    if w:
                        inhalt.setdefault(cid, {})[fenster] = w
        if len(inhalt) < 50:   # Anfang der Sammlung oder Ausfall: so ein Tag lohnt keine Datei
            continue
        pfad = ARCHIV / str(tag.year) / f"{tag.isoformat()}.json.gz"
        zahl = lambda d: sum(len(w) for f in d.values() for w in f.values())  # noqa: E731
        if pfad.exists():
            try:
                with gzip.open(pfad, "rt", encoding="utf-8") as f:
                    if zahl(inhalt) <= zahl(json.load(f).get("stationen", {})):
                        continue
            except (OSError, ValueError):
                pass
        meta = {cid: [s["name"], s["land"], s["lat"], s["lon"], s["hoehe"]] for cid, s in stationen.items() if cid in inhalt}
        pfad.parent.mkdir(parents=True, exist_ok=True)
        # mtime=0: gleiche Daten ergeben dieselbe Datei, sonst sähe git jedes Mal eine Änderung
        with open(pfad, "wb") as roh, gzip.GzipFile(fileobj=roh, mode="wb", mtime=0) as f:
            f.write(json.dumps({"tag": tag.isoformat(), "einheiten": EINHEITEN, "meta": meta, "stationen": inhalt},
                               separators=(",", ":"), ensure_ascii=False, sort_keys=True).encode("utf-8"))
        print(f"Zeiträume: Archiv {pfad.name} ({len(inhalt)} Stationen)")


def main(poi, poi_sp, jetzt):
    """poi: Stationen der Stundenmeldung (sammle_beob.stationen), poi_sp: deren Stundenwerte.

    Rückgabe für beob.json: {"stationen": [...], "liste": [{tag, fenster, laufend, werte}]}
    """
    try:
        neu, stationen = lade_zehn(jetzt)
    except Exception as e:  # noqa
        print("10-Minuten-Werte nicht verfügbar:", e)
        neu, stationen = {}, {}
    sp = mische(lade_speicher(), neu, jetzt)
    # Stationen, die nur noch im Zwischenspeicher stehen, kennen wir nicht mehr: nur die aktuelle Liste zählt
    partner_ = partner(stationen, poi)
    heute = jetzt.date()
    erg = berechne(sp, stationen, partner_, poi_sp, jetzt, [heute - timedelta(days=i) for i in range(3)])
    archiviere(erg, stationen, jetzt)
    ids = sorted({cid for werte in erg.values() for cid in werte})
    pos = {cid: i for i, cid in enumerate(ids)}
    liste = []
    for tag in (heute, heute - timedelta(days=1)):
        for name, a, b in FENSTER:
            if tag != heute and name != "00-24":   # Johnny: für vergangene Tage reichen die Tageswerte
                continue
            werte = erg.get((tag, name))
            if not werte:
                continue
            spalten = {g: [None] * len(ids) for g in GROESSEN}
            for cid, (w, _) in werte.items():
                for g, v in w.items():
                    spalten[g][pos[cid]] = v
            ende = datetime(tag.year, tag.month, tag.day, tzinfo=timezone.utc) + timedelta(hours=b)
            liste.append({"tag": tag.isoformat(), "fenster": name, "laufend": jetzt < ende,
                          "werte": {g: v for g, v in spalten.items() if any(x is not None for x in v)}})
    st = [[cid, stationen[cid]["name"], stationen[cid]["land"], round(stationen[cid]["lat"], 3),
           round(stationen[cid]["lon"], 3), stationen[cid]["hoehe"]] for cid in ids]
    print(f"Zeiträume: {len(ids)} Stationen, {len(liste)} Zeiträume")
    return {"stationen": st, "liste": liste}
