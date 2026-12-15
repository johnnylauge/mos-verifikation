"""Klimamittel 1991–2020 je DWD-Station für Tmax, Tmin und Tagesmittel, als glatter Jahresgang.

Johnny: bei der Temperatur einen Vergleich zum Klimamittel 1991–2020 ziehen (Zahlen und Punkte).

Der DWD bietet unter multi_annual/mean_91-20 nur Monatsmittel der Tagesmitteltemperatur, keine Mittel
für Höchst- und Tiefstwert. Deshalb hier selbst aus den historischen Tageswerten (CDC daily/kl/historical,
TXK, TNK, TMK) gerechnet: je Station und Größe eine Ausgleichskurve mit 3 Harmonischen über alle Tage
1991–2020 (so gibt es für jeden Kalendertag einen glatten Wert statt Monatsstufen). Eine Station
zählt, wenn mindestens 20 Jahre Werte da sind.

Ablage: daten/klima/normale_1991-2020.json  {cdc_id: {"lat","lon","hoehe","tx":[7 Koeff.],"tn":[...],"tm":[...]}}
Läuft nur, wenn die Datei fehlt (einmalig gut 5 Minuten, ~380 MB Download).
"""
import io
import json
import math
import re
import time
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

import numpy as np

BASIS = Path(__file__).resolve().parent
ZIEL = BASIS / "daten" / "klima" / "normale_1991-2020.json"
KL = "https://opendata.dwd.de/climate_environment/CDC/observations_germany/climate/daily/kl/historical/"
GROESSEN = {"tx": "TXK", "tn": "TNK", "tm": "TMK"}
HARMONISCHE = 3
MIN_TAGE = 20 * 365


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


def basis(doy):
    """Designmatrix für den Jahresgang (Tag des Jahres 1–366)."""
    w = 2 * math.pi * (np.asarray(doy, dtype=float) - 1) / 365.25
    spalten = [np.ones_like(w)]
    for k in range(1, HARMONISCHE + 1):
        spalten += [np.cos(k * w), np.sin(k * w)]
    return np.stack(spalten, axis=-1)


def wert(koeff, tag):
    """Klimamittel für ein Datum aus den Koeffizienten (so rechnet auch sammle_beob.py)."""
    return float(basis([tag.timetuple().tm_yday])[0] @ np.asarray(koeff))


def station(name):
    roh = hole(KL + name)
    if not roh:
        return None
    zf = zipfile.ZipFile(io.BytesIO(roh))
    prod = [n for n in zf.namelist() if n.lower().startswith("produkt")]
    if not prod:
        return None
    zeilen = zf.read(prod[0]).decode("latin-1").splitlines()
    kopf = [k.strip() for k in zeilen[0].split(";")]
    i_d = kopf.index("MESS_DATUM")
    idx = {g: kopf.index(sp) for g, sp in GROESSEN.items() if sp in kopf}
    doy, werte = [], {g: [] for g in idx}
    for z in zeilen[1:]:
        p = z.split(";")
        d = p[i_d].strip()
        if not ("19910101" <= d <= "20201231"):
            continue
        tag = date(int(d[:4]), int(d[4:6]), int(d[6:8]))
        doy.append(tag.timetuple().tm_yday)
        for g, i in idx.items():
            try:
                v = float(p[i])
            except ValueError:
                v = -999
            werte[g].append(v if v > -998 else np.nan)
    if not doy:
        return None
    X = basis(doy)
    out = {}
    for g, v in werte.items():
        y = np.asarray(v)
        ok = ~np.isnan(y)
        if ok.sum() < MIN_TAGE:
            continue
        koeff, *_ = np.linalg.lstsq(X[ok], y[ok], rcond=None)
        out[g] = [round(float(c), 3) for c in koeff]
    return out or None


def main():
    if ZIEL.exists():
        return 0
    liste = hole(KL).decode("utf-8", "replace")
    dateien = {}
    for name, sid, von, bis in re.findall(r'href="(tageswerte_KL_(\d{5})_(\d{8})_(\d{8})_hist\.zip)"', liste):
        if von <= "20001231" and bis >= "20101231":   # mindestens 20 Jahre in 1991–2020 möglich
            dateien[sid] = name
    beschr = hole(KL + "KL_Tageswerte_Beschreibung_Stationen.txt")
    try:
        text = beschr.decode("utf-8")
    except UnicodeDecodeError:
        text = beschr.decode("latin-1")
    meta = {}
    for z in text.splitlines()[2:]:
        p = z.split()
        if len(p) >= 9 and p[0].isdigit():
            meta[p[0].zfill(5)] = (float(p[4]), float(p[5]), float(p[3]))
    print(f"Klimamittel 1991–2020: {len(dateien)} Stationen werden gerechnet …")
    with ThreadPoolExecutor(8) as ex:
        erg = dict(zip(dateien, ex.map(station, dateien.values())))
    aus = {}
    for sid, k in sorted(erg.items()):
        if k and sid in meta:
            lat, lon, h = meta[sid]
            aus[sid] = {"lat": lat, "lon": lon, "hoehe": h, **k}
    ZIEL.parent.mkdir(parents=True, exist_ok=True)
    ZIEL.write_text(json.dumps(aus, separators=(",", ":"), sort_keys=True), encoding="utf-8")
    print(f"Klimamittel 1991–2020: {len(aus)} Stationen gespeichert ({ZIEL.stat().st_size / 1e3:.0f} kB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
