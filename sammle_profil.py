"""Temperatur der freien Atmosphäre in Stationshöhe für die Gipfelstationen ("Sounding", Johnny 17.12.).

Johnny: Auf den Gipfeln (Zugspitze, Feldberg, Brocken, Fichtelberg, ...) bestimmt eher die Luftmasse das
Temperaturniveau, die Modelle (2-m-Wert am Gitterpunkt + fester Gradient 0,65 K/100 m) kühlen dort nachts zu
stark aus. Modelle geben aber Profile auf Druckflächen aus (wie ein Radiosondenaufstieg). Daraus interpolieren
wir die Temperatur genau in Stationshöhe (linear in der geopotentiellen Höhe zwischen den Druckflächen).

Je Modell entsteht ein Pseudo-Modell mit Tmax 06–18, Tmin 18–06 und Tagesmittel (wie sammle_openmeteo):
  ECMWF-Profil  ecmwf_ifs025  1000/925/850/700/600 hPa
  ICON-Profil   icon_eu    1000/975/950/925/900/850/800/700/600 hPa
Nur für die Gipfelstationen (lauge_mos.GIPFEL), deshalb billig: ~45 Einheiten am Tag. Die Previous Runs führen
keine Druckflächen; die Vergangenheit entsteht deshalb nur aus dem eigenen täglichen Abruf (seit 18.12. ICON,
ab 19.12. auch ECMWF), ein Rückblick über 90 Tage ist nicht möglich.

Ablage wie die Open-Meteo-Modelle: daten/openmeteo[_tN]/profil_<modell>/JJJJ-MM.csv.gz (Vorlauf 1–3),
morgen und die Tage danach: daten/lauge/eingang/JJJJ-MM-TT_profil.csv.gz. Das Lauge-MOS nimmt die Profile
nur mit LAUGE_PROFIL=1 (erst nach dem Rücktest), die Verifikation zeigt sie als eigene Modelle.
"""
import json
import sys
import time
from datetime import date, datetime, timedelta, timezone

import sammle_openmeteo as om
import verifiziere as v

MODELLE = {
    # 19.12.: "ecmwf_ifs" liefert bei Open-Meteo keine Druckflächen (alles leer), erst "ecmwf_ifs025"
    "ecmwf_ifs025": ("ECMWF-Profil", [1000, 925, 850, 700, 600]),
    "icon_eu": ("ICON-Profil", [1000, 975, 950, 925, 900, 850, 800, 700, 600]),
}
STAND = om.ZIEL / "profil_stand.json"
RUECKWAERTS = 90
VORLAEUFE = [1, 2, 3]


def gipfel():
    import lauge_mos
    return sorted(lauge_mos.GIPFEL)


def kurz(m):
    return {"ecmwf_ifs025": "profil_ecmwf_ifs"}.get(m, f"profil_{m}")   # Ablageordner wie bisher


def felder(stufen):
    return [f"{g}_{p}hPa" for p in stufen for g in ("temperature", "geopotential_height")]


def interpoliere(T, Z, h):
    """Temperatur in Höhe h (m) aus Werten auf Druckflächen (T in °C, Z in m), linear in der Höhe."""
    paare = sorted((z, t) for t, z in zip(T, Z) if t is not None and z is not None)
    if len(paare) < 2:
        return None
    for (z0, t0), (z1, t1) in zip(paare, paare[1:]):
        if z0 <= h <= z1 and z1 > z0:
            return t0 + (t1 - t0) * (h - z0) / (z1 - z0)
    # unter der untersten oder über der obersten Fläche: mit den beiden nächsten Flächen fortsetzen
    (z0, t0), (z1, t1) = paare[:2] if h < paare[0][0] else paare[-2:]
    return t0 + (t1 - t0) * (h - z0) / (z1 - z0) if z1 > z0 else None


def reihe(h, stufen, hoehe, endung=""):
    """Stündliche Temperatur in Stationshöhe aus einer Open-Meteo-Antwort."""
    n = len(h.get("time", []))
    T = {p: h.get(f"temperature_{p}hPa{endung}") or [None] * n for p in stufen}
    Z = {p: h.get(f"geopotential_height_{p}hPa{endung}") or [None] * n for p in stufen}
    return [interpoliere([T[p][i] for p in stufen], [Z[p][i] for p in stufen], hoehe) for i in range(n)]


def abruf(api, cdc, ids, hourly, von, bis):
    url = (f"{api}?latitude={','.join(str(cdc[i]['lat']) for i in ids)}"
           f"&longitude={','.join(str(cdc[i]['lon']) for i in ids)}"
           f"&hourly={','.join(hourly)}&models={{m}}"
           f"&start_date={von.isoformat()}&end_date={bis.isoformat()}&timezone=UTC")
    return url


def vergangen(cdc, ids, von, bis, heute, zweck):
    """Vorlauf 1–3 (Previous Runs) für die Tage von..bis."""
    n = 0
    for m, (name, stufen) in MODELLE.items():
        hourly = [f"{f}_previous_day{L}" for L in VORLAEUFE for f in felder(stufen)]
        if not om.buche(om.einheiten(len(ids), len(hourly), (bis - von).days + 3), zweck, om.reserve_updates()):
            raise RuntimeError("Kontingent")
        url = abruf(om.API, cdc, ids, hourly, von - timedelta(days=1), min(heute, bis + timedelta(days=1))).format(m=m)
        try:
            antwort = om.hole_json(url)
        except Exception as e:  # noqa
            print(f"{name}: Previous Runs nicht geladen: {e}")
            continue
        antwort = antwort if isinstance(antwort, list) else [antwort]
        neu = {L: {} for L in VORLAEUFE}
        for sid, x in zip(ids, antwort):
            h = x.get("hourly", {})
            for L in VORLAEUFE:
                t = reihe(h, stufen, cdc[sid]["hoehe"], f"_previous_day{L}")
                d = von
                while d <= bis:
                    w = om.tageswerte(h.get("time", []), {"temperature_2m": t}, d)
                    if w:
                        neu[L][(sid, d.isoformat())] = w
                    d += timedelta(days=1)
        for L in VORLAEUFE:
            om.speichere(kurz(m), neu[L], L)
            n += len(neu[L])
        print(f"{name}: {sum(len(x) for x in neu.values())} Station-Tage {von} bis {bis} (Vorlauf 1–3)")
        time.sleep(2)
    return n


def aus_eingang(heute, tage=10):
    """Vergangene Tage (Vorlauf 1–3) aus daten/lauge/eingang/<Abruftag>_profil.csv.gz ins Archiv übernehmen."""
    import csv
    import gzip
    import lauge_mos
    namen = {name: m for m, (name, _) in MODELLE.items()}
    neu = {}
    for k in range(1, tage + 1):
        abruf = heute - timedelta(days=k)
        pfad = lauge_mos.ZIEL / "eingang" / f"{abruf.isoformat()}_profil.csv.gz"
        if not pfad.exists():
            continue
        with gzip.open(pfad, "rt", encoding="utf-8") as f:
            for r in csv.DictReader(f, delimiter=";"):
                tag = date.fromisoformat(r["datum"])
                L = (tag - abruf).days
                if r["modell"] not in namen or L not in VORLAEUFE or tag >= heute:
                    continue
                w = {g: float(r[g]) for g in ("tmax", "tmin", "tmit") if r.get(g) not in (None, "")}
                if w:
                    neu.setdefault((namen[r["modell"]], L), {})[(r["station"], r["datum"])] = w
    n = 0
    for (m, L), werte in neu.items():
        alt = {}
        for monat in {d[:7] for _, d in werte}:
            alt.update(om.lade_monat(kurz(m), monat, L))
        fehlt = {k: w for k, w in werte.items() if k not in alt}
        if fehlt:
            om.speichere(kurz(m), fehlt, L)
            n += len(fehlt)
    return n


def kommend(cdc, ids, heute):
    """Aktueller Lauf für morgen bis in drei Tagen -> fester Eingang des Lauge-MOS."""
    import lauge_mos
    pfad = lauge_mos.ZIEL / "eingang" / f"{heute.isoformat()}_profil.csv.gz"
    if pfad.exists() or datetime.now(timezone.utc).hour < 8:
        return
    zeilen = []
    for m, (name, stufen) in MODELLE.items():
        hourly = felder(stufen)
        if not om.buche(om.einheiten(len(ids), len(hourly), 5), "Profil morgen"):
            raise RuntimeError("Kontingent")
        url = abruf("https://api.open-meteo.com/v1/forecast", cdc, ids, hourly, heute,
                    heute + timedelta(days=4)).format(m=m)
        try:
            antwort = om.hole_json(url)
        except Exception as e:  # noqa
            print(f"{name}: aktueller Lauf nicht geladen: {e}")
            continue
        antwort = antwort if isinstance(antwort, list) else [antwort]
        for sid, x in zip(ids, antwort):
            h = x.get("hourly", {})
            t = reihe(h, stufen, cdc[sid]["hoehe"])
            for k in (1, 2, 3):
                tag = heute + timedelta(days=k)
                w = om.tageswerte(h.get("time", []), {"temperature_2m": t}, tag)
                if w:
                    zeilen.append({"station": sid, "datum": tag.isoformat(), "modell": name,
                                   **{g: f"{w[g]:.2f}" for g in w}})
    lauge_mos.schreibe_eingang(pfad, zeilen)
    print(f"Profile: Vorhersage {len(zeilen)} Werte für {heute + timedelta(days=1)} bis {heute + timedelta(days=3)}")


def main():
    heute = datetime.now(timezone.utc).date()
    stand = json.loads(STAND.read_text()) if STAND.exists() else {}
    cdc = v.lade_cdc_stationen()
    ids = [i for i in gipfel() if i in cdc]
    if not ids:
        print("Profile: keine Gipfelstationen gefunden")
        return 0
    try:
        # Die Previous Runs führen keine Druckflächen (Probe 19.12.: HTTP 400 für *_850hPa_previous_day1),
        # deshalb kein Rückblick über Open-Meteo mehr: die Vergangenheit entsteht aus dem eigenen Eingang.
        kommend(cdc, ids, heute)
        n = aus_eingang(heute)
        if n:
            print(f"Profile: {n} Station-Tage aus dem eigenen Eingang ins Archiv übernommen")
    except RuntimeError:
        print("Profile: Open-Meteo-Kontingent reicht gerade nicht, später.")
    STAND.parent.mkdir(parents=True, exist_ok=True)
    STAND.write_text(json.dumps(stand))
    return 0


if __name__ == "__main__":
    sys.exit(main())
