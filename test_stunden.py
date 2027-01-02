"""
Rücktest Lauge-MOS stündlich (Temperatur), nur zum Testen (Johnny 2.1.2027: Stundenkurve passt nicht zu Tmin/Tmax).

Varianten (Vorlauf 1, streng ohne Blick in die Zukunft, wie lauge_stunden.rechne):
  jetzt      MOSMIX + ECMWF-IFS/AIFS + GFS + UKMO + AROME + ALADIN (Stand live)
  +D2        zusätzlich ICON-D2 (06-UTC-Lauf vom Vortag, Höhenkorrektur 0,65 K/100 m)
  +D2+EU     zusätzlich ICON-D2 und ICON-EU
Jeweils nachträglich an den Lauge-Tageswerten (Tmax 06–18, Tmin 18–06 UTC) verankert: 0 %, 50 %, 100 %
(wie die Kurve „aus den Tageswerten“: Verschiebung am Extrem, dazwischen linear).

Gewertet gegen DWD-Stundenmessungen (TT_TU) und gegen Tx12/Tn12 (daten/txtn). Kein Open-Meteo-Abruf.
Schreibt nichts ins Archiv, gibt nur Zahlen aus.
"""
import csv
import gzip
import os
import sys
import time
from datetime import date, datetime, timedelta, timezone

import numpy as np

import lauge_stunden as ls

L = 1
PRUEF_TAGE = int(os.environ.get("PRUEF_TAGE", "28"))


def icon_felder(modell, ids, cdc, tage):
    """(T, N, 24) ICON-T_2M in °C aus dem 06-UTC-Lauf vom Vortag."""
    import verifiziere as v
    hoehen = v.lade_icon_hoehen(modell)
    idx = {s: i for i, s in enumerate(ids)}
    A = np.full((len(tage), len(ids), 24), np.nan)
    for k, d in enumerate(tage):
        lauf = d - timedelta(days=L)
        pfad = ls.DATEN / modell / f"{modell.upper()}_{lauf.strftime('%Y%m%d')}06.csv.gz"
        if not pfad.exists():
            continue
        with gzip.open(pfad, "rt", encoding="utf-8") as f:
            for r in csv.DictReader(f, delimiter=";"):
                i = idx.get(r["station"])
                if i is None or r.get("T_2M") in (None, "") or r["zeit"][:10] != d.isoformat():
                    continue
                A[k, i, int(r["zeit"][11:13])] = float(r["T_2M"]) - 273.15 + 0.0065 * hoehen.get(r["station"], 0.0)
    return A


def rechne(v, zuordnung, cdc, mess, extra, heute):
    ids = sorted(s for s in zuordnung if s in cdc)
    N = len(ids)
    erster = heute - timedelta(days=ls.RUECKWAERTS + 5)
    letzter = heute - timedelta(days=1)
    tage = [erster + timedelta(days=k) for k in range((letzter - erster).days + 1)]
    T = len(tage)
    ein = ls.EIN + ls.LOKAL_MODELLE + list(extra)
    F = np.full((T, len(ein), N, 24), np.nan)
    F[:, 0] = ls.mosmix_stunden(v, zuordnung, ids, L, tage)
    F[:, 1:len(ls.EIN)] = ls.om_felder(ids, L, tage)
    F[:, len(ls.EIN):len(ls.EIN) + 2] = ls.lokal_felder(ids, tage)
    for j, m in enumerate(extra):
        F[:, len(ls.EIN) + 2 + j] = icon_felder(m.lower(), ids, cdc, tage)
    O = np.full((T, N, 24), np.nan)
    for i, sid in enumerate(ids):
        m = mess.get(sid, {})
        for k, d in enumerate(tage):
            p = d.strftime("%Y%m%d")
            for hh in range(24):
                w = m.get(f"{p}{hh:02d}")
                if w is not None:
                    O[k, i, hh] = w
    stat = np.array([[cdc[s]["hoehe"], cdc[s]["lat"], cdc[s]["lon"]] for s in ids])
    lt = ls.lauge_tageswerte(ids, L)
    ged = ls.Gedaechtnis(len(ein), N)
    GRUND = ("mittel", "scharf", "mosmix")
    X_all = {g: [None] * T for g in GRUND}
    y_all = {g: [None] * T for g in GRUND}
    modell, gelernt_an = {g: None for g in GRUND}, -99
    P_all = {g: {} for g in GRUND}
    S1 = {}
    for k, d in enumerate(tage):
        ged.altern()
        if k >= L + 1:
            ged.lernen(F[k - L - 1], O[k - L - 1])
        B, Q, W = ged.korrektur()
        if not np.isfinite(F[k]).any():
            continue
        C, S, streu = ls.stufe1(F[k], B, Q, W)
        _, S3, _ = ls.stufe1(F[k], B, Q, W, hoch=3.0)
        basis = {"mittel": S, "scharf": S3, "mosmix": np.where(np.isfinite(F[k, 0]), F[k, 0], S3)}
        tx = np.array([lt.get((s, d.isoformat()), (np.nan, np.nan))[0] for s in ids])
        tn = np.array([lt.get((s, d.isoformat()), (np.nan, np.nan))[1] for s in ids])
        for g, Sg in basis.items():
            X_all[g][k] = ls.merkmale(Sg, streu, C, stat, tx, tn, d)
            y_all[g][k] = (O[k] - Sg).reshape(-1)
        if d < heute - timedelta(days=PRUEF_TAGE + 1):
            continue
        lern = [j for j in range(max(0, k - L - 60), k - L) if X_all["mittel"][j] is not None]
        if len(lern) < ls.MIN_LERNTAGE:
            continue
        neu_lernen = k - gelernt_an >= 3 or all(m is None for m in modell.values())
        for g, Sg in basis.items():
            if neu_lernen:
                modell[g] = ls.lerne(np.concatenate([X_all[g][j] for j in lern]),
                                     np.concatenate([y_all[g][j] for j in lern]))
            Pg = Sg.copy()
            ok = np.isfinite(X_all[g][k][:, 0])
            if modell[g] is not None and ok.any():
                p = Pg.reshape(-1)
                p[ok] = p[ok] + modell[g].predict(X_all[g][k][ok])
                Pg = p.reshape(N, 24)
            P_all[g][d] = Pg
        S1[d] = S
        if neu_lernen:
            gelernt_an = k
    Od = {d: O[k] for k, d in enumerate(tage)}
    Md = {d: F[k, 0] for k, d in enumerate(tage)}
    return ids, P_all, S1, Od, Md, lt


def verankern(ids, P, tage, lt, anteil):
    """P {tag: (N,24)} -> verankerte Kopie (zusammenhängende Reihe, wie prognose_stunden)."""
    N = len(ids)
    reihe = np.concatenate([P[d] for d in tage], 1)          # (N, 24*T)
    aus = reihe.copy()
    for i, s in enumerate(ids):
        anker = []
        for k, d in enumerate(tage):
            tx, tn = lt.get((s, d.isoformat()), (None, None))
            for w, a, art in ((tn, k * 24 - 6, "min"), (tx, k * 24 + 6, "max")):
                if w is None:
                    continue
                ii = [j for j in range(max(a, 0), min(a + 13, reihe.shape[1])) if np.isfinite(reihe[i, j])]
                if len(ii) < 10:
                    continue
                j0 = (max if art == "max" else min)(ii, key=lambda j: reihe[i, j])
                anker.append((j0, (w - reihe[i, j0]) * anteil))
        if not anker:
            continue
        anker.sort()
        xs = np.array([a for a, _ in anker], float)
        ys = np.array([b for _, b in anker])
        aus[i] = reihe[i] + np.interp(np.arange(reihe.shape[1]), xs, ys)
    return {d: aus[:, k * 24:(k + 1) * 24] for k, d in enumerate(tage)}


def lade_txtn():
    out = {}
    for p in sorted((ls.DATEN / "txtn").glob("*.csv.gz")):
        with gzip.open(p, "rt", encoding="utf-8") as f:
            for r in csv.DictReader(f, delimiter=";"):
                out[(r["station"], r["datum"])] = (float(r["tx12"]) if r["tx12"] else None,
                                                   float(r["tn12"]) if r["tn12"] else None)
    return out


def main():
    import verifiziere as v
    t0 = time.time()
    jetzt = datetime.now(timezone.utc)
    heute = jetzt.date()
    mos = v.lade_mosmix_stationen()
    cdc = v.lade_cdc_stationen()
    zuordnung = v.ordne_zu(cdc, mos)
    ids_all = sorted(s for s in zuordnung if s in cdc)
    mess = ls.lade_messungen(ids_all, jetzt)
    print(f"{len(zuordnung)} Stationen, Messungen von {len(mess)}", flush=True)
    varianten = {"jetzt": [], "+D2": ["ICON-D2"], "+D2+EU": ["ICON-D2", "ICON-EU"]}
    erg = {}
    for name, extra in varianten.items():
        t1 = time.time()
        erg[name] = rechne(v, zuordnung, cdc, mess, extra, heute)
        print(f"Variante {name}: {time.time() - t1:.0f} s", flush=True)
    ids, _, _, Od, Md, lt = erg["jetzt"]
    tage = sorted(set.intersection(*[set(e[1]["mittel"]) for e in erg.values()]))
    # ICON-D2 gibt es erst ab 8.12. im Archiv
    tage = [d for d in tage if d >= date(2026, 12, 10)]
    print(f"Prüftage {tage[0]} bis {tage[-1]} ({len(tage)})")
    txtn = lade_txtn()
    reihen = {"MOSMIX (Stunde)": {d: Md[d] for d in tage}}
    for name, (_, P_all, S1, _, _, _) in erg.items():
        reihen[f"{name} Stufe 1"] = {d: S1[d] for d in tage}
        for g in ("mittel", "scharf", "mosmix"):
            reihen[f"{name} {g}"] = {d: P_all[g][d] for d in tage}
    # Kurve „aus den Tageswerten“ (MOSMIX-Form, Live-Fallback)
    reihen["MOSMIX-Form 100 %"] = verankern(ids, reihen["MOSMIX (Stunde)"], tage, lt, 1.0)
    for name in varianten:
        for g in ("mittel", "scharf", "mosmix"):
            for a in (0.5, 1.0):
                reihen[f"{name} {g} verankert {int(a * 100)} %"] = verankern(ids, reihen[f"{name} {g}"], tage, lt, a)
    # gemeinsame Maske
    maske = {d: np.isfinite(Od[d]) & np.all([np.isfinite(r[d]) for r in reihen.values()], 0) for d in tage}
    hh = np.arange(24)
    nacht = (hh >= 18) | (hh <= 6)
    print("\nMAE stündlich gegen TT_TU (gleiche Stationsstunden)")
    print(f"{'Reihe':40s} {'alle':>6s} {'Nacht':>6s} {'Tag':>6s} {'Bias':>6s} | {'Tn-Fehl':>7s} {'Tn-Bias':>7s} {'Tx-Fehl':>7s} {'Tx-Bias':>7s} {'|K-Tn|':>7s}")
    zeilen = []
    for name, r in reihen.items():
        a = n = an = nn = ad = nd = b = 0.0
        tn_e, tx_e, kart = [], [], []
        for d in tage:
            o, m = Od[d], maske[d]
            e = r[d] - o
            a += np.abs(e[m]).sum(); n += m.sum(); b += e[m].sum()
            mn = m & nacht[None]; an += np.abs(e[mn]).sum(); nn += mn.sum()
            md = m & ~nacht[None]; ad += np.abs(e[md]).sum(); nd += md.sum()
        # Extremwerte der Kurve gegen Tx12/Tn12 und gegen die Karte (Lauge-Tageswerte)
        for k, d in enumerate(tage[1:], 1):
            vor = tage[k - 1]
            if (d - vor).days != 1:
                continue
            for i, s in enumerate(ids):
                nachtk = np.concatenate([r[vor][i, 18:], r[d][i, :7]])
                tagk = r[d][i, 6:19]
                mt = txtn.get((s, d.strftime("%Y%m%d")))
                lz = lt.get((s, d.isoformat()))
                if mt and mt[1] is not None and np.isfinite(nachtk).sum() >= 10:
                    tn_e.append(np.nanmin(nachtk) - mt[1])
                if mt and mt[0] is not None and np.isfinite(tagk).sum() >= 10:
                    tx_e.append(np.nanmax(tagk) - mt[0])
                if lz and np.isfinite(nachtk).sum() >= 10:
                    kart.append(abs(np.nanmin(nachtk) - lz[1]))
        tn_e, tx_e = np.array(tn_e), np.array(tx_e)
        zeilen.append((a / n, name))
        print(f"{name:40s} {a / n:6.3f} {an / nn:6.3f} {ad / nd:6.3f} {b / n:+6.2f} | {np.abs(tn_e).mean():7.3f} {tn_e.mean():+7.2f} "
              f"{np.abs(tx_e).mean():7.3f} {tx_e.mean():+7.2f} {np.mean(kart):7.2f}", flush=True)
    # Lauge-Tageswerte selbst gegen Tx12/Tn12 (Vergleich)
    tn_e, tx_e = [], []
    for d in tage[1:]:
        for s in ids:
            mt, lz = txtn.get((s, d.strftime("%Y%m%d"))), lt.get((s, d.isoformat()))
            if mt and lz:
                if mt[1] is not None:
                    tn_e.append(lz[1] - mt[1])
                if mt[0] is not None:
                    tx_e.append(lz[0] - mt[0])
    print(f"{'Lauge-Tageswerte (Karte)':40s} {'':6s} {'':6s} {'':6s} {'':6s} | {np.mean(np.abs(tn_e)):7.3f} {np.mean(tn_e):+7.2f} "
          f"{np.mean(np.abs(tx_e)):7.3f} {np.mean(tx_e):+7.2f}")
    print("\nBeste 8 stündlich:")
    for x, nme in sorted(zeilen)[:8]:
        print(f"  {nme}: {x:.3f}")
    print(f"Fertig in {time.time() - t0:.0f} s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
