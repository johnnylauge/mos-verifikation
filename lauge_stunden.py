"""
Lauge-MOS stündlich (Temperatur 2 m).

Lernt aus Stundenwerten: Vorhersagen von DWD-MOSMIX (TTT, 09-UTC-Lauf) und ECMWF IFS, AIFS,
GFS, UKMO (Open-Meteo Previous Runs, previous_day1–3) gegen die stündlichen DWD-Messungen
(CDC hourly air_temperature, TT_TU). Vorlauf L = Zieltag minus Ausgabetag (1, 2, 3).

Stufe 1: Bias je Modell, Station und Tageszeit (3-h-Fenster) mit Gedächtnis (λ = 0,95),
zum bundesweiten Wert geschrumpft, Gewichte 1/MSE je Modell und Station.
Stufe 2: HistGradientBoosting auf den Restfehler mit Tagesgang (Stunde), Streuung,
Modellabweichungen, Station (Höhe, Lage) und den Lauge-Tageswerten (Tmax, Tmin) desselben Vorlaufs.

Streng ohne Blick in die Zukunft: Für Zieltag D mit Vorlauf L wird nur mit Messungen bis
D-L-1 gelernt.

Ablage:
  daten/stunden/om/L{L}/JJJJ-MM-TT.csv.gz   Open-Meteo-Stundenwerte (station;stunde;Modelle...)
  daten/stunden/cache/messungen.json.gz      Stundenmessungen (nur im Actions-Cache)
  daten/lauge/stunden/L{L}/JJJJ-MM-TT.csv.gz ausgegebene Lauge-Stundenprognosen (einmal je Zieltag)
  daten/lauge/stunden/aktuell.json           neueste Stundenprognose für die Karte
  daten/lauge/stunden/info.json              Prüfzahlen (MAE stündlich je Modell)
"""
import csv
import gzip
import io
import json
import os
import time
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import numpy as np

BASIS = Path(__file__).resolve().parent
DATEN = BASIS / "daten"
ZIEL = DATEN / "stunden"
OM_ZIEL = ZIEL / "om"
CACHE = ZIEL / "cache"
AUSGABE = DATEN / "lauge" / "stunden"

OM_MODELLE = ["ECMWF-IFS", "ECMWF-AIFS", "GFS", "UKMO"]
EIN = ["MOSMIX"] + OM_MODELLE
# Lokalmodelle (Johnny 17.12.): AROME und ALADIN, nur Vorlauf 1. Stundenwerte fallen beim AROME/ALADIN-Abruf
# ohnehin an (sammle_arome.py) und liegen in daten/stunden/lokal/L1/. Rücktest 20.12. (42 Tage, Vorlauf 1) bestanden,
# daher an; LAUGE_STUNDEN_LOKAL=0 schaltet sie ab.
LOKAL_MODELLE = ["AROME", "ALADIN", "HARMONIE"]   # HARMONIE seit 2.1.2027
LOKAL_ZIEL = ZIEL / "lokal" / "L1"
MIT_LOKAL = os.environ.get("LAUGE_STUNDEN_LOKAL", "1") == "1"   # Rücktest 20.12.: MAE 0,884 -> 0,858
LOKAL_RUECKWAERTS = 42   # Tage Stundenwerte nachladen (je 14 Tage ~530 Einheiten)
LAMBDA = 0.95
SCHRUMPF = 8.0
MIN_LERNTAGE = 10
RUECKWAERTS = 90
ETAPPE = 15          # Tage je Nachlade-Anfrage (~800–2100 Einheiten)
CDC = "https://opendata.dwd.de/climate_environment/CDC/observations_germany/climate/hourly/air_temperature/recent/"


def _schreibe_gz(pfad, text):
    """gzip ohne Zeitstempel; unveränderte Dateien werden nicht neu geschrieben."""
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb", mtime=0) as g:
        g.write(text.encode("utf-8"))
    neu = buf.getvalue()
    if pfad.exists() and pfad.read_bytes() == neu:
        return False
    pfad.parent.mkdir(parents=True, exist_ok=True)
    pfad.write_bytes(neu)
    return True


# ---------------------------------------------------------------- Open-Meteo-Stundenwerte
def sammle_om(stunden, zeiten, sid, h, vorlaeufe, modelle, tage):
    """Stundentemperaturen einer Open-Meteo-Antwort einsammeln.
    stunden: {L: {datum: {sid: {stunde: {modell: wert}}}}}; modelle: {kurz: name}."""
    tage = {d.isoformat() for d in tage}
    for L in vorlaeufe:
        for kurz, name in modelle.items():
            reihe = h.get(f"temperature_2m_previous_day{L}_{kurz}") or (
                h.get(f"temperature_2m_previous_day{L}") if len(modelle) == 1 else None)
            if not reihe:
                continue
            for t, w in zip(zeiten, reihe):
                if w is None or t[:10] not in tage:
                    continue
                (stunden.setdefault(L, {}).setdefault(t[:10], {}).setdefault(sid, {})
                 .setdefault(int(t[11:13]), {})[name]) = w


def speichere_om(stunden):
    """Je Vorlauf und Tag eine Datei; vorhandene Werte werden ergänzt, nicht verworfen."""
    n = 0
    for L, tage in stunden.items():
        for ds, st in tage.items():
            pfad = OM_ZIEL / f"L{L}" / f"{ds}.csv.gz"
            alt = lies_om_tag(pfad)
            for sid, hs in st.items():
                for hh, ws in hs.items():
                    alt.setdefault(sid, {}).setdefault(hh, {}).update(ws)
            zeilen = ["station;stunde;" + ";".join(OM_MODELLE)]
            for sid in sorted(alt):
                for hh in sorted(alt[sid]):
                    w = alt[sid][hh]
                    zeilen.append(f"{sid};{hh};" + ";".join("" if w.get(m) is None else f"{w[m]:.1f}"
                                                         for m in OM_MODELLE))
            n += _schreibe_gz(pfad, "\n".join(zeilen) + "\n")
    return n


def lies_om_tag(pfad):
    out = {}
    if not pfad.exists():
        return out
    with gzip.open(pfad, "rt", encoding="utf-8") as f:
        for r in csv.DictReader(f, delimiter=";"):
            out.setdefault(r["station"], {})[int(r["stunde"])] = {
                m: float(r[m]) for m in OM_MODELLE if r.get(m) not in (None, "")}
    return out


def nachladen(cdc, ids, jetzt=None):
    """90 Tage Stundentemperaturen rückwirkend, eine Etappe (15 Tage, alle Vorläufe) je Aufruf,
    höchstens zwei am Tag. Nicht im selben Lauf wie der normale Open-Meteo-Abruf (Stundenlimit)."""
    import sammle_openmeteo as om
    jetzt = jetzt or datetime.now(timezone.utc)
    heute = jetzt.date()
    marke = OM_ZIEL / "rueckwaerts.json"
    st = json.loads(marke.read_text()) if marke.exists() else {}
    frueheste = date.fromisoformat(st["frueheste"]) if st.get("frueheste") else heute - timedelta(days=4)
    grenze = heute - timedelta(days=RUECKWAERTS)
    if frueheste <= grenze:
        return False
    if st.get("tag") == heute.isoformat() and st.get("n", 0) >= 2:
        return False
    von, bis = max(grenze, frueheste - timedelta(days=ETAPPE)), frueheste - timedelta(days=1)
    if not om.buche(om.einheiten(len(ids), 12, (bis - von).days + 1), "Nachladen stündlich", om.reserve_updates()):
        return False
    print(f"Lauge stündlich: Open-Meteo-Stundenwerte nachladen {von} bis {bis}")
    hourly = ",".join(f"temperature_2m_previous_day{L}" for L in (1, 2, 3))
    stunden = {}
    for b in range(0, len(ids), 25):
        block = ids[b:b + 25]
        url = (f"{om.API}?latitude={','.join(str(cdc[i]['lat']) for i in block)}"
               f"&longitude={','.join(str(cdc[i]['lon']) for i in block)}"
               f"&elevation={','.join(str(cdc[i]['hoehe']) for i in block)}"
               f"&hourly={hourly}&models={','.join(om.MODELLE)}"
               f"&start_date={von.isoformat()}&end_date={bis.isoformat()}&timezone=UTC")
        antwort = om.hole_json(url)
        antwort = antwort if isinstance(antwort, list) else [antwort]
        tage = [von + timedelta(days=k) for k in range((bis - von).days + 1)]
        for sid, x in zip(block, antwort):
            h = x.get("hourly", {})
            sammle_om(stunden, h.get("time", []), sid, h, (1, 2, 3), om.MODELLE, tage)
        # 600 Einheiten je Minute: 25 Stationen × 12 Größen × ~1,2 Zeitraum ≈ 45 Einheiten
        time.sleep(max(1.0, len(block) * 2 * 2 / 600 * 60 * 1.1))
    print(f"Lauge stündlich: {speichere_om(stunden)} Tagesdateien geschrieben")
    n = st.get("n", 0) + 1 if st.get("tag") == heute.isoformat() else 1
    marke.parent.mkdir(parents=True, exist_ok=True)
    marke.write_text(json.dumps({"frueheste": von.isoformat(), "tag": heute.isoformat(), "n": n}))
    return True


# ---------------------------------------------------------------- Lokalmodelle (AROME, ALADIN), stündlich
# Open-Meteo-Größe -> Ordner; Temperatur in daten/stunden/lokal/L1, die übrigen in lokal_<kürzel>/L1
LOKAL_ORDNER = {"temperature_2m": "lokal", "precipitation": "lokal_rr", "wind_speed_10m": "lokal_ff",
                "wind_gusts_10m": "lokal_fx", "sunshine_duration": "lokal_sd"}


def sammle_lokal(stunden, zeiten, sid, reihe, name, tage, groesse="temperature_2m"):
    """stunden: {größe: {datum: {sid: {stunde: {modell: wert}}}}}; nur Tage aus tage."""
    if groesse not in LOKAL_ORDNER:
        return
    tage = {d.isoformat() for d in tage}
    for t, w in zip(zeiten, reihe or []):
        if w is not None and t[:10] in tage:
            (stunden.setdefault(groesse, {}).setdefault(t[:10], {}).setdefault(sid, {})
             .setdefault(int(t[11:13]), {})[name]) = w


def speichere_lokal(stunden):
    n = 0
    for groesse, tage in stunden.items():
        n += _speichere_lokal(tage, ZIEL / LOKAL_ORDNER[groesse] / "L1")
    return n


def _speichere_lokal(stunden, ordner):
    n = 0
    for ds, st in stunden.items():
        pfad = ordner / f"{ds}.csv.gz"
        alt = lies_lokal_tag(pfad)
        for sid, hs in st.items():
            for hh, ws in hs.items():
                alt.setdefault(sid, {}).setdefault(hh, {}).update(ws)
        zeilen = ["station;stunde;" + ";".join(LOKAL_MODELLE)]
        for sid in sorted(alt):
            for hh in sorted(alt[sid]):
                w = alt[sid][hh]
                zeilen.append(f"{sid};{hh};" + ";".join("" if w.get(m) is None else f"{w[m]:.1f}" for m in LOKAL_MODELLE))
        n += _schreibe_gz(pfad, "\n".join(zeilen) + "\n")
    return n


def lies_lokal_tag(pfad):
    out = {}
    if not pfad.exists():
        return out
    with gzip.open(pfad, "rt", encoding="utf-8") as f:
        for r in csv.DictReader(f, delimiter=";"):
            out.setdefault(r["station"], {})[int(r["stunde"])] = {
                m: float(r[m]) for m in LOKAL_MODELLE if r.get(m) not in (None, "")}
    return out


def lokal_felder(ids, tage):
    """(T, 2, N, 24) Stundentemperaturen AROME/ALADIN (Vorlauf 1)."""
    idx = {s: i for i, s in enumerate(ids)}
    A = np.full((len(tage), len(LOKAL_MODELLE), len(ids), 24), np.nan)
    for k, d in enumerate(tage):
        for sid, hs in lies_lokal_tag(LOKAL_ZIEL / f"{d.isoformat()}.csv.gz").items():
            if sid in idx:
                for hh, ws in hs.items():
                    for mi, m in enumerate(LOKAL_MODELLE):
                        if m in ws:
                            A[k, mi, idx[sid], hh] = ws[m]
    return A


def nachladen_lokal(cdc, ids, jetzt=None):
    """Stundentemperaturen AROME+ALADIN rückwirkend (Previous Runs, Vorlauf 1), 14 Tage je Tag."""
    import sammle_openmeteo as om
    import sammle_arome as sa
    jetzt = jetzt or datetime.now(timezone.utc)
    heute = jetzt.date()
    marke = ZIEL / "lokal" / "rueckwaerts.json"
    st = json.loads(marke.read_text()) if marke.exists() else {}
    frueheste = date.fromisoformat(st["frueheste"]) if st.get("frueheste") else heute - timedelta(days=1)
    grenze = heute - timedelta(days=LOKAL_RUECKWAERTS)
    if frueheste <= grenze or st.get("tag") == heute.isoformat():
        return False
    von, bis = max(grenze, frueheste - timedelta(days=14)), frueheste - timedelta(days=1)
    modelle = list(sa.ZUSAMMEN)
    stunden = {}
    tage = [von + timedelta(days=k) for k in range((bis - von).days + 1)]
    for sid, h in sa.abruf(om.API, cdc, ids, ["temperature_2m_previous_day1"], von, bis,
                           "Lokal stündlich nachladen", modelle):
        for m in modelle:
            sammle_lokal(stunden, h.get("time", []), sid, sa._reihe(h, "temperature_2m_previous_day1", m, modelle),
                         sa.ZUSAMMEN[m][0], tage)
    print(f"Lokal stündlich: {von} bis {bis}, {speichere_lokal(stunden)} Tagesdateien geschrieben")
    marke.parent.mkdir(parents=True, exist_ok=True)
    marke.write_text(json.dumps({"frueheste": von.isoformat(), "tag": heute.isoformat()}))
    return True


# ---------------------------------------------------------------- Messungen
def _lies_tu(roh, ab):
    out = {}
    zf = zipfile.ZipFile(io.BytesIO(roh))
    namen = [n for n in zf.namelist() if n.lower().startswith("produkt")]
    if not namen:
        return out
    zeilen = zf.read(namen[0]).decode("latin-1").splitlines()
    kopf = [k.strip() for k in zeilen[0].split(";")]
    i_t, i_w = kopf.index("MESS_DATUM"), kopf.index("TT_TU")
    for z in zeilen[1:]:
        p = z.split(";")
        if len(p) <= i_w:
            continue
        md = p[i_t].strip()[:10]
        if md < ab:
            continue
        try:
            w = float(p[i_w])
        except ValueError:
            continue
        if w > -998:
            out[md] = w
    return out


def lade_messungen(ids, jetzt=None):
    """{sid: {JJJJMMTTHH: t}} der letzten 120 Tage; einmal am Tag neu (Cache)."""
    jetzt = jetzt or datetime.now(timezone.utc)
    pfad = CACHE / "messungen.json.gz"
    if pfad.exists():
        with gzip.open(pfad, "rt", encoding="utf-8") as f:
            alt = json.load(f)
        if alt.get("_tag") == jetzt.date().isoformat() or jetzt.hour < 9:
            return alt.get("werte", {})
    ab = (jetzt - timedelta(days=120)).strftime("%Y%m%d%H")

    def eins(sid):
        url = CDC + f"stundenwerte_TU_{sid}_akt.zip"
        for i in range(3):
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "mos-verifikation/1.0"})
                with urllib.request.urlopen(req, timeout=120) as r:
                    return sid, _lies_tu(r.read(), ab)
            except Exception as e:  # noqa
                if getattr(e, "code", None) == 404:
                    return sid, {}
                time.sleep(5)
        return sid, {}

    with ThreadPoolExecutor(8) as ex:
        werte = {s: w for s, w in ex.map(eins, ids) if w}
    pfad.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(pfad, "wt", encoding="utf-8") as f:
        json.dump({"_tag": jetzt.date().isoformat(), "werte": werte}, f, separators=(",", ":"))
    print(f"Lauge stündlich: Stundenmessungen von {len(werte)} Stationen geladen")
    return werte


# ---------------------------------------------------------------- Eingänge als Felder
def mosmix_stunden(v, zuordnung, ids, L, tage):
    """MOSMIX TTT (09-UTC-Lauf von Tag D-L) für die Tage `tage`: (T, N, 24) in °C."""
    idx = {s: i for i, s in enumerate(ids)}
    A = np.full((len(tage), len(ids), 24), np.nan)
    ti = {d: k for k, d in enumerate(tage)}
    for pfad in sorted((DATEN / "mosmix").glob("MOSMIX_L_*09.csv.gz")):
        lauf = datetime.strptime(pfad.name[9:17], "%Y%m%d").date()
        tag = lauf + timedelta(days=L)
        if tag not in ti:
            continue
        roh = v.lade_lauf(pfad)
        for sid, mid in zuordnung.items():
            if sid not in idx or mid not in roh:
                continue
            reihe = roh[mid]
            for hh in range(24):
                r = reihe.get(f"{tag.isoformat()}T{hh:02d}:00")
                if r and r.get("TTT") not in (None, ""):
                    A[ti[tag], idx[sid], hh] = float(r["TTT"]) - 273.15
    return A


def mosmix_neuester(v, zuordnung, ids, tag):
    """TTT des neuesten Update-Laufs (meist MOSMIX_S) für `tag`: (N, 24) in °C oder None."""
    import lauge_mos
    pfad = lauge_mos.neuester_mosmix_aktuell()
    if pfad is None or lauge_mos._lauf(pfad)[:8] >= tag.strftime("%Y%m%d"):
        return None
    idx = {s: i for i, s in enumerate(ids)}
    A = np.full((len(ids), 24), np.nan)
    roh = v.lade_lauf(pfad)
    for sid, mid in zuordnung.items():
        if sid in idx and mid in roh:
            for hh in range(24):
                r = roh[mid].get(f"{tag.isoformat()}T{hh:02d}:00")
                if r and r.get("TTT") not in (None, ""):
                    A[idx[sid], hh] = float(r["TTT"]) - 273.15
    print(f"Lauge stündlich: MOSMIX-Eingang für {tag} aus {pfad.name}")
    return A


def om_felder(ids, L, tage):
    """(T, 4, N, 24) Open-Meteo-Stundentemperaturen."""
    idx = {s: i for i, s in enumerate(ids)}
    A = np.full((len(tage), len(OM_MODELLE), len(ids), 24), np.nan)
    for k, d in enumerate(tage):
        for sid, hs in lies_om_tag(OM_ZIEL / f"L{L}" / f"{d.isoformat()}.csv.gz").items():
            if sid not in idx:
                continue
            for hh, ws in hs.items():
                for mi, m in enumerate(OM_MODELLE):
                    if m in ws:
                        A[k, mi, idx[sid], hh] = ws[m]
    return A


def om_aktuell(ids, heute):
    """Neueste Open-Meteo-Läufe (Update-Abruf) als Stundenwerte: {datum: (4, N, 24)}.
    Liegt in daten/lauge/aktuell/eingang/stunden_<Termin>.json.gz (vom Update geschrieben)."""
    import lauge_mos
    dateien = sorted((lauge_mos.AKTUELL / "eingang").glob("stunden_*.json.gz"))
    if not dateien:
        return {}
    with gzip.open(dateien[-1], "rt", encoding="utf-8") as f:
        roh = json.load(f)
    idx = {s: i for i, s in enumerate(ids)}
    out = {}
    for ds, st in roh.items():
        if ds <= heute.isoformat():
            continue
        A = np.full((len(OM_MODELLE), len(ids), 24), np.nan)
        for sid, ms in st.items():
            if sid in idx:
                for mi, m in enumerate(OM_MODELLE):
                    for hh, w in enumerate(ms.get(m, [])):
                        if w is not None and hh < 24:
                            A[mi, idx[sid], hh] = w
        out[ds] = A
    return out


# ---------------------------------------------------------------- Lernen und Rechnen
def stufe1(F, B, Q, W, hoch=1.0):
    """F (M, N, 24) Vorhersagen, B/Q (M, N, 8) Bias/MSE je 3-h-Fenster, W (M,) Erfahrung.
    Gewichte 1/MSE**hoch (hoch > 1 bevorzugt das beste Modell stärker).
    Liefert C (korrigiert), S (gewichtetes Mittel), Streuung."""
    fen = np.arange(24) // 3
    C = F + B[..., fen]
    mse = Q.mean(2)                                # (M, N)
    w = np.where(np.isfinite(C) & (W[:, None, None] > 0), 1.0 / np.maximum(mse, 0.05)[..., None] ** hoch, 0.0)
    sw = w.sum(0)
    with np.errstate(invalid="ignore", divide="ignore"):
        S = np.where(sw > 0, (w * np.nan_to_num(C)).sum(0) / sw, np.nan)
        streu = np.sqrt(np.where(sw > 0, (w * np.nan_to_num(C - S) ** 2).sum(0) / sw, np.nan))
    return C, S, streu


class Gedaechtnis:
    def __init__(self, M, N):
        self.W = np.zeros((M, N, 8))
        self.S1 = np.zeros((M, N, 8))
        self.S2 = np.zeros((M, N, 8))

    def altern(self):
        for a in (self.W, self.S1, self.S2):
            a *= LAMBDA

    def lernen(self, F, O):
        e = O[None] - F                                # (M, N, 24)
        ok = np.isfinite(e)
        e0 = np.where(ok, e, 0.0).reshape(e.shape[0], e.shape[1], 8, 3)
        self.W += ok.reshape(ok.shape[0], ok.shape[1], 8, 3).sum(3) / 3.0
        self.S1 += e0.sum(3) / 3.0
        self.S2 += (e0 ** 2).sum(3) / 3.0

    def korrektur(self):
        Wn = self.W.sum(1)                             # (M, 8)
        with np.errstate(invalid="ignore", divide="ignore"):
            bn = np.where(Wn > 0, self.S1.sum(1) / Wn, 0.0)
            qn = np.where(Wn > 0, self.S2.sum(1) / Wn, 4.0)
            B = (self.S1 + SCHRUMPF * bn[:, None, :]) / (self.W + SCHRUMPF)
            Q = (self.S2 + SCHRUMPF * qn[:, None, :]) / (self.W + SCHRUMPF) - B ** 2
        return B, np.maximum(Q, 0.05), self.W.sum((1, 2))


def merkmale(S, streu, C, stat, lauge_tx, lauge_tn, tag):
    """(N*24, K) Merkmale für einen Tag."""
    N = S.shape[0]
    hh = np.broadcast_to(np.arange(24), (N, 24))
    cols = [S, streu, np.sin(2 * np.pi * hh / 24), np.cos(2 * np.pi * hh / 24)]
    cols += [C[m] - S for m in range(C.shape[0])]
    for x in (lauge_tx, lauge_tn):
        cols.append(np.broadcast_to(x[:, None], (N, 24)) - S)
    for k in range(stat.shape[1]):
        cols.append(np.broadcast_to(stat[:, k:k + 1], (N, 24)))
    doy = tag.timetuple().tm_yday
    cols.append(np.full((N, 24), np.cos(2 * np.pi * doy / 365.25)))
    return np.stack([c.reshape(-1) for c in cols], 1)


def lerne(X, y):
    from sklearn.ensemble import HistGradientBoostingRegressor
    ok = np.isfinite(y) & np.isfinite(X[:, 0])
    if ok.sum() < 20000:
        return None
    idx = np.flatnonzero(ok)
    if len(idx) > 300000:      # Rechenzeit begrenzen (Actions: 2 Kerne)
        idx = np.random.default_rng(0).choice(idx, 300000, replace=False)
    ok = np.zeros(len(y), bool)
    ok[idx] = True
    m = HistGradientBoostingRegressor(max_iter=250, learning_rate=0.06, max_leaf_nodes=31,
                                      min_samples_leaf=80, l2_regularization=1.0)
    m.fit(X[ok], y[ok])
    return m


def lauge_tageswerte(ids, L):
    import lauge_mos
    ab = lauge_mos.lade_ablage(lauge_mos.ordner(L))
    out = {}
    for (sid, ds), r in ab.items():
        # ungemischte Tageswerte (lauge_mos.MISCHUNG), damit die Lernstufe ihre eigene Kurve nicht als Merkmal sieht
        tx, tn = r.get("roh_tmax") or r.get("tmax"), r.get("roh_tmin") or r.get("tmin")
        if tx and tn:
            out[(sid, ds)] = (float(tx), float(tn))
    return out


def rechne(v, zuordnung, cdc, mess, L, jetzt=None, auswertung_tage=21):
    """Lernt für Vorlauf L und rechnet die Stundenprognose für heute+L.
    Liefert (prognose {sid: [24 Werte]}, zieltag, pruefung {modell: MAE}) oder None."""
    jetzt = jetzt or datetime.now(timezone.utc)
    heute = jetzt.date()
    ids = sorted(s for s in zuordnung if s in cdc)
    N = len(ids)
    erster = heute - timedelta(days=RUECKWAERTS + 5)
    ziel = heute + timedelta(days=L)
    tage = [erster + timedelta(days=k) for k in range((ziel - erster).days + 1)]
    T = len(tage)
    ein = EIN + (LOKAL_MODELLE if MIT_LOKAL and L == 1 else [])
    F = np.full((T, len(ein), N, 24), np.nan)
    F[:, 0] = mosmix_stunden(v, zuordnung, ids, L, tage)
    F[:, 1:len(EIN)] = om_felder(ids, L, tage)
    if len(ein) > len(EIN):
        F[:, len(EIN):] = lokal_felder(ids, tage)
    # Für den Zieltag den neuesten DWD-Lauf (MOSMIX_S) statt L 09 vom Vortag
    neu = mosmix_neuester(v, zuordnung, ids, ziel)
    if neu is not None:
        F[-1, 0] = np.where(np.isfinite(neu), neu, F[-1, 0])
    # Für den Zieltag zusätzlich die neuesten Open-Meteo-Läufe, wo das Archiv noch nichts hat
    akt = om_aktuell(ids, heute)
    if ziel.isoformat() in akt:
        F[-1, 1:len(EIN)] = np.where(np.isfinite(F[-1, 1:len(EIN)]), F[-1, 1:len(EIN)], akt[ziel.isoformat()])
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
    lt = lauge_tageswerte(ids, L)
    ged = Gedaechtnis(len(ein), N)
    # Drei Grundlagen für die Lernstufe, im Prüfzeitraum verglichen; die beste liefert die Prognose:
    #   mittel: Stufe 1 mit Gewichten 1/MSE; scharf: 1/MSE³ (das beste Modell zählt viel stärker);
    #   mosmix: der DWD-MOSMIX selbst (wo er fehlt: scharf)
    GRUND = ("mittel", "scharf", "mosmix")
    X_all = {g: [None] * T for g in GRUND}
    y_all = {g: [None] * T for g in GRUND}
    ergebnis = {}
    namen = ein + ["Stufe 1"] + [f"Lauge-MOS ({g})" for g in GRUND]
    fehler = {m: [0.0, 0] for m in namen}
    # Gepaart mit MOSMIX: nur Stationsstunden, für die es auch MOSMIX gibt (MOSMIX-Archiv ist kürzer,
    # ungepaart wurde Lauge über mehr und schwierigere Tage gewertet als MOSMIX)
    gepaart = {m: [0.0, 0] for m in namen}
    # Fehler-Tagesgang: je Modell und UTC-Stunde Summe |Fehler|, Summe (Messung minus Vorhersage), Anzahl
    tagesgang = {m: np.zeros((3, 24)) for m in namen}
    modell, gelernt_an = {g: None for g in GRUND}, -99
    for k, d in enumerate(tage):
        ged.altern()
        if k >= L + 1:
            ged.lernen(F[k - L - 1], O[k - L - 1])
        B, Q, W = ged.korrektur()
        if not np.isfinite(F[k]).any():
            continue
        C, S, streu = stufe1(F[k], B, Q, W)
        _, S3, _ = stufe1(F[k], B, Q, W, hoch=3.0)
        basis = {"mittel": S, "scharf": S3, "mosmix": np.where(np.isfinite(F[k, 0]), F[k, 0], S3)}
        tx = np.array([lt.get((s, d.isoformat()), (np.nan, np.nan))[0] for s in ids])
        tn = np.array([lt.get((s, d.isoformat()), (np.nan, np.nan))[1] for s in ids])
        for g, Sg in basis.items():
            X_all[g][k] = merkmale(Sg, streu, C, stat, tx, tn, d)
            y_all[g][k] = (O[k] - Sg).reshape(-1)
        # Lernstufe: nur Tage bis D-L-1; im Prüfzeitraum alle 3 Tage neu, für den Zieltag frisch
        pruef = d >= heute - timedelta(days=auswertung_tage) and d < heute
        if not (pruef or d == ziel):
            continue
        lern = [j for j in range(max(0, k - L - 60), k - L) if X_all["mittel"][j] is not None]
        if len(lern) < MIN_LERNTAGE:
            continue
        neu_lernen = d == ziel or k - gelernt_an >= 3 or all(m is None for m in modell.values())
        P = {}
        for g, Sg in basis.items():
            if neu_lernen:
                modell[g] = lerne(np.concatenate([X_all[g][j] for j in lern]),
                                  np.concatenate([y_all[g][j] for j in lern]))
            Pg = Sg.copy()
            ok = np.isfinite(X_all[g][k][:, 0])
            if modell[g] is not None and ok.any():
                p = Pg.reshape(-1)
                p[ok] = p[ok] + modell[g].predict(X_all[g][k][ok])
                Pg = p.reshape(N, 24)
            P[g] = Pg
        if neu_lernen:
            gelernt_an = k
        if d == ziel:
            ergebnis = {g: {s: [None if not np.isfinite(P[g][i, h]) else round(float(P[g][i, h]), 1)
                                for h in range(24)] for i, s in enumerate(ids) if np.isfinite(P[g][i]).any()}
                        for g in GRUND}
        elif pruef:
            ok = np.isfinite(O[k]) & np.isfinite(P["mittel"])
            reihen = [(m, F[k, mi]) for mi, m in enumerate(ein)] + [("Stufe 1", S)] + \
                     [(f"Lauge-MOS ({g})", P[g]) for g in GRUND]
            for name, x in reihen:
                o = ok & np.isfinite(x)
                fehler[name][0] += float(np.abs(O[k] - x)[o].sum())
                fehler[name][1] += int(o.sum())
                om = o & np.isfinite(F[k, 0])
                gepaart[name][0] += float(np.abs(O[k] - x)[om].sum())
                gepaart[name][1] += int(om.sum())
                dd = np.where(o, O[k] - x, 0.0)
                tagesgang[name] += [np.abs(dd).sum(0), dd.sum(0), o.sum(0)]
    pruefung = {m: {"mae": round(a / n, 3), "n": n} for m, (a, n) in fehler.items() if n}
    for m, (a, n) in gepaart.items():
        if n and m in pruefung:
            pruefung[m]["mae_mosmix_paar"] = round(a / n, 3)
    for m, x in pruefung.items():
        a, b, n = tagesgang[m]
        x["mae_h"] = [round(float(a[h] / n[h]), 2) if n[h] else None for h in range(24)]
        x["bias_h"] = [round(float(b[h] / n[h]), 2) if n[h] else None for h in range(24)]
    # Beste Grundlage wählen; sie erscheint als "Lauge-MOS" (Seite, Wochenbilanz)
    wahl = min((g for g in GRUND if f"Lauge-MOS ({g})" in pruefung),
               key=lambda g: pruefung[f"Lauge-MOS ({g})"].get("mae_mosmix_paar", pruefung[f"Lauge-MOS ({g})"]["mae"]),
               default="mittel")
    if f"Lauge-MOS ({wahl})" in pruefung:
        pruefung["Lauge-MOS"] = {**pruefung[f"Lauge-MOS ({wahl})"], "grundlage": wahl}
    return (ergebnis or {}).get(wahl), ziel, pruefung


def main(v, zuordnung, cdc, jetzt=None):
    """Aus verifiziere.py: rechnet Vorlauf 1–3, schreibt Ausgabe und Prüfzahlen."""
    jetzt = jetzt or datetime.now(timezone.utc)
    ids = sorted(s for s in zuordnung if s in cdc)
    try:
        mess = lade_messungen(ids, jetzt)
    except Exception as e:  # noqa
        print("Lauge stündlich: Messungen nicht ladbar:", e)
        return None
    aktuell = {}
    info = {"stand": jetzt.strftime("%Y-%m-%dT%H:%MZ"), "pruefung": {}}
    for L in (1, 2, 3):
        t0 = time.time()
        erg, ziel, pruef = rechne(v, zuordnung, cdc, mess, L, jetzt)
        info["pruefung"][str(L)] = pruef
        if pruef:
            print(f"Lauge stündlich (Vorlauf {L}), MAE der letzten 3 Wochen: " +
                  ", ".join(f"{m} {x['mae']}" for m, x in sorted(pruef.items(), key=lambda a: a[1]["mae"])))
        if erg:   # immer ablegen (für spätere Auswertungen)
            pfad = AUSGABE / f"L{L}" / f"{ziel.isoformat()}.csv.gz"
            zeilen = ["station;" + ";".join(f"h{h:02d}" for h in range(24))]
            zeilen += [s + ";" + ";".join("" if w is None else f"{w:.1f}" for w in ws) for s, ws in sorted(erg.items())]
            _schreibe_gz(pfad, "\n".join(zeilen) + "\n")
        # Auf der Seite nur zeigen, wenn Lauge stündlich in den letzten 3 Wochen besser war als das beste
        # Einzelmodell (solange das Stundenarchiv noch kurz ist, kann die Lernstufe schwächer sein)
        pr = pruef or {}
        lm = pr.get("Lauge-MOS", {}).get("mae")
        bestes = min((m for m in EIN if m in pr), key=lambda m: pr[m]["mae"], default=None)
        # Vergleich mit MOSMIX gepaart (gleiche Stationsstunden), mit den anderen Modellen über alle
        lm_p = pr.get("Lauge-MOS", {}).get("mae_mosmix_paar")
        zeigen = lm is not None and all(
            (lm_p if m == "MOSMIX" and lm_p is not None else lm) < pr[m]["mae"] for m in EIN if m in pr)
        info.setdefault("angezeigt", {})[str(L)] = zeigen
        if erg and not zeigen:
            print(f"Lauge stündlich (Vorlauf {L}): nicht angezeigt, {bestes} war besser "
                  f"({pr[bestes]['mae']} gegen {lm})")
        if erg and zeigen:
            aktuell[ziel.isoformat()] = erg
        print(f"Lauge stündlich (Vorlauf {L}): {len(erg or {})} Stationen für {ziel}, {time.time() - t0:.0f} s")
    # Heute: die gestern ausgegebene Stundenprognose (Vorlauf 1)
    heute = jetzt.date().isoformat()
    pfad = AUSGABE / "L1" / f"{heute}.csv.gz"
    if pfad.exists() and heute not in aktuell and info.get("angezeigt", {}).get("1"):
        with gzip.open(pfad, "rt", encoding="utf-8") as f:
            aktuell[heute] = {r["station"]: [None if r[f"h{h:02d}"] == "" else float(r[f"h{h:02d}"]) for h in range(24)]
                              for r in csv.DictReader(f, delimiter=";")}
    AUSGABE.mkdir(parents=True, exist_ok=True)
    (AUSGABE / "aktuell.json").write_text(json.dumps(aktuell, separators=(",", ":")), encoding="utf-8")
    (AUSGABE / "info.json").write_text(json.dumps(info, ensure_ascii=False, indent=1), encoding="utf-8")
    return aktuell
