"""
Rücktest Mischung Tageswert/Stundenkurve (Johnny 2.1.2027), nur zum Testen.
Lauge stündlich (Vorlauf 1, Stand live) an allen verfügbaren Tagen; Tmin/Tmax als Mischung
a·Lauge-Tageswert + (1−a)·Extrem der Stundenkurve, gegen Tx12/Tn12; Kurve um (1−a)… verschoben gegen TT_TU.
Getrennt nach erster und zweiter Hälfte, damit die Wahl des Anteils nicht nur auf denselben Tagen passt.
"""
import sys
import time
from datetime import datetime, timezone

import numpy as np

import lauge_stunden as ls
import test_stunden as ts
import verifiziere as v

ts.PRUEF_TAGE = 80
ANTEILE = (0.0, 0.3, 0.4, 0.5, 0.6, 0.7, 1.0)   # Anteil Lauge-Tageswert


def main():
    t0 = time.time()
    jetzt = datetime.now(timezone.utc)
    heute = jetzt.date()
    cdc = v.lade_cdc_stationen()
    zu = v.ordne_zu(cdc, v.lade_mosmix_stationen())
    mess = ls.lade_messungen(sorted(s for s in zu if s in cdc), jetzt)
    ids, P_all, S1, Od, Md, lt = ts.rechne(v, zu, cdc, mess, [], heute)
    txtn = ts.lade_txtn()
    for g in ("mittel", "mosmix"):
        P = P_all[g]
        tage = sorted(P)
        print(f"\nGrundlage {g}: {tage[0]} bis {tage[-1]} ({len(tage)} Tage)")
        haelften = {"1. Hälfte": tage[:len(tage) // 2], "2. Hälfte": tage[len(tage) // 2:], "alle": tage}
        kurven = {a: ts.verankern(ids, P, tage, lt, a) for a in ANTEILE}
        print(f"{'Teil':10s} {'a':>4s} {'Stunde':>7s} | {'Tn MAE':>7s} {'Tn Bias':>7s} {'Tx MAE':>7s} {'Tx Bias':>7s} {'n':>6s}")
        for teil, tt in haelften.items():
            for a in ANTEILE:
                # Stundenwerte der um (a) verschobenen Kurve (a=1: ganz auf den Tageswert)
                K = kurven[a]
                s_a = s_n = 0.0
                for d in tt:
                    m = np.isfinite(Od[d]) & np.isfinite(K[d]) & np.isfinite(P[d])
                    s_a += np.abs(K[d] - Od[d])[m].sum()
                    s_n += m.sum()
                en, ex = [], []
                for k, d in enumerate(tage):
                    if d not in tt or k == 0 or (d - tage[k - 1]).days != 1:
                        continue
                    vor = tage[k - 1]
                    for i, s in enumerate(ids):
                        mt, lz = txtn.get((s, d.strftime("%Y%m%d"))), lt.get((s, d.isoformat()))
                        if not mt or not lz:
                            continue
                        nk = np.concatenate([P[vor][i, 18:], P[d][i, :7]])
                        tk = P[d][i, 6:19]
                        if mt[1] is not None and np.isfinite(nk).sum() >= 10:
                            en.append(a * lz[1] + (1 - a) * np.nanmin(nk) - mt[1])
                        if mt[0] is not None and np.isfinite(tk).sum() >= 10:
                            ex.append(a * lz[0] + (1 - a) * np.nanmax(tk) - mt[0])
                en, ex = np.array(en), np.array(ex)
                print(f"{teil:10s} {a:4.1f} {s_a / s_n:7.3f} | {np.abs(en).mean():7.3f} {en.mean():+7.2f} "
                      f"{np.abs(ex).mean():7.3f} {ex.mean():+7.2f} {len(en):6d}", flush=True)
        # Nach Monaten, a = 0,5 gegen 1,0 (nur Tageswerte)
        print("Monat      Tn a=1  Tn a=.5  Tx a=1  Tx a=.5")
        for mon in sorted({d.strftime("%Y-%m") for d in tage}):
            r = {1.0: ([], []), 0.5: ([], [])}
            for k, d in enumerate(tage):
                if d.strftime("%Y-%m") != mon or k == 0 or (d - tage[k - 1]).days != 1:
                    continue
                vor = tage[k - 1]
                for i, s in enumerate(ids):
                    mt, lz = txtn.get((s, d.strftime("%Y%m%d"))), lt.get((s, d.isoformat()))
                    if not mt or not lz:
                        continue
                    nk = np.concatenate([P[vor][i, 18:], P[d][i, :7]])
                    tk = P[d][i, 6:19]
                    for a in r:
                        if mt[1] is not None and np.isfinite(nk).sum() >= 10:
                            r[a][0].append(abs(a * lz[1] + (1 - a) * np.nanmin(nk) - mt[1]))
                        if mt[0] is not None and np.isfinite(tk).sum() >= 10:
                            r[a][1].append(abs(a * lz[0] + (1 - a) * np.nanmax(tk) - mt[0]))
            if r[1.0][0]:
                print(f"{mon}    {np.mean(r[1.0][0]):6.3f}  {np.mean(r[0.5][0]):6.3f}  {np.mean(r[1.0][1]):6.3f}  {np.mean(r[0.5][1]):6.3f}")
    print(f"Fertig in {time.time() - t0:.0f} s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
