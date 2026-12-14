"""Ausgangslage für das Lauge-MOS: Was haben die DWD-Stationen heute (und an den Vortagen) gemessen?

Johnny: "Die Ausgangslage muss gut erfasst werden. Sonst ist es suchen im Dunkeln."

Je Station und Tag (UTC):
  tx   höchster Stundenwert 06–17 UTC (nur wenn 17 UTC schon gemessen ist)
  tn   tiefster Stundenwert 00–08 UTC (nur wenn 08 UTC schon gemessen ist)
  t17  Temperatur um 17 UTC (Ausgangspunkt für die kommende Nacht)

Quellen (frei, opendata.dwd.de):
  - Stundenwerte "recent" (TT_TU), über lauge_stunden.lade_messungen (Zwischenspeicher, 120 Tage)
  - 10-Minuten-Werte "now" (TT_10, volle Stunden) für den laufenden Tag

Ablage: daten/ist/JJJJ-MM.json (abgeschlossene Tage) und daten/ist/heute.json (laufender Tag).
Kein Blick in die Zukunft: Das Lauge-MOS nimmt für Tag D mit Vorlauf L nur den Ausgabetag D-L,
und dessen Werte gibt es erst, wenn die jeweilige Stunde gemessen ist.
"""
import io
import json
import time
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASIS = Path(__file__).resolve().parent
ZIEL = BASIS / "daten" / "ist"
NOW = ("https://opendata.dwd.de/climate_environment/CDC/observations_germany/climate/"
       "10_minutes/air_temperature/now/10minutenwerte_TU_{sid}_now.zip")
TX_STUNDEN = range(6, 18)
TN_STUNDEN = range(0, 9)


def _lies_now(roh):
    """{JJJJMMTTHH: t} aus einer 10-Minuten-Datei, nur volle Stunden."""
    out = {}
    zf = zipfile.ZipFile(io.BytesIO(roh))
    namen = [n for n in zf.namelist() if n.lower().startswith("produkt")]
    if not namen:
        return out
    zeilen = zf.read(namen[0]).decode("latin-1").splitlines()
    kopf = [k.strip() for k in zeilen[0].split(";")]
    i_t = kopf.index("MESS_DATUM")
    i_w = next(i for i, k in enumerate(kopf) if k in ("TT_10", "TT_TU"))
    for z in zeilen[1:]:
        p = z.split(";")
        if len(p) <= i_w:
            continue
        md = p[i_t].strip()
        if len(md) < 12 or md[10:12] != "00":
            continue
        try:
            w = float(p[i_w])
        except ValueError:
            continue
        if w > -998:
            out[md[:10]] = w
    return out


def lade_now(ids):
    def eins(sid):
        for i in range(3):
            try:
                req = urllib.request.Request(NOW.format(sid=sid), headers={"User-Agent": "mos-verifikation/1.0"})
                with urllib.request.urlopen(req, timeout=60) as r:
                    return sid, _lies_now(r.read())
            except Exception as e:  # noqa
                if getattr(e, "code", None) == 404:
                    return sid, {}
                time.sleep(3)
        return sid, {}

    with ThreadPoolExecutor(8) as ex:
        return {s: w for s, w in ex.map(eins, ids) if w}


def tageswerte(stunden, tag):
    """stunden: {JJJJMMTTHH: t} einer Station; tag: 'JJJJMMTT'. -> dict oder None."""
    w = lambda h: stunden.get(f"{tag}{h:02d}")  # noqa: E731
    out = {}
    tx = [w(h) for h in TX_STUNDEN if w(h) is not None]
    if w(17) is not None and len(tx) >= 10:
        out["tx"] = round(max(tx), 1)
        out["t17"] = round(w(17), 1)
    tn = [w(h) for h in TN_STUNDEN if w(h) is not None]
    if w(8) is not None and len(tn) >= 7:
        out["tn"] = round(min(tn), 1)
    return out or None


def aktualisiere(ids, jetzt=None, tage=100):
    """Legt die Ausgangslage der letzten `tage` Tage ab; Rückgabe: Anzahl Station-Tage."""
    jetzt = jetzt or datetime.now(timezone.utc)
    import lauge_stunden
    stunden = {s: dict(w) for s, w in lauge_stunden.lade_messungen(ids, jetzt).items()}
    try:
        now = lade_now(ids)
    except Exception as e:  # noqa
        print("Ausgangslage: 10-Minuten-Werte nicht verfügbar:", e)
        now = {}
    for s, w in now.items():
        ziel = stunden.setdefault(s, {})
        for k, x in w.items():
            ziel.setdefault(k, x)       # Stundenwerte (geprüft) haben Vorrang
    heute = jetzt.date()
    monate, laufend = {}, {}
    for i in range(tage, -1, -1):
        d = heute - timedelta(days=i)
        ds, kurz = d.isoformat(), d.strftime("%Y%m%d")
        werte = {s: x for s in sorted(stunden) if (x := tageswerte(stunden[s], kurz))}
        if not werte:
            continue
        if d == heute:
            laufend[ds] = werte
        else:
            monate.setdefault(ds[:7], {})[ds] = werte
    ZIEL.mkdir(parents=True, exist_ok=True)
    n = 0
    for monat, inhalt in monate.items():
        pfad = ZIEL / f"{monat}.json"
        alt = json.loads(pfad.read_text(encoding="utf-8")) if pfad.exists() else {}
        neu = {**alt, **inhalt}
        if neu != alt:
            pfad.write_text(json.dumps(neu, separators=(",", ":"), sort_keys=True), encoding="utf-8")
        n += sum(len(x) for x in inhalt.values())
    (ZIEL / "heute.json").write_text(json.dumps(laufend, separators=(",", ":"), sort_keys=True), encoding="utf-8")
    n_heute = sum(len(x) for x in laufend.values())
    print(f"Ausgangslage: {n} Station-Tage abgeschlossen, heute {n_heute} Stationen "
          f"(10-Minuten-Werte von {len(now)} Stationen)")
    return n + n_heute


def lies(ziel=None):
    """{datum 'JJJJ-MM-TT': {cdc_id: {"tx", "tn", "t17"}}} aus allen Dateien."""
    out = {}
    for pfad in sorted((ziel or ZIEL).glob("*.json")):
        try:
            out.update(json.loads(pfad.read_text(encoding="utf-8")))
        except ValueError:
            pass
    return out


if __name__ == "__main__":
    import sys
    aktualisiere(sys.argv[1:] or ["00403"])
