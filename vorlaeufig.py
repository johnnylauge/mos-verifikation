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
