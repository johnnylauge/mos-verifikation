"""
Bodenwind (Strömung) für das Lauge-MOS: vorhergesagte Windrichtung und -stärke in 10 m
auf einem groben Gitter über Deutschland (ECMWF IFS über Open-Meteo).

Hintergrund (Johnnys Erfahrung): Bei Kälte und Wind aus Ost bis Südsüdost bleibt es
oft kälter, als manche Modelle zeigen. Milder wird es erst, wenn der Wind auf Südwest bis
West dreht. Lauge-MOS bekommt deshalb die vorhergesagte Strömung des Zieltags als Merkmal.

Je Tag und Vorlauf (1, 2, 3 Tage) wird das Tagesmittel der Windvektoren (00–24 UTC)
gespeichert: daten/stroemung/stroemung.json
  {"JJJJ-MM-TT": {"1": [[u, v, p, tiefe Wolken], ...], "2": ..., "3": ...}}  (Reihenfolge wie GITTER, m/s, hPa, %)
Druck dient für den Druckfall an Frontvorderseiten, tiefe Wolken 06–15 UTC für Hochnebel.
u > 0: Wind nach Osten (aus West), v > 0: Wind nach Norden (aus Süd).

Vergangene Tage kommen aus der Previous-Runs-API (previous_dayN = Lauf N Tage vorher),
die kommenden drei Tage aus dem aktuellen Lauf (Vorlauf = Zieltag minus heute).
Kosten: rund 60 Einheiten am Tag, einmalig ~1200 für 90 Tage rückwirkend (drei Anfragen mit Pause).

Nur Python-Standardbibliothek. Aufruf:  python sammle_stroemung.py
"""
import json
import math
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import sammle_openmeteo as om

BASIS = Path(__file__).resolve().parent
ZIEL = BASIS / "daten" / "stroemung"
DATEI = ZIEL / "stroemung.json"
MODELL = "ecmwf_ifs"
GITTER = [(round(47.5 + 1.0 * i, 2), round(6.0 + 1.5 * j, 2)) for i in range(8) for j in range(7)]
RUECKWAERTS = 90
VARS = ["wind_speed_10m", "wind_direction_10m", "pressure_msl", "cloud_cover_low"]


def uv(ff, dd):
    """Windvektor aus Stärke und meteorologischer Richtung (woher)."""
    r = math.radians(dd)
    return -ff * math.sin(r), -ff * math.cos(r)


def tagesmittel(zeiten, h, tag, suffix=""):
    """[u, v, Luftdruck, tiefe Wolken] für den Tag: Wind und Druck als Mittel 00–24 UTC,
    tiefe Bewölkung (Hochnebel) als Mittel 06–15 UTC in %. Fehlendes als None."""
    ff, dd = h.get("wind_speed_10m" + suffix) or [], h.get("wind_direction_10m" + suffix) or []
    p, cl = h.get("pressure_msl" + suffix) or [], h.get("cloud_cover_low" + suffix) or []
    us, vs, ps, cs = [], [], [], []
    praefix = tag.isoformat()
    for i, t in enumerate(zeiten):
        if not t.startswith(praefix):
            continue
        if i < len(ff) and i < len(dd) and ff[i] is not None and dd[i] is not None:
            u, v = uv(ff[i], dd[i])
            us.append(u)
            vs.append(v)
        if i < len(p) and p[i] is not None:
            ps.append(p[i])
        if i < len(cl) and cl[i] is not None and 6 <= int(t[11:13]) <= 15:
            cs.append(cl[i])
    if len(us) < 20:
        return None
    return [round(sum(us) / len(us), 2), round(sum(vs) / len(vs), 2),
            round(sum(ps) / len(ps), 1) if len(ps) >= 20 else None,
            round(sum(cs) / len(cs)) if len(cs) >= 8 else None]


def abfrage(api, hourly, start, ende):
    url = (f"{api}?latitude={','.join(str(p[0]) for p in GITTER)}"
           f"&longitude={','.join(str(p[1]) for p in GITTER)}"
           f"&hourly={hourly}&models={MODELL}&start_date={start.isoformat()}&end_date={ende.isoformat()}"
           f"&timezone=UTC&wind_speed_unit=ms")
    antwort = om.hole_json(url)
    return antwort if isinstance(antwort, list) else [antwort]


def setze(daten, tag, L, werte):
    if all(w is not None for w in werte):
        daten.setdefault(tag.isoformat(), {})[str(L)] = werte


def main():
    heute = datetime.now(timezone.utc).date()
    daten = json.loads(DATEI.read_text(encoding="utf-8")) if DATEI.exists() else {}
    stand = daten.pop("_stand", "")
    if stand == heute.isoformat():
        print("Strömung heute schon geladen.")
        return 0
    # Vergangene Tage (Previous Runs): beim ersten Mal 90 Tage, danach die letzten 5
    erster = heute - timedelta(days=RUECKWAERTS if not daten else 5)
    letzter = heute - timedelta(days=1)
    n = 0
    # je Vorlauf eine Anfrage (56 Punkte × 4 Größen, höchstens ~400 Einheiten, Grenze 600 je Minute)
    for i, L in enumerate((1, 2, 3)):
        if i:
            time.sleep(65)
        hourly = ",".join(f"{x}_previous_day{L}" for x in VARS)
        if not om.buche(om.einheiten(len(GITTER), len(VARS), (letzter - erster).days + 1), "Strömung"):
            continue
        antwort = abfrage("https://previous-runs-api.open-meteo.com/v1/forecast", hourly, erster, letzter)
        tag = erster
        while tag <= letzter:
            werte = [tagesmittel(x["hourly"]["time"], x["hourly"], tag, f"_previous_day{L}") for x in antwort]
            if all(w is not None for w in werte):
                setze(daten, tag, L, werte)
                n += 1
            tag += timedelta(days=1)
    time.sleep(2)
    # Kommende drei Tage aus dem aktuellen Lauf
    if not om.buche(om.einheiten(len(GITTER), len(VARS), 4), "Strömung"):
        return 0
    antwort = abfrage("https://api.open-meteo.com/v1/forecast", ",".join(VARS), heute, heute + timedelta(days=3))
    for L in (1, 2, 3):
        tag = heute + timedelta(days=L)
        werte = [tagesmittel(x["hourly"]["time"], x["hourly"], tag) for x in antwort]
        if all(w is not None for w in werte):
            setze(daten, tag, L, werte)
            n += 1
    ZIEL.mkdir(parents=True, exist_ok=True)
    grenze = (heute - timedelta(days=400)).isoformat()
    aus = {"_stand": heute.isoformat(), "_gitter": GITTER,
           **{k: daten[k] for k in sorted(daten) if k >= grenze and not k.startswith("_")}}
    DATEI.write_text(json.dumps(aus, separators=(",", ":")), encoding="utf-8")
    print(f"Strömung: {n} Tag/Vorlauf-Felder gespeichert, {len(aus) - 2} Tage in der Ablage")
    return 0


def fuer_stationen(stat_latlon):
    """Liefert eine Funktion (tag, vorlauf) -> Array (N, 4) mit u, v, Druck, tiefen Wolken je Station (oder None).
    Interpolation: inverse Distanz der vier nächsten Gitterpunkte."""
    import numpy as np
    if not DATEI.exists():
        return lambda tag, L: None
    daten = json.loads(DATEI.read_text(encoding="utf-8"))
    gitter = np.array(daten.get("_gitter") or GITTER, dtype=float)
    st = np.asarray(stat_latlon, dtype=float)
    dx = (st[:, None, 1] - gitter[None, :, 1]) * np.cos(np.radians(st[:, None, 0]))
    dy = st[:, None, 0] - gitter[None, :, 0]
    d = np.hypot(dx, dy)
    nah = np.argsort(d, 1)[:, :4]
    w = 1.0 / np.maximum(np.take_along_axis(d, nah, 1), 0.05) ** 2
    w /= w.sum(1, keepdims=True)

    def f(tag, L):
        werte = daten.get(tag.isoformat(), {}).get(str(L))
        if not werte:
            return None
        a = np.array([list(w) + [None] * (4 - len(w)) for w in werte], dtype=float)
        return (a[nah] * w[..., None]).sum(1)
    return f


if __name__ == "__main__":
    raise SystemExit(main())
