"""Rücktest (Johnny 18.12., erneut Mitte Januar, wenn MOSMIX länger im Archiv ist): Lernstufe auf MOSMIX (Variante "mos") gegen Modellmittel.
Rechnet Vorlauf 1 ab 1.11. neu (ohne zu speichern) und vergleicht 20.11. bis gestern mit den Messungen."""
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone

os.environ["LAUGE_MOS_GRUNDLAGE"] = "1"
import numpy as np  # noqa: E402

import verifiziere as v  # noqa: E402
import lauge_mos as lm  # noqa: E402

lm.START = date(2026, 11, 1)
AB = date(2026, 11, 20)

mos = v.lade_mosmix_stationen()
cdc = v.lade_cdc_stationen()
zu = v.ordne_zu(cdc, mos)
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
for cid, tage in sammle_txtn.lade().items():
    if cid in beob:
        for t, d in tage.items():
            beob[cid].setdefault(t, {}).update(d)
beob_l = lm.fenster_beob(beob)

t0 = datetime.now(timezone.utc)
erg, ablage = lm.erzeuge(sys.modules["verifiziere"] if "verifiziere" in sys.modules else v, beob_l, zu, cdc,
                         neu_rechnen=True, speichern=False, vorlauf=1)
print(f"Rechenzeit {(datetime.now(timezone.utc) - t0).seconds // 60} min, {len(ablage)} Station-Tage")
fc = lm.lade_vorhersagen(v, zu, 1)
heute = datetime.now(timezone.utc).date()
print(f"Vergleich {AB} bis {heute - timedelta(days=1)}, MAE (gleiche Station-Tage), Vorlauf 1")
print("Größe     n      MOSMIX  Mittel+Lern  MOSMIX+Lern  Lauge(Auswahl)")
for g in lm.GROESSEN:
    e = {k: [] for k in ("mosmix", "ohne", "mos", "lauge")}
    for (c, ds), r in ablage.items():
        d = lm._tag(ds)
        if d < AB or d >= heute:
            continue
        o = beob_l.get(c, {}).get(d.strftime("%Y%m%d"), {}).get(g)
        mm = fc.get((c, ds), {}).get("MOSMIX", {}).get(g)
        w = {"mosmix": mm, "ohne": r.get(f"ohne_wl_{g}"), "mos": r.get(f"mos_wl_{g}"), "lauge": r.get(g)}
        if o is None or any(x in (None, "") for x in w.values()):
            continue
        for k, x in w.items():
            e[k].append(abs(float(x) - o))
    if e["lauge"]:
        print(f"{g:8s} {len(e['lauge']):6d}  " + "  ".join(f"{np.mean(e[k]):10.3f}" for k in ("mosmix", "ohne", "mos", "lauge")))
print("Auswahl am letzten Tag (MAE der letzten 30 Tage):", lm.LETZTE_INFO.get("mosmix_genutzt"))
