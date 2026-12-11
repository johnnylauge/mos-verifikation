"""Temporär: exportiert Messungen (KL + DUETT) für die Lauge-MOS-Entwicklung."""
import gzip, json
from concurrent.futures import ThreadPoolExecutor
import verifiziere as v
mos = v.lade_mosmix_stationen(); cdc = v.lade_cdc_stationen(); z = v.ordne_zu(cdc, mos)
with ThreadPoolExecutor(max_workers=8) as ex:
    beob = dict(ex.map(v.lade_beobachtung, z.keys()))
dz = v.duett_zuordnung(z.keys(), cdc)
with ThreadPoolExecutor(max_workers=8) as ex:
    sonne = dict(ex.map(v.lade_duett, dz.items()))
out = {}
for cid, b in beob.items():
    for t, w in b.items():
        if t >= "20260801":
            w = {k: x for k, x in w.items() if k != "sd"}
            out.setdefault(cid, {})[t] = w
    for t, x in sonne.get(cid, {}).items():
        if t >= "20260801":
            out.setdefault(cid, {}).setdefault(t, {})["sd"] = x
st = {c: cdc[c] for c in z}
with gzip.open("daten/_test/beob.json.gz", "wt") as f:
    json.dump({"beob": out, "stationen": st, "zuordnung": z}, f)
print(len(out), "Stationen")
