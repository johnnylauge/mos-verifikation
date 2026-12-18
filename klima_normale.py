"""Klimamittel 1991–2020 je DWD-Station für Tmax, Tmin und Tagesmittel, als glatter Jahresgang.

Johnny: bei der Temperatur einen Vergleich zum Klimamittel 1991–2020 ziehen (Zahlen und Punkte).

Der DWD bietet unter multi_annual/mean_91-20 nur Monatsmittel der Tagesmitteltemperatur, keine Mittel
für Höchst- und Tiefstwert. Deshalb hier selbst aus den historischen Tageswerten (CDC daily/kl/historical,
TXK, TNK, TMK) gerechnet: je Station und Größe eine Ausgleichskurve mit 3 Harmonischen über alle Tage
1991–2020 (so gibt es für jeden Kalendertag einen glatten Wert statt Monatsstufen).

- Stationen mit mindestens 20 Jahren in 1991–2020: direkt.
- Kürzere Reihen (ab 3 Jahren, 1991–2025): Reduktionsverfahren über die nächste lange Station (≤ 50 km,
  ≤ 400 m Höhenunterschied, ≥ 2 Jahre gemeinsame Tage): deren Klimamittel plus der mittlere Unterschied
  der beiden Stationen in den gemeinsamen Tagen (mit eigenem, einfachem Jahresgang). "bezug" nennt die Station.
  Im Flachland mit dünnem Netz (Niederrhein, westliches Münsterland: Ahaus, Borken) gibt es im Umkreis von
  50 km keine lange Reihe; dann bis 100 km, aber nur mit ≤ 100 m Höhenunterschied (Version 3).
  Nach WMO-Richtlinie (WMO-Nr. 1203: Normalwerte aus kurzen Reihen über eine gut korrelierte Nachbarstation)
  zählt eine Bezugsstation nur, wenn die Tagesanomalien beider Stationen (ohne Jahresgang) eng zusammenhängen:
  r ≥ 0,9 (Version 4). Solche Werte sind geschätzte Normalwerte, keine WMO-Standardnormalwerte; "r" und
  "bezug_name" stehen im Eintrag, die Seite nennt sie im Mouseover.

Ablage: daten/klima/normale_1991-2020.json
  {"version": 4, "stationen": {cdc_id: {"lat","lon","hoehe","name","tx":[7 Koeff.],"tn":[...],"tm":[...],
                                         "bezug"?, "bezug_name"?, "abstand"?, "r"?: {größe: r}}}}
Läuft nur, wenn die Datei fehlt oder eine ältere Version hat (einmalig ein paar Minuten, ~380 MB Download).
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
VERSION = 4
MIN_R = 0.9   # Mindestkorrelation der Tagesanomalien für das Reduktionsverfahren
START = date(1991, 1, 1)
ENDE = date(2025, 12, 31)
N_TAGE = (ENDE - START).days + 1
GRENZE_NORMAL = (date(2020, 12, 31) - START).days + 1   # Index-Ende 1991–2020
DOY = np.array([(START.toordinal() + i) for i in range(N_TAGE)])
DOY = np.array([date.fromordinal(int(o)).timetuple().tm_yday for o in DOY])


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


# Johnnys eigene Tagesmittel 1991–2020 (je Kalendertag, ungeglättet; von seinem PC, 326 Stationen).
# Wo es sie gibt, gelten sie statt der Ausgleichskurve, damit die Seite mit seinen Daten übereinstimmt.
JOHNNY = BASIS / "daten" / "klima" / "klimamittel_tag_1991-2020.csv.gz"
_SPALTE = {"tm": "TMK", "tx": "TXK", "tn": "TNK", "rr": "RSK", "sd": "SDK", "sh": "SHK"}


def lade():
    """Normale wie in ZIEL, dazu je Station "tag": {größe: {"MM-TT": wert}} aus Johnnys Datei."""
    import csv
    import gzip
    normale = json.loads(ZIEL.read_text(encoding="utf-8"))
    normale = normale.get("stationen", normale)
    try:
        with gzip.open(JOHNNY, "rt", encoding="utf-8") as f:
            for r in csv.DictReader(f, delimiter=";"):
                n = normale.get(r["station_id"])
                if n is None:
                    continue
                schluessel = f"{int(r['monat']):02d}-{int(r['tag']):02d}"
                for g, sp in _SPALTE.items():
                    if r[sp] not in ("", "-999"):
                        n.setdefault("tag", {}).setdefault(g, {})[schluessel] = float(r[sp])
    except OSError:
        pass
    return normale


def wert_n(n, g, tag):
    """Klimamittel der Größe g für ein Datum: Johnnys Tageswert, sonst die Ausgleichskurve, sonst None."""
    v = n.get("tag", {}).get(g, {}).get(tag.strftime("%m-%d"))
    if v is not None:
        return v
    return wert(n[g], tag) if g in n else None


def reihe(name):
    """{größe: float32-Reihe 1991–2025 (NaN = fehlt)} aus einer historischen KL-Datei."""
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
    out = {g: np.full(N_TAGE, np.nan, dtype=np.float32) for g in idx}
    s0 = START.toordinal()
    for z in zeilen[1:]:
        p = z.split(";")
        d = p[i_d].strip()
        if not ("19910101" <= d <= "20251231"):
            continue
        j = date(int(d[:4]), int(d[4:6]), int(d[6:8])).toordinal() - s0
        for g, i in idx.items():
            try:
                v = float(p[i])
            except ValueError:
                continue
            if v > -998:
                out[g][j] = v
    return out


def ausgleich(y, n_harm=HARMONISCHE):
    """Koeffizienten des Jahresgangs (Länge 1 + 2·n_harm) für eine Tagesreihe mit NaN, die am 1.1.1991 beginnt."""
    ok = ~np.isnan(y)
    X = basis(DOY[:len(y)][ok])[:, :1 + 2 * n_harm]
    koeff, *_ = np.linalg.lstsq(X, y[ok].astype(float), rcond=None)
    return [float(c) for c in koeff]


def abstand(a, b):
    return 111.2 * math.hypot(a[0] - b[0], (a[1] - b[1]) * math.cos(math.radians(a[0])))


def main():
    if ZIEL.exists():
        try:
            if json.loads(ZIEL.read_text(encoding="utf-8")).get("version") == VERSION:
                return 0
        except ValueError:
            pass
    liste = hole(KL).decode("utf-8", "replace")
    dateien = {}
    for name, sid, von, bis in re.findall(r'href="(tageswerte_KL_(\d{5})_(\d{8})_(\d{8})_hist\.zip)"', liste):
        if bis >= "19940101" and von <= "20221231":    # mindestens 3 Jahre in 1991–2025 möglich
            dateien[sid] = name
    beschr = hole(KL + "KL_Tageswerte_Beschreibung_Stationen.txt")
    try:
        text = beschr.decode("utf-8")
    except UnicodeDecodeError:
        text = beschr.decode("latin-1")
    meta, namen = {}, {}
    for z in text.splitlines()[2:]:
        p = z.split()
        if len(p) >= 9 and p[0].isdigit():
            meta[p[0].zfill(5)] = (float(p[4]), float(p[5]), float(p[3]))
            namen[p[0].zfill(5)] = z[61:102].strip()
    dateien = {sid: n for sid, n in dateien.items() if sid in meta}
    print(f"Klimamittel 1991–2020: {len(dateien)} Stationen werden geladen …")
    with ThreadPoolExecutor(8) as ex:
        reihen = {sid: r for sid, r in zip(dateien, ex.map(reihe, dateien.values())) if r}
    aus, lang = {}, {}
    # 1) lange Reihen direkt
    for sid, r in reihen.items():
        k = {g: ausgleich(y[:GRENZE_NORMAL]) for g, y in r.items() if (~np.isnan(y[:GRENZE_NORMAL])).sum() >= MIN_TAGE}
        if k:
            lat, lon, h = meta[sid]
            aus[sid] = {"lat": lat, "lon": lon, "hoehe": h, "name": namen.get(sid, ""), **{g: [round(c, 3) for c in v] for g, v in k.items()}}
            lang[sid] = k
    # 2) kürzere Reihen über die nächste lange Station (Reduktionsverfahren)
    n_red, n_r = 0, 0
    B = basis(DOY)
    for sid, r in reihen.items():
        lat, lon, h = meta[sid]
        eintrag = aus.get(sid, {"lat": lat, "lon": lon, "hoehe": h, "name": namen.get(sid, "")})
        for g, y in r.items():
            if g in eintrag or (~np.isnan(y)).sum() < 3 * 365:
                continue
            kand = sorted((abstand(meta[sid], meta[l]), l) for l in lang if g in lang[l] and l != sid
                          and abs(meta[l][2] - h) <= 400 and abs(meta[l][0] - lat) < 1.0 and abs(meta[l][1] - lon) < 1.6)
            for d, l in kand:
                if d > 100:
                    break
                if d > 50 and abs(meta[l][2] - h) > 100:   # weiter weg nur im Flachland
                    continue
                diff = y - reihen[l][g]
                ok = ~np.isnan(diff)
                if ok.sum() < 2 * 365:
                    continue
                # Korrelation der Tagesanomalien (jede Reihe ohne ihren eigenen Jahresgang)
                a = y[ok] - B[ok] @ np.asarray(ausgleich(y))
                b = reihen[l][g][ok] - B[ok] @ np.asarray(lang[l][g])
                rr = float(np.corrcoef(a, b)[0, 1])
                if not rr >= MIN_R:
                    n_r += 1
                    continue
                dk = ausgleich(diff, 1)   # Unterschied mit einfachem Jahresgang
                eintrag[g] = [round(c + (dk[i] if i < len(dk) else 0.0), 3) for i, c in enumerate(lang[l][g])]
                if "bezug" not in eintrag:
                    eintrag.update(bezug=l, bezug_name=namen.get(l, ""), abstand=round(d))
                eintrag.setdefault("r", {})[g] = round(rr, 3)
                n_red += 1
                break
        if any(g in eintrag for g in GROESSEN):
            aus[sid] = eintrag
    ZIEL.parent.mkdir(parents=True, exist_ok=True)
    ZIEL.write_text(json.dumps({"version": VERSION, "stationen": aus}, separators=(",", ":"), sort_keys=True), encoding="utf-8")
    print(f"Klimamittel 1991–2020: {len(lang)} Stationen direkt, {n_red} Reihen über Nachbarstationen "
          f"({n_r} Nachbarn wegen r < {MIN_R} verworfen), "
          f"zusammen {len(aus)} Stationen ({ZIEL.stat().st_size / 1e3:.0f} kB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
