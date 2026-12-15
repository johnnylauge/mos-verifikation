"""Höchstwert 06–18 UTC und Tiefstwert 18–06 UTC je Station aus den 10-Minuten-Extremwerten des DWD.

Johnny: "Können wir bei der Auswertung der Temperatur neben dem Tageswert auf die Tx zw 6 und 18 utc
und die TN von 18 bis 6 utc zusätzlich auswerten?"

Die Tageswerte (KL: TXK, TNK) gelten für den ganzen Tag. Die Vorhersagen (MOSMIX TX/TN, ICON, Lauge-MOS)
meinen aber 06–18 bzw. 18–06 UTC. Für einen fairen Vergleich bilden wir die Messung im selben Fenster:

  tx12  größter TX_10 mit Zeitstempel 06:10 … 18:00 UTC des Tages D
  tn12  kleinster TN_10 mit Zeitstempel 18:10 UTC (D-1) … 06:00 UTC (D)

Quelle: CDC 10_minutes/extreme_temperature/recent (frei, je Station eine Datei, Stand bis Vortag,
einmal täglich neu). Ein 10-Minuten-Wert gilt für das Intervall davor (t-10 min, t].
Ein Fenster zählt nur, wenn mindestens 90 % der 72 Werte da sind.

Ablage: daten/txtn/JJJJ-MM.csv.gz (station;datum;tx12;tn12), dazu stand.txt (Abrufdatum).
"""
import csv
import gzip
import io
import re
import time
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASIS = Path(__file__).resolve().parent
ZIEL = BASIS / "daten" / "txtn"
URL = ("https://opendata.dwd.de/climate_environment/CDC/observations_germany/climate/"
       "10_minutes/extreme_temperature/recent/")
TAGE = 120            # so weit zurück werden Fenster gebildet (recent reicht weiter)
MIN_WERTE = 65        # von 72 Zehn-Minuten-Werten je 12-h-Fenster


def hole(url, versuche=3):
    for i in range(versuche):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "mos-verifikation/1.0"})
            with urllib.request.urlopen(req, timeout=120) as r:
                return r.read()
        except Exception as e:  # noqa
            if getattr(e, "code", None) == 404:
                return None
            time.sleep(3 * (i + 1))
    return None


def fenster(roh, ab):
    """{JJJJMMTT: [tx12, tn12]} aus einer Stationsdatei."""
    zf = zipfile.ZipFile(io.BytesIO(roh))
    name = [n for n in zf.namelist() if n.startswith("produkt")][0]
    tx, tn = {}, {}
    kopf = None
    for zeile in zf.read(name).decode("latin-1").splitlines():
        t = [x.strip() for x in zeile.split(";")]
        if kopf is None:
            kopf = t
            i_t, i_x, i_n = kopf.index("MESS_DATUM"), kopf.index("TX_10"), kopf.index("TN_10")
            continue
        if len(t) <= max(i_x, i_n) or t[i_t] < ab:
            continue
        zeit = datetime.strptime(t[i_t], "%Y%m%d%H%M")
        # Fensterzuordnung über den Beginn des Intervalls (t - 10 min)
        beginn = zeit - timedelta(minutes=10)
        h = beginn.hour
        if 6 <= h < 18:
            ziel, tag, spalte, wahl = tx, beginn.date(), i_x, max
        else:
            ziel, tag, spalte = tn, (beginn + timedelta(hours=6)).date(), i_n
            wahl = min
        try:
            v = float(t[spalte])
        except ValueError:
            continue
        if v <= -998:
            continue
        a = ziel.get(tag)
        ziel[tag] = [v, 1] if a is None else [wahl(a[0], v), a[1] + 1]
    aus = {}
    for tag in set(tx) | set(tn):
        x, n = tx.get(tag), tn.get(tag)
        aus[tag.strftime("%Y%m%d")] = [x[0] if x and x[1] >= MIN_WERTE else None,
                                       n[0] if n and n[1] >= MIN_WERTE else None]
    return aus


def lade():
    """{cdc_id: {JJJJMMTT: {"tx12": .., "tn12": ..}}} aus der Ablage."""
    werte = {}
    for pfad in sorted(ZIEL.glob("*.csv.gz")):
        with gzip.open(pfad, "rt", encoding="utf-8") as f:
            for r in csv.DictReader(f, delimiter=";"):
                d = werte.setdefault(r["station"], {}).setdefault(r["datum"], {})
                for g in ("tx12", "tn12"):
                    if r.get(g) not in (None, ""):
                        d[g] = float(r[g])
    return werte


def aktualisiere(ids, jetzt=None):
    """Einmal am Tag (ab 09 UTC, dann hat recent den Vortag) alle Stationen neu einlesen."""
    jetzt = jetzt or datetime.now(timezone.utc)
    stand = ZIEL / "stand.txt"
    heute = jetzt.date().isoformat()
    if stand.exists() and stand.read_text().strip() == heute:
        return
    if jetzt.hour < 9 and stand.exists():
        return
    liste = hole(URL)
    if not liste:
        print("Tx/Tn 12 h: Verzeichnis nicht erreichbar")
        return
    dateien = {m.group(2): m.group(1) for m in
               re.finditer(r'href="([^"]*_(\d{5})_akt\.zip)"', liste.decode("latin-1"))}
    gesucht = [s for s in ids if s in dateien]
    ab = (jetzt - timedelta(days=TAGE + 1)).strftime("%Y%m%d%H%M")

    def eins(sid):
        roh = hole(URL + dateien[sid])
        if not roh:
            return sid, {}
        try:
            return sid, fenster(roh, ab)
        except Exception as e:  # noqa
            print(f"Tx/Tn 12 h: {sid} nicht lesbar: {e}")
            return sid, {}

    t0 = time.time()
    with ThreadPoolExecutor(8) as ex:
        neu = dict(ex.map(eins, gesucht))
    alt = lade()
    for sid, tage in neu.items():
        for tag, (x, n) in tage.items():
            d = alt.setdefault(sid, {}).setdefault(tag, {})
            if x is not None:
                d["tx12"] = x
            if n is not None:
                d["tn12"] = n
    # monatsweise schreiben
    monate = {}
    for sid, tage in alt.items():
        for tag, d in tage.items():
            if d:
                monate.setdefault(tag[:6], []).append((sid, tag, d.get("tx12"), d.get("tn12")))
    ZIEL.mkdir(parents=True, exist_ok=True)
    for monat, zeilen in monate.items():
        pfad = ZIEL / f"{monat[:4]}-{monat[4:]}.csv.gz"
        with open(pfad, "wb") as roh, gzip.GzipFile(fileobj=roh, mode="wb", mtime=0) as gz:
            text = io.TextIOWrapper(gz, encoding="utf-8", newline="")
            w = csv.writer(text, delimiter=";")
            w.writerow(["station", "datum", "tx12", "tn12"])
            for z in sorted(zeilen):
                w.writerow([z[0], z[1], "" if z[2] is None else z[2], "" if z[3] is None else z[3]])
            text.flush()
            text.detach()
    stand.write_text(heute + "\n")
    print(f"Tx/Tn 12 h: {len(neu)} von {len(ids)} Stationen in {time.time() - t0:.0f} s")
