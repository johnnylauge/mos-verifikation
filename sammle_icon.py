"""
Sammelt ICON-D2 und ICON-EU (DWD Open Data) an den DWD-Klimastationen.

Der DWD hält die Modellläufe nur etwa 24 Stunden vor, deshalb muss dieses
Skript täglich laufen. Gespeichert wird je Modell und Lauf eine kleine Datei
mit Stundenwerten an den Stationen (nächster Gitterpunkt des Ikosaeder-Gitters).

Benötigt: numpy, eccodes  (pip install numpy eccodes)
Aufruf:  python sammle_icon.py
"""
import csv
import gzip
import os
import re
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import eccodes

BASIS = Path(__file__).resolve().parent
DATEN = BASIS / "daten"
URL = "https://opendata.dwd.de/weather/nwp/v1/m/{modell}/p/{param}/r/{lauf}/s/PT{step:03d}H00M.grib2"
LISTE = "https://opendata.dwd.de/weather/nwp/v1/m/{modell}/p/{param}/r/"
KL_STATIONEN = ("https://opendata.dwd.de/climate_environment/CDC/observations_germany/"
                "climate/daily/kl/recent/KL_Tageswerte_Beschreibung_Stationen.txt")

MODELLE = os.environ.get("ICON_MODELLE", "icon-d2,icon-eu").split(",")
# Annahme: der 06-UTC-Lauf des Vortags wird für den Folgetag verifiziert
LAUF_STUNDE = os.environ.get("ICON_LAUF_STUNDE", "06")

# Benötigte Vorhersageschritte (Stunden nach Laufbeginn 06 UTC des Vortags).
# Tag D beginnt bei Schritt 18.
SCHRITTE = {
    "T_2M": range(19, 43),      # Stundenwerte 01–24 UTC (Tagesmittel)
    "TMAX_2M": range(25, 37),   # Stundenmaxima 06–18 UTC
    "TMIN_2M": range(13, 25),   # Stundenminima 18–06 UTC
    # Summe seit Laufbeginn -> Differenz 00–00 UTC (bis 20.12.2026: 06–06); seit 19.12. stündlich 18–48
    # für die stündliche Verifikation des Niederschlagsablaufs (Johnny)
    "TOT_PREC": list(range(18, 49)),
    "VMAX_10M": range(19, 43),  # Stundenböen 01–24 UTC
    # Bedeckungsgrad gesamt, tief, mittel, hoch (%), dreistündlich: Nacht 21–06, Tag 09–18 UTC
    "CLCT": [15, 18, 21, 24, 27, 30, 33, 36],
    "CLCL": [15, 18, 21, 24, 27, 30, 33, 36],
    "CLCM": [15, 18, 21, 24, 27, 30, 33, 36],
    "CLCH": [15, 18, 21, 24, 27, 30, 33, 36],
}


def eu_schritte(a, b):
    """ICON-EU: bis +78 h stündlich, danach dreistündlich."""
    return [s for s in range(a, b + 1) if s <= 78 or s % 3 == 0]


# ICON-EU zusätzlich Tag 2 und Tag 3 (für Lauge-MOS bis 72 h). ICON-D2 reicht nur 48 h.
SCHRITTE_EU = {p: sorted({s + 24 * k for s in schritte for k in range(3)}) for p, schritte in SCHRITTE.items()}
SCHRITTE_EU = {p: [s for s in v if s in set(eu_schritte(0, 96))] for p, v in SCHRITTE_EU.items()}
SCHRITTE_EU["TMAX_2M"] = sorted(set(SCHRITTE_EU["TMAX_2M"]) | {81, 84})
SCHRITTE_EU["T_2M"] = sorted(set(SCHRITTE_EU["T_2M"]) | {81, 84, 87, 90})
SCHRITTE_EU["VMAX_10M"] = sorted(set(SCHRITTE_EU["VMAX_10M"]) | {81, 84, 87, 90})
# ICON-EU: Niederschlag weiter nur für die Tagessummen (stündlich nur ICON-D2)
SCHRITTE_EU["TOT_PREC"] = [s + 24 * k for s in (18, 24, 42, 48) for k in range(3) if s + 24 * k <= 96]


def schritte(modell):
    return SCHRITTE_EU if modell == "icon-eu" else SCHRITTE


def hole(url, versuche=3):
    for i in range(versuche):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "mos-verifikation/1.0"})
            with urllib.request.urlopen(req, timeout=120) as r:
                return r.read()
        except Exception as e:  # noqa
            if getattr(e, "code", None) == 404:
                return None
            if i == versuche - 1:
                raise
            time.sleep(5)


def grib_werte(daten):
    """Liest die erste GRIB-Nachricht und gibt (Werte, Schritt-Info) zurück."""
    g = eccodes.codes_new_from_message(daten)
    try:
        werte = eccodes.codes_get_values(g)
        info = eccodes.codes_get(g, "stepRange")
        fehl = eccodes.codes_get(g, "missingValue") if eccodes.codes_get(g, "bitmapPresent") else None
    finally:
        eccodes.codes_release(g)
    werte = np.asarray(werte, dtype=float)
    if fehl is not None:
        werte[werte == fehl] = np.nan
    return werte, info


def aktiv_grenze(text, tage):
    """Stichtag JJJJMMTT für "Station liefert noch" (bis_datum der DWD-Stationsliste ab diesem Tag).
    Normal: heute minus `tage`. Schreibt der DWD die Enddaten nicht fort (Feiertage 28.12.: nur noch 64 von
    ~470 Stationen), fällt sonst fast alles heraus: Bleiben dabei weniger als 80 % der Stationen, die in den
    letzten 60 Tagen noch geliefert haben, gilt heute minus 60 Tage."""
    from datetime import date as _d, timedelta as _td
    enden = [p[2] for z in text.splitlines()[2:] if len(p := z.split()) >= 9 and p[0].isdigit()]
    eng = (_d.today() - _td(days=tage)).strftime("%Y%m%d")
    weit = (_d.today() - _td(days=max(60, tage))).strftime("%Y%m%d")
    n_eng, n_weit = sum(e >= eng for e in enden), sum(e >= weit for e in enden)
    if n_weit and n_eng < 0.8 * n_weit:
        print(f"Stationsliste: nur {n_eng} von {n_weit} Stationen mit Enddatum ab {eng}, nehme ab {weit}")
        return weit
    return eng


def stationen():
    roh = hole(KL_STATIONEN)
    try:
        text = roh.decode("utf-8")
    except UnicodeDecodeError:
        text = roh.decode("latin-1")
    grenze = aktiv_grenze(text, 30)   # robust gegen nicht fortgeschriebene Enddaten (28.12.)
    st = []
    for zeile in text.splitlines()[2:]:
        p = zeile.split()
        if len(p) >= 9 and p[0].isdigit() and p[2] >= grenze:
            st.append((p[0].zfill(5), float(p[4]), float(p[5]), float(p[3])))
    return st


def naechste_zellen(clat, clon, st):
    if np.nanmax(np.abs(clat)) < 3.2:  # Bogenmaß
        clat, clon = np.degrees(clat), np.degrees(clon)
    la, lo = np.radians(clat), np.radians(clon)
    xyz = np.stack([np.cos(la) * np.cos(lo), np.cos(la) * np.sin(lo), np.sin(la)], axis=1)
    # nur Zellen im Umkreis von Deutschland betrachten
    maske = (clat > 46) & (clat < 56.5) & (clon > 4.5) & (clon < 16.5)
    idx_box = np.where(maske)[0]
    xyz_box = xyz[idx_box]
    ergebnis = []
    for sid, lat, lon, h in st:
        a, b = np.radians(lat), np.radians(lon)
        v = np.array([np.cos(a) * np.cos(b), np.cos(a) * np.sin(b), np.sin(a)])
        j = int(np.argmax(xyz_box @ v))
        d_km = 6371.0 * np.arccos(min(1.0, float(xyz_box[j] @ v)))
        ergebnis.append((sid, int(idx_box[j]), d_km, h))
    return ergebnis


def neueste_laeufe(modell):
    html = hole(LISTE.format(modell=modell, param="T_2M")).decode("utf-8", "replace")
    laeufe = sorted(set(re.findall(r'href="(\d{4}-\d\d-\d\dT\d\d%3A00)/"', html)))
    return [l for l in laeufe if l[11:13] == LAUF_STUNDE]


def sammle(modell, lauf, st):
    lauf_dt = datetime.strptime(lauf.replace("%3A", ":"), "%Y-%m-%dT%H:%M")
    name = lauf_dt.strftime("%Y%m%d%H")
    ziel = DATEN / modell / f"{modell.upper()}_{name}.csv.gz"
    if ziel.exists():
        print(f"{modell} {name}: schon gespeichert")
        return
    t0 = time.time()
    clat, _ = grib_werte(hole(URL.format(modell=modell, param="CLAT", lauf=lauf, step=0)))
    clon, _ = grib_werte(hole(URL.format(modell=modell, param="CLON", lauf=lauf, step=0)))
    hsurf, _ = grib_werte(hole(URL.format(modell=modell, param="HSURF", lauf=lauf, step=0)))
    punkte = naechste_zellen(clat, clon, st)
    zellen = np.array([p[1] for p in punkte])

    auftraege = [(p, s) for p, ss in schritte(modell).items() for s in ss]

    def lade(auftrag):
        p, s = auftrag
        roh = hole(URL.format(modell=modell, param=p, lauf=lauf, step=s))
        if roh is None:
            return p, s, None, None
        w, info = grib_werte(roh)
        return p, s, w[zellen], info

    werte = {}
    infos = {}
    with ThreadPoolExecutor(max_workers=6) as ex:
        for p, s, w, info in ex.map(lade, auftraege):
            if w is not None:
                werte[(p, s)] = w
                infos.setdefault(p, info)
    # Wolken sind Zusatz: fehlen sie (z. B. Feld nicht angeboten), wird der Lauf trotzdem gespeichert
    fehlend = sum(1 for a in auftraege if a not in werte and not a[0].startswith("CLC"))
    print(f"{modell} {name}: {len(werte)} Felder geladen, {fehlend} fehlen; stepRange-Beispiele {infos}")
    if not werte:
        return
    alter_h = (datetime.now(timezone.utc).replace(tzinfo=None) - lauf_dt).total_seconds() / 3600
    if fehlend and alter_h < 10:
        print(f"{modell} {name}: Lauf noch unvollständig, später erneut versuchen")
        return

    (DATEN / modell).mkdir(parents=True, exist_ok=True)
    params = list(schritte(modell))
    alle_schritte = sorted({s for _, s in werte})
    with gzip.open(ziel, "wt", newline="", encoding="utf-8") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(["station", "zeit"] + params)
        for i, (sid, _, _, _) in enumerate(punkte):
            for s in alle_schritte:
                zeit = (lauf_dt + timedelta(hours=s)).strftime("%Y-%m-%dT%H:%M")
                reihe = []
                for p in params:
                    v = werte.get((p, s))
                    reihe.append("" if v is None or np.isnan(v[i]) else f"{v[i]:.2f}")
                w.writerow([sid, zeit] + reihe)
    with open(DATEN / modell / "punkte.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(["station", "zelle", "abstand_km", "hoehe_station", "hoehe_modell"])
        for sid, z, d, h in punkte:
            w.writerow([sid, z, f"{d:.2f}", h, f"{hsurf[z]:.1f}"])
    print(f"{modell} {name}: {len(punkte)} Stationen -> {ziel.name} ({time.time() - t0:.0f} s)")


# ---------------------------------------------------------------- ICON-D2 stündlich für die Vorhersage
# Johnny 19.12.: Wetterablauf stündlich aus den Lokalmodellen. Neuester ICON-D2-Lauf (00/06/12/18 UTC),
# +1 bis +48 h an den Klimastationen -> daten/stunden/icon_rr/prognose.json.gz:
#   rr  Niederschlag der Stunde (mm, aus TOT_PREC), fx Böe der Stunde (VMAX_10M, m/s),
#   ff/dd Wind 10 m (aus U_10M/V_10M, m/s und Grad woher), td Taupunkt (°C), ww Wetterschlüssel (Niederschlagsart)
PROGNOSE_RR = DATEN / "stunden" / "icon_rr" / "prognose.json.gz"
PROGNOSE_PARAM = ["TOT_PREC", "VMAX_10M", "U_10M", "V_10M", "TD_2M", "WW"]


def prognose_rr(st, modell="icon-d2", bis=48):
    import json
    import math
    html = hole(LISTE.format(modell=modell, param="TOT_PREC")).decode("utf-8", "replace")
    laeufe = sorted(l for l in set(re.findall(r'href="(\d{4}-\d\d-\d\dT\d\d%3A00)/"', html)) if int(l[11:13]) % 6 == 0)
    alt = None
    if PROGNOSE_RR.exists():
        with gzip.open(PROGNOSE_RR, "rt", encoding="utf-8") as f:
            d = json.load(f)
            alt = d.get("lauf") if "td" in d else None   # ältere Datei nur mit Niederschlag: neu holen
    for lauf in reversed(laeufe[-2:]):
        name = lauf.replace("%3A00", "")
        if alt and name <= alt:
            print(f"ICON-D2 stündlich: Lauf {name} schon da")
            return
        if any(hole(URL.format(modell=modell, param=p, lauf=lauf, step=bis)) is None for p in ("TOT_PREC", "WW")):
            continue  # Lauf noch unvollständig, den davor nehmen
        lauf_dt = datetime.strptime(name, "%Y-%m-%dT%H")
        clat, _ = grib_werte(hole(URL.format(modell=modell, param="CLAT", lauf=lauf, step=0)))
        clon, _ = grib_werte(hole(URL.format(modell=modell, param="CLON", lauf=lauf, step=0)))
        punkte = naechste_zellen(clat, clon, st)
        zellen = np.array([p[1] for p in punkte])

        def lade(auftrag):
            p, s = auftrag
            roh = hole(URL.format(modell=modell, param=p, lauf=lauf, step=s))
            return auftrag, (None if roh is None else grib_werte(roh)[0][zellen])

        auftraege = [("TOT_PREC", 0)] + [(p, s) for p in PROGNOSE_PARAM for s in range(1, bis + 1)]
        t0 = time.time()
        with ThreadPoolExecutor(max_workers=8) as ex:
            w = dict(ex.map(lade, auftraege))
        if any(w.get(("TOT_PREC", s)) is None for s in range(1, bis + 1)):
            print(f"ICON-D2 stündlich: Lauf {name} lückenhaft")
            continue
        aus = {k: {} for k in ("rr", "fx", "ff", "dd", "td", "ww")}

        def wert(p, s, i, nach=None):
            a = w.get((p, s))
            if a is None or np.isnan(a[i]):
                return None
            return float(a[i]) if nach is None else nach(float(a[i]))

        for i, (sid, _, _, _) in enumerate(punkte):
            vorher = wert("TOT_PREC", 0, i) or 0.0
            reihen = {k: [] for k in aus}
            for s in range(1, bis + 1):
                v = wert("TOT_PREC", s, i)
                reihen["rr"].append(None if v is None else round(max(0.0, v - vorher), 2))
                vorher = v if v is not None else vorher
                reihen["fx"].append(wert("VMAX_10M", s, i, lambda x: round(x, 1)))
                u, vv = wert("U_10M", s, i), wert("V_10M", s, i)
                if u is None or vv is None:
                    reihen["ff"].append(None)
                    reihen["dd"].append(None)
                else:
                    reihen["ff"].append(round(math.hypot(u, vv), 1))
                    reihen["dd"].append(round(math.degrees(math.atan2(-u, -vv)) % 360))
                reihen["td"].append(wert("TD_2M", s, i, lambda x: round(x - 273.15, 1)))
                reihen["ww"].append(wert("WW", s, i, lambda x: int(round(x))))
            for k in aus:
                aus[k][sid] = reihen[k]
        zeiten = [(lauf_dt + timedelta(hours=s)).strftime("%Y-%m-%dT%H") for s in range(1, bis + 1)]
        PROGNOSE_RR.parent.mkdir(parents=True, exist_ok=True)
        with gzip.open(PROGNOSE_RR, "wt", encoding="utf-8") as f:
            json.dump({"lauf": name, "modell": "ICON-D2", "zeiten": zeiten, **aus}, f, separators=(",", ":"))
        print(f"ICON-D2 stündlich: Lauf {name}, {len(punkte)} Stationen, {bis} Stunden, "
              f"{sum(1 for x in w.values() if x is not None)} Felder ({time.time() - t0:.0f} s)")
        return


def main():
    st = stationen()
    print(len(st), "aktive Klimastationen")
    try:
        prognose_rr(st)
    except Exception as e:  # noqa
        print("ICON-D2 stündlich fehlgeschlagen:", e)
    for modell in MODELLE:
        try:
            laeufe = neueste_laeufe(modell)
        except Exception as e:  # noqa
            print(modell, "Liste nicht ladbar:", e)
            continue
        if not laeufe:
            print(modell, f": kein {LAUF_STUNDE}-UTC-Lauf verfügbar")
        for lauf in laeufe:
            try:
                sammle(modell, lauf, st)
            except Exception as e:  # noqa
                print(modell, lauf, "Fehler:", e)
    return 0


if __name__ == "__main__":
    sys.exit(main())
