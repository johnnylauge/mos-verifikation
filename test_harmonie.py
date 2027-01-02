"""
Rücktest HARMONIE als weiteres Lokalmodell (Johnny 2.1.2027), nur zum Testen, speichert nichts im Repo.

1. Probe (2 Einheiten): Welche HARMONIE-Variante liefert Previous Runs (previous_day1) für Deutschland und seit wann?
   DMI HARMONIE AROME Europe (2 km) zuerst, sonst KNMI HARMONIE AROME Europe (5,5 km).
2. Nachladen der letzten bis zu 40 Tage, 5 Größen stündlich (~1.600 Einheiten, über om.buche).
3. Tageswerte: Lauge-MOS Vorlauf 1 ab 1.11. neu gerechnet, ohne und mit HARMONIE, MAE gegen die Messungen.
4. Stundenkurve: test_stunden.rechne ohne und mit HARMONIE (Temperatur).
"""
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone

import numpy as np

import sammle_openmeteo as om
import verifiziere as v

KANDIDATEN = [("dmi_harmonie_arome_europe", "HARMONIE"), ("knmi_harmonie_arome_europe", "HARMONIE")]
TAGE_MAX = int(os.environ.get("HARMONIE_TAGE", "40"))
heute = datetime.now(timezone.utc).date()

mos = v.lade_mosmix_stationen()
cdc = v.lade_cdc_stationen()
zu = v.ordne_zu(cdc, mos)
ids = sorted(zu)

# ---------------------------------------------------------------- 1. Probe
probe = [s for s in ("01550", "03730", "00433", "05792", "01975") if s in cdc]   # Garmisch, Oberstdorf, Berlin, Zugspitze, Hamburg
wahl = None
for kurz, name in KANDIDATEN:
    von = heute - timedelta(days=92)
    url = (f"{om.API}?latitude={','.join(str(cdc[s]['lat']) for s in probe)}"
           f"&longitude={','.join(str(cdc[s]['lon']) for s in probe)}"
           f"&hourly=temperature_2m_previous_day1&models={kurz}"
           f"&start_date={von.isoformat()}&end_date={(heute - timedelta(days=1)).isoformat()}&timezone=UTC")
    try:
        antwort = om.hole_json(url, versuche=2)
    except Exception as e:  # noqa
        print(f"Probe {kurz}: Fehler {e}")
        continue
    antwort = antwort if isinstance(antwort, list) else [antwort]
    erste = []
    for s, x in zip(probe, antwort):
        h = x.get("hourly", {})
        tage = sorted({t[:10] for t, w in zip(h.get("time", []), h.get("temperature_2m_previous_day1", [])) if w is not None})
        print(f"Probe {kurz} {s} ({cdc[s]['name']}): {len(tage)} Tage mit Werten, ab {tage[0] if tage else '-'}")
        erste.append(tage[0] if tage else None)
    if all(erste):
        wahl = (kurz, name, max(date.fromisoformat(e) for e in erste))
        break
if not wahl:
    print("Keine HARMONIE-Variante mit Previous Runs für alle Probeorte, Abbruch.")
    sys.exit(0)
kurz, name, ab = wahl
von = max(ab + timedelta(days=1), heute - timedelta(days=TAGE_MAX))
bis = heute - timedelta(days=1)
print(f"Gewählt: {kurz}, Previous Runs ab {ab}, lade {von} bis {bis}")

# ---------------------------------------------------------------- 2. Nachladen
import lauge_stunden as ls  # noqa: E402
hourly = [f"{x}_previous_day1" for x in om.VARS]
n_einh = om.einheiten(len(ids), len(hourly), (bis - von).days + 3)
if not om.buche(n_einh, "HARMONIE-Test"):
    print("Kontingent reicht nicht, Abbruch.")
    sys.exit(0)
print(f"Einheiten: {n_einh}")
neu, stunden, abgedeckt = {}, {}, 0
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
        if any(w is not None for w in (reihen.get("temperature_2m") or [])):
            abgedeckt += 1
        t = reihen.get("temperature_2m") or []
        for tt, w in zip(h.get("time", []), t):
            if w is not None and tt[:10] in {d.isoformat() for d in tage}:
                stunden.setdefault(tt[:10], {}).setdefault(sid, {})[int(tt[11:13])] = w
        for d in tage:
            w = om.tageswerte(h.get("time", []), reihen, d)
            if w:
                neu[(sid, d.isoformat())] = w
    time.sleep(max(1.0, len(block) / 600 * 60 * 1.1))
print(f"{name}: {abgedeckt} von {len(ids)} Stationen mit Werten, {len(neu)} Station-Tage")
# Lücken im Gebiet (Stationen ohne Werte)
fehlt = [s for s in ids if not any((s, d.isoformat()) in neu for d in tage)]
if fehlt:
    print("ohne Werte:", ", ".join(f"{s} {cdc[s]['name']}" for s in fehlt[:30]))
om.speichere(kurz, neu, 1)   # nur im Test-Läufer, wird nicht eingecheckt

# ---------------------------------------------------------------- 3. Tageswerte
import lauge_mos as lm  # noqa: E402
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
for var, mit in (("ohne", False), ("mit", True)):
    lm.EIN = ein0 + ([name] if mit else [])
    lm.OPENMETEO = {**om0, **({kurz: name} if mit else {})}
    t0 = time.time()
    _, ablage = lm.erzeuge(v, beob_l, zu, cdc, neu_rechnen=True, speichern=False, vorlauf=1)
    ergebnis[var] = ablage
    print(f"Lauge-MOS {var} {name}: {len(ablage)} Station-Tage, {time.time() - t0:.0f} s", flush=True)
    if mit:
        print("Gewichte mit HARMONIE:", lm.LETZTE_INFO.get("gewichte"))
lm.EIN, lm.OPENMETEO = ein0, om0
fc = lm.lade_vorhersagen(v, zu, 1)
print(f"\nTageswerte Vorlauf 1, {AB} bis {bis}, MAE (gleiche Station-Tage)")
print(f"{'Größe':6s} {'n':>6s} {'MOSMIX':>7s} {'AROME':>7s} {'HARMON':>7s} {'Lauge':>7s} {'Lauge+H':>7s}")
hm = {k: w for k, w in neu.items()}
for g in lm.GROESSEN:
    e = {k: [] for k in ("mos", "aro", "har", "ohne", "mit")}
    for (c, ds), r in ergebnis["mit"].items():
        d = lm._tag(ds)
        if d < AB or d > bis:
            continue
        o = beob_l.get(c, {}).get(d.strftime("%Y%m%d"), {}).get(g)
        r0 = ergebnis["ohne"].get((c, ds), {})
        w = {"mos": fc.get((c, ds), {}).get("MOSMIX", {}).get(g), "aro": fc.get((c, ds), {}).get("AROME", {}).get(g),
             "har": hm.get((c, ds), {}).get(g), "ohne": r0.get(g), "mit": r.get(g)}
        if o is None or any(x in (None, "") for x in w.values()):
            continue
        for k, x in w.items():
            e[k].append(abs(float(x) - o))
    if e["mit"]:
        print(f"{g:6s} {len(e['mit']):6d} " + " ".join(f"{np.mean(e[k]):7.3f}" for k in ("mos", "aro", "har", "ohne", "mit")), flush=True)

# ---------------------------------------------------------------- 4. Stundenkurve
import test_stunden as ts  # noqa: E402


def harmonie_felder(ids_, tage_):
    idx = {s: i for i, s in enumerate(ids_)}
    A = np.full((len(tage_), len(ids_), 24), np.nan)
    for k, d in enumerate(tage_):
        for sid, hs in stunden.get(d.isoformat(), {}).items():
            if sid in idx:
                for hh, w in hs.items():
                    A[k, idx[sid], hh] = w
    return A


_icon = ts.icon_felder
ts.icon_felder = lambda modell, ids_, cdc_, tage_: (harmonie_felder(ids_, tage_) if modell == name.lower()
                                                   else _icon(modell, ids_, cdc_, tage_))
ts.PRUEF_TAGE = (heute - AB).days
mess = ls.lade_messungen(sorted(s for s in zu if s in cdc))
erg = {}
for var, extra in (("ohne", []), ("mit", [name])):
    t0 = time.time()
    erg[var] = ts.rechne(v, zu, cdc, mess, extra, heute)
    print(f"Stunden {var}: {time.time() - t0:.0f} s", flush=True)
ids_s, _, _, Od, Md, _ = erg["ohne"]
tage_s = sorted(d for d in set(erg["ohne"][1]["mittel"]) & set(erg["mit"][1]["mittel"]) if d >= AB)
H = harmonie_felder(ids_s, tage_s)
print(f"\nStundenkurve {tage_s[0]} bis {tage_s[-1]}, MAE gegen TT_TU (gleiche Stationsstunden)")
reihen = {"MOSMIX": {d: Md[d] for d in tage_s}, name + " roh": {d: H[k] for k, d in enumerate(tage_s)}}
for var in ("ohne", "mit"):
    for g in ("mittel", "scharf", "mosmix"):
        reihen[f"Lauge {var} {name} ({g})"] = {d: erg[var][1][g][d] for d in tage_s}
    reihen[f"Stufe 1 {var} {name}"] = {d: erg[var][2][d] for d in tage_s}
hh = np.arange(24)
nacht = (hh >= 18) | (hh <= 6)
for nm, r in reihen.items():
    a = n = an = nn = 0.0
    for d in tage_s:
        m = np.isfinite(Od[d]) & np.all([np.isfinite(x[d]) for x in reihen.values()], 0)
        e = np.abs(r[d] - Od[d])
        a += e[m].sum(); n += m.sum()
        an += e[m & nacht[None]].sum(); nn += (m & nacht[None]).sum()
    print(f"{nm:34s} alle {a / n:.3f}  Nacht {an / nn:.3f}  (n={int(n)})")
print("Fertig")
