"""Niederschlagssumme 00–00 UTC je Station aus den DWD-Stundenwerten.

Johnny (17.12.): Tagesmitteltemperatur, Niederschlagssumme, Sonnenstunden und Spitzenböe
im Fenster 00–00 UTC verifizieren. Der Tageswert RSK aus KL gilt aber für 06–06 UTC.
Deshalb bilden wir die Messung selbst aus den Stundensummen:

  rr24  Summe der Stunden mit Ende 01:00 … 24:00 UTC des Tages D (24 von 24 Stunden nötig)
  rr06  Summe der Stunden mit Ende 07:00 UTC (D) … 06:00 UTC (D+1), nur zur Kontrolle gegen RSK

Quelle: CDC climate/hourly/precipitation/recent (frei, je Station eine Datei, Stand bis Vortag,
einmal täglich neu). Spalte R1 = Niederschlag der Stunde, die zum Zeitstempel MESS_DATUM (UTC) endet.

Ablage: daten/rr24/JJJJ-MM.csv.gz (station;datum;rr24;rr06), dazu stand.txt (Abrufdatum).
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
ZIEL = BASIS / "daten" / "rr24"
URL = ("https://opendata.dwd.de/climate_environment/CDC/observations_germany/climate/"
       "hourly/precipitation/recent/")
TAGE = 120            # so weit zurück werden Tagessummen gebildet (recent reicht weiter)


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


def summen(text, ab):
    """{JJJJMMTT: [rr24, rr06]} aus dem Inhalt einer Stationsdatei (produkt_rr_stunde_…)."""
    stunden = {}
    kopf = None
    for zeile in text.splitlines():
        t = [x.strip() for x in zeile.split(";")]
        if kopf is None:
            kopf = t
            i_t, i_r = kopf.index("MESS_DATUM"), kopf.index("R1")
            continue
        if len(t) <= max(i_t, i_r) or t[i_t] < ab:
            continue
        try:
            v = float(t[i_r])
        except ValueError:
            continue
        if v <= -998 or v < 0:
            continue
        stunden[datetime.strptime(t[i_t][:10], "%Y%m%d%H")] = v
    if not stunden:
        return {}
    erster, letzter = min(stunden).date(), max(stunden).date()
    aus = {}
    tag = erster
    while tag <= letzter:
        null = datetime(tag.year, tag.month, tag.day)

        def summe(a, b):
            s = [stunden.get(null + timedelta(hours=h)) for h in range(a, b + 1)]
            return None if any(x is None for x in s) else round(sum(s), 1)

        r24, r06 = summe(1, 24), summe(7, 30)
        if r24 is not None or r06 is not None:
            aus[tag.strftime("%Y%m%d")] = [r24, r06]
        tag += timedelta(days=1)
    return aus


def datei_summen(roh, ab):
    zf = zipfile.ZipFile(io.BytesIO(roh))
    name = [n for n in zf.namelist() if n.startswith("produkt")][0]
    return summen(zf.read(name).decode("latin-1"), ab)


def lade():
    """{cdc_id: {JJJJMMTT: {"rr24": .., "rr06": ..}}} aus der Ablage."""
    werte = {}
    for pfad in sorted(ZIEL.glob("*.csv.gz")):
        with gzip.open(pfad, "rt", encoding="utf-8") as f:
            for r in csv.DictReader(f, delimiter=";"):
                d = werte.setdefault(r["station"], {}).setdefault(r["datum"], {})
                for g in ("rr24", "rr06"):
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
        print("Niederschlag 00–00 UTC: Verzeichnis nicht erreichbar")
        return
    dateien = {m.group(2): m.group(1) for m in
               re.finditer(r'href="([^"]*_(\d{5})_akt\.zip)"', liste.decode("latin-1"))}
    gesucht = [s for s in ids if s in dateien]
    ab = (jetzt - timedelta(days=TAGE + 1)).strftime("%Y%m%d%H")

    def eins(sid):
        roh = hole(URL + dateien[sid])
        if not roh:
            return sid, {}
        try:
            return sid, datei_summen(roh, ab)
        except Exception as e:  # noqa
            print(f"Niederschlag 00–00 UTC: {sid} nicht lesbar: {e}")
            return sid, {}

    t0 = time.time()
    with ThreadPoolExecutor(8) as ex:
        neu = dict(ex.map(eins, gesucht))
    alt = lade()
    for sid, tage in neu.items():
        for tag, (r24, r06) in tage.items():
            d = alt.setdefault(sid, {}).setdefault(tag, {})
            if r24 is not None:
                d["rr24"] = r24
            if r06 is not None:
                d["rr06"] = r06
    monate = {}
    for sid, tage in alt.items():
        for tag, d in tage.items():
            if d:
                monate.setdefault(tag[:6], []).append((sid, tag, d.get("rr24"), d.get("rr06")))
    ZIEL.mkdir(parents=True, exist_ok=True)
    for monat, zeilen in monate.items():
        pfad = ZIEL / f"{monat[:4]}-{monat[4:]}.csv.gz"
        with open(pfad, "wb") as roh, gzip.GzipFile(fileobj=roh, mode="wb", mtime=0) as gz:
            text = io.TextIOWrapper(gz, encoding="utf-8", newline="")
            w = csv.writer(text, delimiter=";")
            w.writerow(["station", "datum", "rr24", "rr06"])
            for z in sorted(zeilen):
                w.writerow([z[0], z[1], "" if z[2] is None else z[2], "" if z[3] is None else z[3]])
            text.flush()
            text.detach()
    stand.write_text(heute + "\n")
    print(f"Niederschlag 00–00 UTC: {len(gesucht)} von {len(ids)} Stationen mit Stundenwerten, "
          f"{sum(1 for t in neu.values() if t)} gelesen in {time.time() - t0:.0f} s")
