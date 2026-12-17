"""
Holt Vorhersagen von ECMWF IFS, ECMWF AIFS (KI), GFS und UKMO über die
Open-Meteo "Previous Runs API" (frei für nicht-kommerzielle Nutzung).

Verwendet wird jeweils der Wert, der 24 h ("previous_day1"), 48 h und 72 h vor dem
Gültigkeitszeitpunkt vorhergesagt wurde (Vorlauf 1, 2, 3 Tage). Open-Meteo archiviert diese Werte,
deshalb kann auch rückwirkend geladen werden (BACKFILL_TAGE).

Gespeichert werden Tageswerte je Station in daten/openmeteo/<modell>/<JJJJ-MM>.csv.gz
mit denselben Zeitfenstern wie bei MOSMIX:
  tmax 06–18 UTC, tmin 18–06 UTC, tmit 01–24 UTC, rr 00–00 UTC (bis 20.12.2026 06–06 UTC),
  fx/ff 01–24 UTC, sd 01–24 UTC.
Temperatur: Open-Meteo rechnet auf die übergebene Stationshöhe um.

Nur Python-Standardbibliothek. Aufruf:  python sammle_openmeteo.py
"""
import csv
import gzip
import json
import os
import sys
import time
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import verifiziere as v

BASIS = Path(__file__).resolve().parent
ZIEL = BASIS / "daten" / "openmeteo"
API = "https://previous-runs-api.open-meteo.com/v1/forecast"

MODELLE = {
    "ecmwf_ifs": "ECMWF-IFS",
    "ecmwf_aifs025_single": "ECMWF-AIFS",
    "gfs_global": "GFS",
    "ukmo_global_deterministic_10km": "UKMO",
}
VARS = ["temperature_2m", "precipitation", "wind_gusts_10m", "wind_speed_10m", "sunshine_duration"]
GROESSEN = ["tmax", "tmin", "tmit", "rr", "fx", "ff", "sd"]

BACKFILL = int(os.environ.get("BACKFILL_TAGE", "0"))

# ---------------------------------------------------------------- Kontingent
# Open-Meteo erlaubt 10.000 Einheiten am Tag. Alle Abrufe des Repos buchen hier vorher, was sie
# brauchen (Orte × Größen/10 × Zeitraum/14 Tage, aufgerundet), und lassen den Abruf aus, wenn das
# Tagesbudget nicht reicht. Mit reserve hält ein weniger wichtiger Abruf Platz für spätere frei.
BUDGET = 9500
KONTO = BASIS / "daten" / "openmeteo_einheiten.json"


def einheiten(orte, groessen, tage):
    return orte * -(-groessen // 10) * max(1, -(-tage // 14))


def buche(n, zweck, reserve=0):
    heute = datetime.now(timezone.utc).date().isoformat()
    konto = json.loads(KONTO.read_text()) if KONTO.exists() else {}
    tag = konto.get(heute, {})
    genutzt = sum(tag.values())
    if genutzt + n + reserve > BUDGET:
        print(f"Open-Meteo-Kontingent: {zweck} ({n} Einheiten) ausgelassen, heute schon {genutzt} gebucht"
              + (f", {reserve} freigehalten" if reserve else ""))
        return False
    tag[zweck] = tag.get(zweck, 0) + n
    konto = {k: v for k, v in konto.items() if k >= (datetime.now(timezone.utc).date() - timedelta(days=7)).isoformat()}
    konto[heute] = tag
    KONTO.parent.mkdir(parents=True, exist_ok=True)
    KONTO.write_text(json.dumps(konto, indent=1, sort_keys=True))
    return True


def normal_heute_geladen():
    stand = ZIEL / "stand.txt"
    return stand.exists() and stand.read_text().strip() == datetime.now(timezone.utc).date().isoformat()


def reserve_updates():
    """Platz für die restlichen Lauge-Updates des Tages (je ~1050 Einheiten) und den normalen Abruf."""
    h = datetime.now(timezone.utc).hour
    rest = sum(1 for s in (8, 12, 18) if s > h)
    return rest * 1100 + (0 if normal_heute_geladen() else 3200)
BLOCK = int(os.environ.get("OM_BLOCK", "25"))  # Stationen pro Anfrage


def hole_json(url, versuche=4):
    for i in range(versuche):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "mos-verifikation/1.0"})
            with urllib.request.urlopen(req, timeout=90) as r:
                return json.loads(r.read())
        except Exception as e:  # noqa
            code = getattr(e, "code", None)
            if i == versuche - 1:
                raise
            warte = 65 if code == 429 else 15
            print(f"  Fehler {code or e}, warte {warte} s")
            time.sleep(warte)


def tageswerte(zeiten, reihen, tag):
    """reihen: {var: [werte]} stündlich (Wert gilt für die vorangehende Stunde bzw. Zeitpunkt)."""
    idx = {t: i for i, t in enumerate(zeiten)}

    def serie(var, a, b):
        out = []
        for h in range(a, b + 1):
            t = (datetime(tag.year, tag.month, tag.day) + timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M")
            i = idx.get(t)
            w = reihen.get(var, [None] * len(zeiten))[i] if i is not None else None
            if w is None:
                return None
            out.append(w)
        return out

    erg = {}
    s = serie("temperature_2m", 6, 18)
    if s:
        erg["tmax"] = max(s)
    s = serie("temperature_2m", -6, 6)
    if s:
        erg["tmin"] = min(s)
    s = serie("temperature_2m", 1, 24)
    if s:
        erg["tmit"] = sum(s) / len(s)
    s = serie("precipitation", *v.rr_stunden(tag))
    if s:
        erg["rr"] = sum(s)
    s = serie("wind_gusts_10m", 1, 24)
    if s:
        erg["fx"] = max(s)
    s = serie("wind_speed_10m", 1, 24)
    if s:
        erg["ff"] = sum(s) / len(s)
    s = serie("sunshine_duration", 1, 24)
    if s:
        erg["sd"] = sum(s) / 3600.0
    return erg


def ziel(vorlauf):
    """Vorlauf 1 Tag: daten/openmeteo, 2 und 3 Tage: daten/openmeteo_t2, _t3."""
    return ZIEL if vorlauf == 1 else ZIEL.parent / f"openmeteo_t{vorlauf}"


def lade_monat(modell, monat, vorlauf=1):
    pfad = ziel(vorlauf) / modell / f"{monat}.csv.gz"
    daten = {}
    if pfad.exists():
        with gzip.open(pfad, "rt", encoding="utf-8") as f:
            for r in csv.DictReader(f, delimiter=";"):
                daten[(r["station"], r["datum"])] = r
    return daten


def speichere(modell, neu, vorlauf=1):
    monate = {}
    for (sid, datum), werte in neu.items():
        monate.setdefault(datum[:7], {})[(sid, datum)] = werte
    for monat, zeilen in monate.items():
        alt = lade_monat(modell, monat, vorlauf)
        for k, w in zeilen.items():
            alt[k] = {"station": k[0], "datum": k[1], **{g: ("" if w.get(g) is None else f"{w[g]:.2f}") for g in GROESSEN}}
        (ziel(vorlauf) / modell).mkdir(parents=True, exist_ok=True)
        with gzip.open(ziel(vorlauf) / modell / f"{monat}.csv.gz", "wt", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=["station", "datum"] + GROESSEN, delimiter=";")
            w.writeheader()
            for k in sorted(alt):
                w.writerow(alt[k])


RUECKWAERTS_TAGE = 90     # so weit reichen die Previous Runs zurück
ETAPPE = 26               # Tage je Nachlade-Etappe für Vorlauf 2/3 (~4200 Einheiten, Limit 5000/h, 10000/Tag)


def lade(cdc, ids, erster, letzter_tag, vorlaeufe, heute):
    """Tageswerte aller Modelle für die Tage erster..letzter_tag; {vorlauf: {modell: {(sid, datum): werte}}}."""
    neu = {L: {m: {} for m in MODELLE} for L in vorlaeufe}
    hourly = ",".join(f"{x}_previous_day{L}" for L in vorlaeufe for x in VARS)
    n_vars = len(VARS) * len(MODELLE) * len(vorlaeufe)
    tage = (letzter_tag - erster).days + 3
    zweck = "Previous Runs" if vorlaeufe == [1, 2, 3] else "Nachladen Vorlauf 2/3"
    if not buche(einheiten(len(ids), n_vars, tage), zweck, 0 if zweck == "Previous Runs" else reserve_updates()):
        raise RuntimeError("Kontingent")
    for b in range(0, len(ids), BLOCK):
        block = ids[b:b + BLOCK]
        url = (f"{API}?latitude={','.join(str(cdc[i]['lat']) for i in block)}"
               f"&longitude={','.join(str(cdc[i]['lon']) for i in block)}"
               f"&elevation={','.join(str(cdc[i]['hoehe']) for i in block)}"
               f"&hourly={hourly}&models={','.join(MODELLE)}"
               f"&start_date={(erster - timedelta(days=1)).isoformat()}"
               f"&end_date={min(heute, letzter_tag + timedelta(days=1)).isoformat()}"
               f"&timezone=UTC&wind_speed_unit=ms")
        antwort = hole_json(url)
        antwort = antwort if isinstance(antwort, list) else [antwort]
        for sid, x in zip(block, antwort):
            h = x.get("hourly", {})
            zeiten = h.get("time", [])
            try:
                import lauge_stunden
                lauge_stunden.sammle_om(STUNDEN, zeiten, sid, h, vorlaeufe, MODELLE,
                                        [erster + timedelta(days=k) for k in range((letzter_tag - erster).days + 1)])
            except Exception as e:  # noqa
                print("  Stundenwerte nicht übernommen:", e)
            for L in vorlaeufe:
                for m in MODELLE:
                    reihen = {var: h.get(f"{var}_previous_day{L}_{m}") or h.get(f"{var}_previous_day{L}") for var in VARS}
                    d = erster
                    while d <= letzter_tag:
                        w = tageswerte(zeiten, reihen, d)
                        if w:
                            neu[L][m][(sid, d.isoformat())] = w
                        d += timedelta(days=1)
        print(f"  Stationen {b + 1}–{b + len(block)} geladen")
        # Grenze 600 Anfragen-Einheiten pro Minute einhalten
        gewicht = len(block) * ((n_vars + 9) // 10) * max(1, -(-tage // 14))
        time.sleep(max(1.0, gewicht / 600 * 60 * 1.1))
    return neu


STUNDEN = {}   # Stundentemperaturen für Lauge stündlich, {L: {datum: {sid: {stunde: {modell: wert}}}}}


def sichern(neu):
    if STUNDEN:
        import lauge_stunden
        print(f"Stundentemperaturen: {lauge_stunden.speichere_om(STUNDEN)} Tagesdateien geschrieben")
        STUNDEN.clear()
    for L, ms in neu.items():
        for m, werte in ms.items():
            speichere(m, werte, L)
            print(f"{MODELLE[m]} (Vorlauf {L} Tag{'e' if L > 1 else ''}): {len(werte)} Station-Tage gespeichert")


def main():
    heute = datetime.now(timezone.utc).date()
    stand = ZIEL / "stand.txt"
    if datetime.now(timezone.utc).hour < 8 and not BACKFILL:
        print("Vor 08 UTC: Niederschlag des Vortags noch nicht vollständig, später.")
        return 0
    marke = ziel(2) / "rueckwaerts.txt"       # früheste Tag mit Vorlauf 2/3
    marke_tag = ziel(2) / "rueckwaerts_stand.txt"  # an welchem Tag zuletzt nachgeholt
    normal = BACKFILL or not (stand.exists() and stand.read_text().strip() == heute.isoformat())
    etappe = not (marke_tag.exists() and marke_tag.read_text().strip() == heute.isoformat())
    if not normal and not etappe:
        print("Open-Meteo heute schon geladen.")
        return 0

    mos = v.lade_mosmix_stationen()
    cdc = v.lade_cdc_stationen()
    ids = sorted(v.ordne_zu(cdc, mos))
    tage_zurueck = max(BACKFILL, 4)
    erster = heute - timedelta(days=tage_zurueck)
    letzter_tag = heute - timedelta(days=1)  # letzter vollständiger Tag
    if normal:
        print(f"{len(ids)} Stationen, Tage {erster} bis {letzter_tag}, Vorlauf 1–3 Tage, Modelle {', '.join(MODELLE.values())}")
        try:
            sichern(lade(cdc, ids, erster, letzter_tag, [1, 2, 3], heute))
        except RuntimeError:
            return 0
        ZIEL.mkdir(parents=True, exist_ok=True)
        stand.write_text(heute.isoformat())

    # Vorlauf 2 und 3 Tage rückwirkend nachholen, eine Etappe pro Tag (Tageslimit von Open-Meteo)
    frueheste = date.fromisoformat(marke.read_text().strip()) if marke.exists() else letzter_tag + timedelta(days=1)
    grenze = heute - timedelta(days=RUECKWAERTS_TAGE)
    # Open-Meteo erlaubt auch nur 5000 Einheiten je Stunde: Etappe nie im selben Lauf wie der normale Abruf
    if normal and etappe and frueheste > grenze:
        print("Vorlauf 2/3 nachholen: im nächsten Lauf (Stundenlimit)")
    elif etappe and frueheste > grenze:
        von = max(grenze, frueheste - timedelta(days=ETAPPE))
        bis = frueheste - timedelta(days=1)
        print(f"Vorlauf 2/3 nachholen: {von} bis {bis}")
        try:
            sichern(lade(cdc, ids, von, bis, [2, 3], heute))
        except RuntimeError:
            return 0
        frueheste = von
        ziel(2).mkdir(parents=True, exist_ok=True)
        marke.write_text(frueheste.isoformat())
        marke_tag.write_text(heute.isoformat())
    return 0


if __name__ == "__main__":
    sys.exit(main())
