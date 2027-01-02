"""
Rücktest HARMONIE-Wolken (Johnny 2.1.2027, einmalig, vorübergehend), speichert nichts im Repo.
Wartet im Workflow, bis der feste Eingang des Tages da ist. Holt 40 Tage HARMONIE (Previous Runs, 5 Größen + 4 Wolken-
größen = 1 Einheit je Station und 14 Tage, ~1.600 Einheiten) und rechnet das Lauge-MOS Vorlauf 1 dreimal:
ohne HARMONIE, mit HARMONIE ohne Wolken, mit HARMONIE und seinen Wolken (Nacht/Tag, gesamt, tief, mittel/hoch).
"""
import csv
import gzip
import os

import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone

import numpy as np

import sammle_openmeteo as om
import sammle_wolken as sw
import verifiziere as v

kurz, name = "dmi_harmonie_arome_europe", "HARMONIE"
TAGE_MAX = int(os.environ.get("HARMONIE_TAGE", "40"))
heute = datetime.now(timezone.utc).date()
mos = v.lade_mosmix_stationen()
cdc = v.lade_cdc_stationen()
zu = v.ordne_zu(cdc, mos)
ids = sorted(zu)
von = heute - timedelta(days=TAGE_MAX)
bis = heute - timedelta(days=1)
WV = ["cloud_cover", "cloud_cover_low", "cloud_cover_mid", "cloud_cover_high"]
hourly = [f"{x}_previous_day1" for x in om.VARS + WV]
n_einh = om.einheiten(len(ids), len(hourly), (bis - von).days + 3)
print(f"Einheiten: {n_einh}")
neu = {}
tage = [von + timedelta(days=k) for k in range((bis - von).days + 1)]
for b in range(0, len(ids), 50):
    block = ids[b:b + 50]
    url = (f"{om.API}?latitude={','.join(str(cdc[i]['lat']) for i in block)}"
           f"&longitude={','.join(str(cdc[i]['lon']) for i in block)}"
           f"&elevation={','.join(str(cdc[i]['hoehe']) for i in block)}"
           f"&hourly={','.join(hourly)}&models={kurz}"
           f"&start_date={(von - timedelta(days=1)).isoformat()}&end_date={heute.isoformat()}&timezone=UTC&wind_speed_unit=ms")
    antwort = om.hole_json(url)
    for sid, x in zip(block, antwort if isinstance(antwort, list) else [antwort]):
        h = x.get("hourly", {})
        reihen = {g: h.get(f"{g}_previous_day1") for g in om.VARS}
        for d in tage:
            w = om.tageswerte(h.get("time", []), reihen, d)
            wk = sw.tageswolken(h.get("time", []), h, d, "_previous_day1")
            if w:
                if wk:
                    w.update({k: x_ for k, x_ in zip(["n_nacht", "n_tag", "nl_nacht", "nl_tag", "nmh_nacht", "nmh_tag"], wk)
                              if x_ is not None})
                neu[(sid, d.isoformat())] = w
    time.sleep(max(1.0, len(block) / 600 * 60 * 1.1))
print(f"{name}: {len(neu)} Station-Tage, davon mit Wolken {sum('n_tag' in w for w in neu.values())}")

import lauge_mos as lm  # noqa: E402
lm.MISCHUNG = False
assert ["n_nacht", "n_tag", "nl_nacht", "nl_tag", "nmh_nacht", "nmh_tag"] == lm.WOLKEN


def schreibe(ordner, mit_wolken):
    felder = om.GROESSEN + (lm.WOLKEN if mit_wolken else [])
    monate = {}
    for (sid, ds), w in neu.items():
        monate.setdefault(ds[:7], []).append((sid, ds, w))
    (om.ZIEL / ordner).mkdir(parents=True, exist_ok=True)
    for monat, zeilen in monate.items():
        with gzip.open(om.ZIEL / ordner / f"{monat}.csv.gz", "wt", newline="", encoding="utf-8") as f:
            wr = csv.DictWriter(f, fieldnames=["station", "datum"] + felder, delimiter=";")
            wr.writeheader()
            for sid, ds, w in sorted(zeilen):
                wr.writerow({"station": sid, "datum": ds, **{g: ("" if w.get(g) is None else f"{w[g]:.2f}") for g in felder}})


schreibe("harmonie_ohne", False)
schreibe("harmonie_wolken", True)

# ---------------------------------------------------------------- 3. Tageswerte
lm.START = date(2026, 11, 1)
AB = von + timedelta(days=10)    # Einlaufzeit für Bias und Gewicht
with ThreadPoolExecutor(max_workers=8) as ex:
    beob = dict(ex.map(v.lade_beobachtung, zu.keys()))
try:
    dz = v.duett_zuordnung(zu.keys(), cdc)
    with ThreadPoolExecutor(max_workers=8) as ex:
        sonne = dict(ex.map(v.lade_duett, dz.items()))
    for cid, b in beob.items():
        for t in b:
            b[t].pop("sd", None)
        for t, x in sonne.get(cid, {}).items():
            b.setdefault(t, {})["sd"] = x
except Exception as e:  # noqa
    print("DUETT:", e)
import sammle_txtn  # noqa: E402
sammle_txtn.aktualisiere(sorted(zu))
for cid, tg in sammle_txtn.lade().items():
    if cid in beob:
        for t, d in tg.items():
            beob[cid].setdefault(t, {}).update(d)
beob_l = lm.fenster_beob(beob)

ergebnis = {}
ein0, om0 = list(lm.EIN), dict(lm.OPENMETEO)
for var, ordner in (("ohne", None), ("mit", "harmonie_ohne"), ("wolken", "harmonie_wolken")):
    lm.EIN = ein0 + ([name] if ordner else [])
    lm.OPENMETEO = {**om0, **({ordner: name} if ordner else {})}
    t0 = time.time()
    _, ablage = lm.erzeuge(v, beob_l, zu, cdc, neu_rechnen=True, speichern=False, vorlauf=1)
    ergebnis[var] = ablage
    print(f"Lauge-MOS {var}: {len(ablage)} Station-Tage, {time.time() - t0:.0f} s", flush=True)
    if ordner:
        print(f"Gewichte ({var}):", lm.LETZTE_INFO.get("gewichte"))
lm.EIN, lm.OPENMETEO = ein0, om0
fc = lm.lade_vorhersagen(v, zu, 1)
print(f"\nTageswerte Vorlauf 1, {AB} bis {bis}, MAE (gleiche Station-Tage)")
print(f"{'Größe':6s} {'n':>6s} {'ohne H':>7s} {'mit H':>7s} {'H+Wolk':>7s}   Tmin/sd in trüben (H n_nacht/n_tag >= 85) und klaren (<= 30) Fällen")
for g in lm.GROESSEN:
    e = {k: [] for k in ergebnis}
    et = {k: [] for k in ergebnis}
    ek = {k: [] for k in ergebnis}
    for (c, ds), r in ergebnis["wolken"].items():
        d = lm._tag(ds)
        if d < AB or d > bis:
            continue
        o = beob_l.get(c, {}).get(d.strftime("%Y%m%d"), {}).get(g)
        w = {k: ergebnis[k].get((c, ds), {}).get(g) for k in ergebnis}
        if o is None or any(x in (None, "") for x in w.values()):
            continue
        nn = neu.get((c, ds), {}).get("n_nacht" if g == "tmin" else "n_tag")
        for k, x in w.items():
            e[k].append(abs(float(x) - o))
            if nn is not None and nn >= 85:
                et[k].append(abs(float(x) - o))
            if nn is not None and nn <= 30:
                ek[k].append(abs(float(x) - o))
    if e["ohne"]:
        z = f"{g:6s} {len(e['ohne']):6d} " + " ".join(f"{np.mean(e[k]):7.3f}" for k in ergebnis)
        if et["ohne"]:
            z += f"   trüb n={len(et['ohne'])}: " + " ".join(f"{np.mean(et[k]):.3f}" for k in ergebnis)
        if ek["ohne"]:
            z += f"   klar n={len(ek['ohne'])}: " + " ".join(f"{np.mean(ek[k]):.3f}" for k in ergebnis)
        print(z, flush=True)
print("Fertig")
