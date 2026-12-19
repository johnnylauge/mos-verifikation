"""Vorläufige Messwerte für eine frühe Verifikation (Johnny, 17.12.).

Johnny: "Können wir dann auch die Verifikation immer nach 6 UTC und 18 UTC anstoßen, für die
0 bis 0 UTC Zeitspanne, dann immer zusätzlich mit der 06 UTC Verifikation?"

Die endgültigen Quellen (KL-Tageswerte, 10-min-Extreme recent, Stundenwerte recent) kommen erst am
Vormittag des Folgetags. Das Register Beobachtung sammelt aber schon laufend die 10-Minuten-Werte
(CDC 10_minutes/*/now, sammle_zehn.py) und die Stundenmeldungen (POI, sammle_beob.py) in seinen
Zwischenspeichern. Daraus bilden wir, sobald ein Fenster abgeschlossen ist:

  nach 06 UTC (Tag D):  tn12 = Tiefstwert 18–06 UTC (Nacht zu D),
                        rr   = Niederschlag 00–00 UTC des Vortags (ab dem Stichtag, verifiziere.RR_STICHTAG),
                        fx   = Spitzenböe 00–00 UTC des Vortags
  nach 18 UTC (Tag D):  tx12 = Höchstwert 06–18 UTC

Die Werte füllen nur Lücken: sobald die endgültige Messung da ist, gilt sie. Die Sonnenscheindauer
bleibt bei DUETT (10-min-Sonne gibt es nur an ~60 Stationen), das Tagesmittel bei KL.
"""
import json
from datetime import datetime, timedelta, timezone

import sammle_beob
import sammle_zehn

VERZUG = timedelta(minutes=35)   # so lange nach Fensterende, bis die letzten 10-min-Werte da sind


def werte(jetzt=None, rr_ab=None):
    """{cdc_id: {JJJJMMTT: {größe: wert}}} für abgeschlossene Fenster der letzten zwei Tage."""
    jetzt = jetzt or datetime.now(timezone.utc)
    pfad = sammle_beob.ZIEL / "aktuell.json"
    if not pfad.exists():
        return {}
    akt = json.loads(pfad.read_text(encoding="utf-8"))
    poi = [{"id": s[0], "lat": s[3], "lon": s[4], "hoehe": s[5]} for s in akt.get("stationen", [])]
    zst = {z[0]: {"lat": z[3], "lon": z[4], "hoehe": z[5]} for z in (akt.get("zeitraeume") or {}).get("stationen", [])}
    if not zst:
        return {}
    partner_ = sammle_zehn.partner(zst, poi)
    sp = sammle_zehn.lade_speicher()
    poi_sp = sammle_beob.lade_speicher()
    i_tn12 = sammle_beob.MERKEN.index("tn12")
    out = {}
    heute = jetzt.date()
    for tag in (heute - timedelta(days=1), heute):
        t0 = datetime(tag.year, tag.month, tag.day, tzinfo=timezone.utc)
        fenster = [("tn12", -6, 6), ("tx12", 6, 18), ("tag", 0, 24)]
        for name, a, b in fenster:
            if jetzt < t0 + timedelta(hours=b) + VERZUG:
                continue
            for cid in zst:
                std = poi_sp.get(partner_.get(cid), {})
                z = sammle_zehn.zeitraum(sp, cid, std, tag, a, b, jetzt)
                d = {}
                if name == "tn12" and "tn" in z:
                    v = z["tn"]
                    # echtes 12-h-Minimum der Stundenmeldung um 06 UTC, falls tiefer
                    x = std.get((t0 + timedelta(hours=6)).strftime("%Y%m%d%H"))
                    if x and x[i_tn12] is not None:
                        v = min(v, x[i_tn12])
                    d["tn12"] = v
                elif name == "tx12" and "tx" in z:
                    d["tx12"] = z["tx"]   # zeitraum nimmt das 12-h-Maximum der Meldung um 18 UTC schon mit
                elif name == "tag":
                    if "fx" in z:
                        d["fx"] = round(z["fx"] / 3.6, 1)   # km/h -> m/s wie KL FX
                    if "rr" in z and rr_ab and tag >= rr_ab:
                        d["rr"] = z["rr"]
                if d:
                    out.setdefault(cid, {}).setdefault(tag.strftime("%Y%m%d"), {}).update(d)
    return out


def ergaenze(beob, jetzt=None, rr_ab=None):
    """Fehlende Messwerte in beob ({cdc_id: {JJJJMMTT: {...}}}) vorläufig auffüllen. Rückgabe: Anzahl."""
    n = 0
    for cid, tage in werte(jetzt, rr_ab).items():
        if cid not in beob:
            continue
        for tag_s, d in tage.items():
            ziel = beob[cid].setdefault(tag_s, {})
            for g, v in d.items():
                if g not in ziel:
                    ziel[g] = v
                    n += 1
    return n


# ---------------------------------------------------------------- Stationen ohne 10-Minuten-Extreme
# Johnny 19.12. (Lechfeld): 26 KL-Stationen (fast alle Bundeswehr, dazu Berlin-Dahlem) haben keine CDC-10-min-
# Daten und bekamen deshalb nie Tx 06–18 / Tn 18–06 UTC. Ihre Stundenmeldung (POI) meldet aber um 06 UTC das
# 12-h-Minimum (18–06) und um 18 UTC das 12-h-Maximum (06–18) – genau unsere Fenster. Die Werte werden hier
# dauerhaft abgelegt (die POI-Dateien halten nur ~36 h vor) und gelten als endgültige Messung, wo 10-min-
# Extreme fehlen.
import csv
import gzip
from pathlib import Path

POI_ZIEL = Path(__file__).resolve().parent / "daten" / "txtn_poi"


def lade_poi():
    """{cdc_id: {JJJJMMTT: {"tx12": .., "tn12": ..}}} aus daten/txtn_poi/."""
    werte = {}
    for pfad in sorted(POI_ZIEL.glob("*.csv.gz")):
        with gzip.open(pfad, "rt", encoding="utf-8") as f:
            for r in csv.DictReader(f, delimiter=";"):
                d = werte.setdefault(r["station"], {}).setdefault(r["datum"], {})
                for g in ("tx12", "tn12"):
                    if r.get(g) not in (None, ""):
                        d[g] = float(r[g])
    return werte


def sichere_poi(cdc, ids, ohne_10min, jetzt=None):
    """tx12/tn12 aus den Stundenmeldungen für die Stationen in ohne_10min (CDC-IDs) ablegen. Rückgabe: neue Werte."""
    jetzt = jetzt or datetime.now(timezone.utc)
    pfad = sammle_beob.ZIEL / "aktuell.json"
    if not pfad.exists():
        return 0
    akt = json.loads(pfad.read_text(encoding="utf-8"))
    poi = [{"id": s[0], "lat": s[3], "lon": s[4], "hoehe": s[5]} for s in akt.get("stationen", [])]
    ziel = {c: {"lat": cdc[c]["lat"], "lon": cdc[c]["lon"], "hoehe": cdc[c]["hoehe"]}
            for c in ids if c in ohne_10min and c in cdc}
    partner_ = sammle_zehn.partner(ziel, poi)
    poi_sp = sammle_beob.lade_speicher()
    i_tx, i_tn = sammle_beob.MERKEN.index("tx12"), sammle_beob.MERKEN.index("tn12")
    neu = {}
    heute = jetzt.date()
    for k in range(4):
        tag = heute - timedelta(days=k)
        t0 = datetime(tag.year, tag.month, tag.day, tzinfo=timezone.utc)
        for cid, pid in partner_.items():
            std = poi_sp.get(pid, {})
            d = {}
            x = std.get((t0 + timedelta(hours=6)).strftime("%Y%m%d%H"))
            if x and x[i_tn] is not None:
                d["tn12"] = x[i_tn]
            x = std.get((t0 + timedelta(hours=18)).strftime("%Y%m%d%H"))
            if x and x[i_tx] is not None:
                d["tx12"] = x[i_tx]
            if d:
                neu[(cid, tag.strftime("%Y%m%d"))] = d
    if not neu:
        return 0
    n = 0
    monate = {}
    for (cid, ds), d in neu.items():
        monate.setdefault(ds[:6], {})[(cid, ds)] = d
    POI_ZIEL.mkdir(parents=True, exist_ok=True)
    for monat, zeilen in monate.items():
        datei = POI_ZIEL / f"{monat[:4]}-{monat[4:]}.csv.gz"
        alt = {}
        if datei.exists():
            with gzip.open(datei, "rt", encoding="utf-8") as f:
                for r in csv.DictReader(f, delimiter=";"):
                    alt[(r["station"], r["datum"])] = {g: r[g] for g in ("tx12", "tn12") if r.get(g)}
        for k, d in zeilen.items():
            z = alt.setdefault(k, {})
            for g, v in d.items():
                if g not in z:
                    z[g] = f"{v:.1f}"
                    n += 1
        with gzip.open(datei, "wt", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=["station", "datum", "tx12", "tn12"], delimiter=";")
            w.writeheader()
            for (cid, ds) in sorted(alt):
                w.writerow({"station": cid, "datum": ds, **alt[(cid, ds)]})
    return n
