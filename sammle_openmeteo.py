"""
Holt Vorhersagen von ECMWF IFS, ECMWF AIFS (KI), GFS und UKMO über die
Open-Meteo "Previous Runs API" (frei für nicht-kommerzielle Nutzung).

Verwendet wird jeweils der Wert, der 24 h ("previous_day1"), 48 h und 72 h vor dem
Gültigkeitszeitpunkt vorhergesagt wurde (Vorlauf 1, 2, 3 Tage). Open-Meteo archiviert diese Werte,
deshalb kann auch rückwirkend geladen werden (BACKFILL_TAGE).

Seit 18.12.2026 (Johnny, Kontingent) kommen Vorlauf 1–3 aus dem eigenen festen Eingang des Lauge-MOS
(daten/lauge/eingang, siehe aus_eingang); die Previous Runs füllen nur noch Lücken und das Nachladen.

Gespeichert werden Tageswerte je Station in daten/openmeteo/<modell>/<JJJJ-MM>.csv.gz
mit denselben Zeitfenstern wie bei MOSMIX:
  tmax 06–18 UTC, tmin 18–06 UTC, tmit 01–24 UTC, rr 00–00 UTC (bis 20.12.2026 06–06 UTC),
  fx/ff 01–24 UTC, sd 01–24 UTC.
Temperatur: Open-Meteo rechnet auf die übergebene Stationshöhe um.

Nur Python-Standardbibliothek. Aufruf:  python sammle_openmeteo.py
"""
import csv
import gzip
import json
import os
import sys
import time
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import verifiziere as v

BASIS = Path(__file__).resolve().parent
ZIEL = BASIS / "daten" / "openmeteo"
API = "https://previous-runs-api.open-meteo.com/v1/forecast"

MODELLE = {
    "ecmwf_ifs": "ECMWF-IFS",
    "ecmwf_aifs025_single": "ECMWF-AIFS",
    "gfs_global": "GFS",
    "ukmo_global_deterministic_10km": "UKMO",
}
VARS = ["temperature_2m", "precipitation", "wind_gusts_10m", "wind_speed_10m", "sunshine_duration"]
GROESSEN = ["tmax", "tmin", "tmit", "rr", "fx", "ff", "sd", "tx_x", "tn_x"]
# Echte Modellextreme (Johnny 17.12.: Tx/Tn nur aus Stundenwerten ist im Duell unfair). Open-Meteo liefert
# temperature_2m_max/min als Extrem der vorangehenden Stunde(n), wo das Modell es ausgibt (sicher ECMWF-IFS).
# Daraus tx_x (06–18 UTC) und tn_x (18–06 UTC): nur für die Verifikation der Rohmodelle; das Lauge-MOS
# rechnet weiter mit tmax/tmin aus den Stundenwerten, weil seine aktuellen Eingänge auch so gebildet sind.
EXTREME = ["temperature_2m_max", "temperature_2m_min"]
EXTREM_STAND = ZIEL / "extreme.json"

BACKFILL = int(os.environ.get("BACKFILL_TAGE", "0"))

# ---------------------------------------------------------------- Kontingent
# Open-Meteo erlaubt 10.000 Einheiten am Tag. Alle Abrufe des Repos buchen hier vorher, was sie
# brauchen (Orte × Größen/10 × Zeitraum/14 Tage, aufgerundet), und lassen den Abruf aus, wenn das
# Tagesbudget nicht reicht. Mit reserve hält ein weniger wichtiger Abruf Platz für spätere frei.
BUDGET = 9500
KONTO = BASIS / "daten" / "openmeteo_einheiten.json"


def einheiten(orte, groessen, tage):
    return orte * -(-groessen // 10) * max(1, -(-tage // 14))


def buche(n, zweck, reserve=0):
    heute = datetime.now(timezone.utc).date().isoformat()
    konto = json.loads(KONTO.read_text()) if KONTO.exists() else {}
    tag = konto.get(heute, {})
    genutzt = sum(tag.values())
    if genutzt + n + reserve > BUDGET:
        print(f"Open-Meteo-Kontingent: {zweck} ({n} Einheiten) ausgelassen, heute schon {genutzt} gebucht"
              + (f", {reserve} freigehalten" if reserve else ""))
        return False
    tag[zweck] = tag.get(zweck, 0) + n
    konto = {k: v for k, v in konto.items() if k >= (datetime.now(timezone.utc).date() - timedelta(days=7)).isoformat()}
    konto[heute] = tag
    KONTO.parent.mkdir(parents=True, exist_ok=True)
    KONTO.write_text(json.dumps(konto, indent=1, sort_keys=True))
    return True


def normal_heute_geladen():
    stand = ZIEL / "stand.txt"
    return stand.exists() and stand.read_text().strip() == datetime.now(timezone.utc).date().isoformat()


def reserve_updates():
    """Platz für die restlichen Lauge-Updates des Tages (je ~1050 Einheiten) und den normalen Abruf."""
    h = datetime.now(timezone.utc).hour
    # Updates ohne Open-Meteo-Abruf (lauge_mos.OM_AUSLASSEN, Standard 00 und 12 UTC) brauchen keinen Platz
    aus = os.environ.get("LAUGE_OM_AUSLASSEN", "00,12").split(",")
    rest = sum(1 for s, slot in ((12, "12"), (18, "18")) if s > h and slot not in aus)
    # Der feste Tageseingang (06-UTC-Termin, ab 08 UTC; mit echten Tx/Tn ~1600 Einheiten) hat Vorrang vor
    # allem Nachladen: freihalten, bis er da ist, auch wenn es schon nach 08 UTC ist (18.12.: Rückblicke
    # hatten ihm den Platz weggenommen, der Eingang fehlte).
    heute = datetime.now(timezone.utc).date()
    fest = 0 if (EINGANG / f"{heute.isoformat()}.csv.gz").exists() else 1600
    # Der normale Abruf nimmt seit 18.12. den eigenen Eingang; Previous Runs nur für Lücken.
    normal = 1100
    return fest + rest * 1100 + (0 if normal_heute_geladen() else normal)
BLOCK = int(os.environ.get("OM_BLOCK", "25"))  # Stationen pro Anfrage


def hole_json(url, versuche=4):
    for i in range(versuche):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "mos-verifikation/1.0"})
            with urllib.request.urlopen(req, timeout=90) as r:
                return json.loads(r.read())
        except Exception as e:  # noqa
            code = getattr(e, "code", None)
            if i == versuche - 1:
                raise
            warte = 65 if code == 429 else 15
            print(f"  Fehler {code or e}, warte {warte} s")
            time.sleep(warte)


def tageswerte(zeiten, reihen, tag):
    """reihen: {var: [werte]} stündlich (Wert gilt für die vorangehende Stunde bzw. Zeitpunkt)."""
    idx = {t: i for i, t in enumerate(zeiten)}

    def serie(var, a, b):
        out = []
        for h in range(a, b + 1):
            t = (datetime(tag.year, tag.month, tag.day) + timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M")
            i = idx.get(t)
            w = reihen.get(var, [None] * len(zeiten))[i] if i is not None else None
            if w is None:
                return None
            out.append(w)
        return out

    erg = {}
    s = serie("temperature_2m", 6, 18)
    if s:
        erg["tmax"] = max(s)
    s = serie("temperature_2m", -6, 6)
    if s:
        erg["tmin"] = min(s)
    s = serie("temperature_2m", 1, 24)
    if s:
        erg["tmit"] = sum(s) / len(s)
    # Extreme der vorangehenden 1–3 h: nur Termine, deren 3-h-Fenster ganz im 12-h-Fenster liegt,
    # dazu die Stundenwerte (falls das Extrem nur für die letzte Stunde gilt, fehlt so nichts)
    x = [serie("temperature_2m_max", h, h) for h in (9, 12, 15, 18)]
    if all(x) and "tmax" in erg:
        erg["tx_x"] = max([erg["tmax"]] + [w[0] for w in x])
    x = [serie("temperature_2m_min", h, h) for h in (-3, 0, 3, 6)]
    if all(x) and "tmin" in erg:
        erg["tn_x"] = min([erg["tmin"]] + [w[0] for w in x])
    s = serie("precipitation", *v.rr_stunden(tag))
    if s:
        erg["rr"] = sum(s)
    s = serie("wind_gusts_10m", 1, 24)
    if s:
        erg["fx"] = max(s)
    s = serie("wind_speed_10m", 1, 24)
    if s:
        erg["ff"] = sum(s) / len(s)
    s = serie("sunshine_duration", 1, 24)
    if s:
        erg["sd"] = sum(s) / 3600.0
    return erg


def ziel(vorlauf):
    """Vorlauf 1 Tag: daten/openmeteo, 2 und 3 Tage: daten/openmeteo_t2, _t3."""
    return ZIEL if vorlauf == 1 else ZIEL.parent / f"openmeteo_t{vorlauf}"


def lade_monat(modell, monat, vorlauf=1):
    pfad = ziel(vorlauf) / modell / f"{monat}.csv.gz"
    daten = {}
    if pfad.exists():
        with gzip.open(pfad, "rt", encoding="utf-8") as f:
            for r in csv.DictReader(f, delimiter=";"):
                daten[(r["station"], r["datum"])] = r
    return daten


def speichere(modell, neu, vorlauf=1):
    monate = {}
    for (sid, datum), werte in neu.items():
        monate.setdefault(datum[:7], {})[(sid, datum)] = werte
    for monat, zeilen in monate.items():
        alt = lade_monat(modell, monat, vorlauf)
        for k, w in zeilen.items():
            alt[k] = {"station": k[0], "datum": k[1], **{g: ("" if w.get(g) is None else f"{w[g]:.2f}") for g in GROESSEN}}
        (ziel(vorlauf) / modell).mkdir(parents=True, exist_ok=True)
        with gzip.open(ziel(vorlauf) / modell / f"{monat}.csv.gz", "wt", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=["station", "datum"] + GROESSEN, delimiter=";")
            w.writeheader()
            for k in sorted(alt):
                w.writerow(alt[k])


ALLE_EXTREM = list(MODELLE) + ["meteofrance_arome_france", "chmi_aladin_central_europe_2km"]


def extrem_modelle(cdc, ids):
    """Welche Modelle liefern temperature_2m_max/min in den Previous Runs? Alle 14 Tage mit 2 Stationen geprüft
    (~4 Einheiten), Ergebnis in daten/openmeteo/extreme.json."""
    heute = datetime.now(timezone.utc).date()
    try:
        st = json.loads(EXTREM_STAND.read_text())
        if (heute - date.fromisoformat(st["geprueft"])).days < 14:
            return st["modelle"]
    except (OSError, ValueError, KeyError):
        pass
    probe = [i for i in ids if i in cdc][:2]
    if not probe or not buche(einheiten(len(probe), 2 * len(ALLE_EXTREM), 3), "Extreme-Probe"):
        return []
    url = (f"{API}?latitude={','.join(str(cdc[i]['lat']) for i in probe)}"
           f"&longitude={','.join(str(cdc[i]['lon']) for i in probe)}"
           f"&elevation={','.join(str(cdc[i]['hoehe']) for i in probe)}"
           f"&hourly={','.join(f'{x}_previous_day1' for x in EXTREME)}&models={','.join(ALLE_EXTREM)}"
           f"&start_date={(heute - timedelta(days=3)).isoformat()}&end_date={(heute - timedelta(days=1)).isoformat()}"
           f"&timezone=UTC")
    try:
        antwort = hole_json(url)
    except Exception as e:  # noqa
        print("Extreme-Probe fehlgeschlagen:", e)
        return []
    antwort = antwort if isinstance(antwort, list) else [antwort]
    gut = []
    for m in ALLE_EXTREM:
        if all(any(w is not None for w in (x.get("hourly", {}).get(f"{e}_previous_day1_{m}") or []))
               for x in antwort for e in EXTREME):
            gut.append(m)
    print(f"Extreme-Probe: echte Tx/Tn bei {', '.join(gut) or 'keinem Modell'}; ohne: "
          f"{', '.join(m for m in ALLE_EXTREM if m not in gut) or '-'}")
    EXTREM_STAND.parent.mkdir(parents=True, exist_ok=True)
    EXTREM_STAND.write_text(json.dumps({"geprueft": heute.isoformat(), "modelle": gut}, indent=1))
    return gut


RUECKWAERTS_TAGE = 90     # so weit reichen die Previous Runs zurück
ETAPPE = 26               # Tage je Nachlade-Etappe für Vorlauf 2/3 (~4200 Einheiten, Limit 5000/h, 10000/Tag)


def lade(cdc, ids, erster, letzter_tag, vorlaeufe, heute, zweck=None):
    """Tageswerte aller Modelle für die Tage erster..letzter_tag; {vorlauf: {modell: {(sid, datum): werte}}}."""
    neu = {L: {m: {} for m in MODELLE} for L in vorlaeufe}
    hourly = ",".join(f"{x}_previous_day{L}" for L in vorlaeufe for x in VARS)
    n_vars = len(VARS) * len(MODELLE) * len(vorlaeufe)
    tage = (letzter_tag - erster).days + 3
    zweck = zweck or ("Previous Runs" if vorlaeufe == [1, 2, 3] else "Nachladen Vorlauf 2/3")
    if not buche(einheiten(len(ids), n_vars, tage), zweck, 0 if zweck == "Previous Runs" else reserve_updates()):
        raise RuntimeError("Kontingent")
    # echte Extreme in einer eigenen, kleinen Anfrage nur für die Modelle, die sie liefern
    ext_m = [m for m in extrem_modelle(cdc, ids) if m in MODELLE]
    ext_vars = ",".join(f"{x}_previous_day{L}" for L in vorlaeufe for x in EXTREME)
    if ext_m and not buche(einheiten(len(ids), len(EXTREME) * len(vorlaeufe) * len(ext_m), tage), zweck + " Extreme",
                           reserve_updates()):
        ext_m = []
    for b in range(0, len(ids), BLOCK):
        block = ids[b:b + BLOCK]
        url = (f"{API}?latitude={','.join(str(cdc[i]['lat']) for i in block)}"
               f"&longitude={','.join(str(cdc[i]['lon']) for i in block)}"
               f"&elevation={','.join(str(cdc[i]['hoehe']) for i in block)}"
               f"&hourly={hourly}&models={','.join(MODELLE)}"
               f"&start_date={(erster - timedelta(days=1)).isoformat()}"
               f"&end_date={min(heute, letzter_tag + timedelta(days=1)).isoformat()}"
               f"&timezone=UTC&wind_speed_unit=ms")
        antwort = hole_json(url)
        antwort = antwort if isinstance(antwort, list) else [antwort]
        if ext_m:
            try:
                ext = hole_json(url.replace(f"&hourly={hourly}&models={','.join(MODELLE)}",
                                            f"&hourly={ext_vars}&models={','.join(ext_m)}"))
                ext = ext if isinstance(ext, list) else [ext]
                for x, y in zip(antwort, ext):
                    if (x.get("hourly", {}).get("time") or [None])[0] == (y.get("hourly", {}).get("time") or [None])[0]:
                        x.setdefault("hourly", {}).update({k: w for k, w in y.get("hourly", {}).items() if k != "time"})
            except Exception as e:  # noqa
                print("  Extreme nicht geladen:", e)
        for sid, x in zip(block, antwort):
            h = x.get("hourly", {})
            zeiten = h.get("time", [])
            try:
                import lauge_stunden
                lauge_stunden.sammle_om(STUNDEN, zeiten, sid, h, vorlaeufe, MODELLE,
                                        [erster + timedelta(days=k) for k in range((letzter_tag - erster).days + 1)])
            except Exception as e:  # noqa
                print("  Stundenwerte nicht übernommen:", e)
            for L in vorlaeufe:
                for m in MODELLE:
                    reihen = {var: h.get(f"{var}_previous_day{L}_{m}") or h.get(f"{var}_previous_day{L}") for var in VARS}
                    if m in ext_m:
                        reihen.update({var: h.get(f"{var}_previous_day{L}_{m}") or (h.get(f"{var}_previous_day{L}")
                                       if len(ext_m) == 1 else None) for var in EXTREME})
                    d = erster
                    while d <= letzter_tag:
                        w = tageswerte(zeiten, reihen, d)
                        if w:
                            neu[L][m][(sid, d.isoformat())] = w
                        d += timedelta(days=1)
        print(f"  Stationen {b + 1}–{b + len(block)} geladen")
        # Grenze 600 Anfragen-Einheiten pro Minute einhalten
        gewicht = len(block) * ((n_vars + 9) // 10 + (1 if ext_m else 0)) * max(1, -(-tage // 14))
        time.sleep(max(1.0, gewicht / 600 * 60 * 1.1))
    return neu


# ---------------------------------------------------------------- eigener fester Eingang statt Previous Runs
# Johnny 17.12.: Die Previous Runs kosten ~3.000 Einheiten am Tag, obwohl das Lauge-MOS dieselben Läufe
# schon einmal selbst abruft (daten/lauge/eingang/<Abruftag>.csv.gz, 00-UTC-Läufe, abgerufen ab 08 UTC,
# Tageswerte für Abruftag+1 bis +3, dazu stunden_<Abruftag>.json.gz). Ab 18.12. werden diese Abrufe als
# Vorlauf 1–3 übernommen (Vorlauf = Tag − Abruftag, wie das Lauge-MOS sie live nutzt). Previous Runs
# nur noch für Tage/Vorläufe, deren Abruf fehlt oder unvollständig ist.
EINGANG = BASIS / "daten" / "lauge" / "eingang"
EINGANG_AB = date(2026, 12, 18)      # früheste Gültigkeitstag aus dem eigenen Eingang
EINGANG_VOLL = date(2026, 12, 21)    # ab da sind alle Vorläufe 1–3 samt Stundenwerten im Eingang
EINGANG_ANTEIL = 0.9                 # so viele Stationen müssen alle vier Modelle haben


def aus_eingang(ids, erster, letzter_tag, vorlaeufe=(1, 2, 3)):
    """Tageswerte und Stundentemperaturen aus dem eigenen festen Eingang.
    Rückgabe (neu {L: {modell: {(sid, datum): werte}}}, fehlend {L: [Tage]}); füllt STUNDEN."""
    namen = {n: k for k, n in MODELLE.items()}
    neu = {L: {m: {} for m in MODELLE} for L in vorlaeufe}
    fehlend = {}
    ids = set(ids)
    cache = {}
    d = erster
    while d <= letzter_tag:
        for L in vorlaeufe:
            abruf = d - timedelta(days=L)
            if d < EINGANG_AB:
                # vor dem eigenen Eingang: Previous Runs nur, wenn der Tag noch nicht im Archiv steht
                # (bis 18.12. wurden die letzten 4 Tage jeden Tag neu geholt, ~3.200 Einheiten)
                if not im_archiv(L, d, ids):
                    fehlend.setdefault(L, []).append(d)
                continue
            if abruf not in cache:
                cache[abruf] = _lies_eingang(abruf)
            zeilen, stunden = cache[abruf]
            ds = d.isoformat()
            werte = {}
            for (sid, datum, name), w in zeilen.items():
                if datum == ds and sid in ids and name in namen:
                    werte[(sid, namen[name])] = w
            voll = {sid for sid in ids if all((sid, m) in werte for m in MODELLE)}
            st = stunden.get(ds, {})
            # Stundenwerte sind erwünscht, aber kein Grund für Previous Runs (ein Abruf kostet ~1.000 Einheiten
            # je Vorlauf, egal für wie viele Tage); fehlen sie, lernt das Stundenmodell diesen Tag nicht
            if len(voll) < EINGANG_ANTEIL * len(ids):
                if not im_archiv(L, d, ids):
                    fehlend.setdefault(L, []).append(d)
                continue
            for (sid, m), w in werte.items():
                neu[L][m][(sid, ds)] = w
            for sid, ms in st.items():
                if sid not in ids:
                    continue
                for name, reihe in ms.items():
                    for hh, w in enumerate(reihe):
                        if w is not None:
                            (STUNDEN.setdefault(L, {}).setdefault(ds, {}).setdefault(sid, {})
                             .setdefault(hh, {})[name]) = w
        d += timedelta(days=1)
    return neu, fehlend


_ARCHIV = {}


def im_archiv(L, d, ids):
    """Steht der Tag d mit Vorlauf L für alle vier Modelle bei mindestens EINGANG_ANTEIL der Stationen im Archiv?"""
    ds = d.isoformat()
    for m in MODELLE:
        k = (L, m, ds[:7])
        if k not in _ARCHIV:
            tage = {}
            for (sid, datum), r in lade_monat(m, ds[:7], L).items():
                if any(r.get(g) not in (None, "") for g in GROESSEN):
                    tage.setdefault(datum, set()).add(sid)
            _ARCHIV[k] = tage
        if len(_ARCHIV[k].get(ds, set()) & set(ids)) < EINGANG_ANTEIL * len(ids):
            return False
    return True


def _lies_eingang(abruf):
    """({(sid, datum, modell): werte}, {datum: {sid: {modell: [24]}}}) eines Abruftags, leer wenn er fehlt."""
    zeilen, stunden = {}, {}
    pfad = EINGANG / f"{abruf.isoformat()}.csv.gz"
    if pfad.exists():
        with gzip.open(pfad, "rt", encoding="utf-8") as f:
            for r in csv.DictReader(f, delimiter=";"):
                w = {g: float(r[g]) for g in GROESSEN if r.get(g) not in (None, "")}
                if w:
                    zeilen[(r["station"], r["datum"], r["modell"])] = w
    pfad = EINGANG / f"stunden_{abruf.isoformat()}.json.gz"
    if pfad.exists():
        with gzip.open(pfad, "rt", encoding="utf-8") as f:
            stunden = json.load(f)
    return zeilen, stunden


STUNDEN = {}   # Stundentemperaturen für Lauge stündlich, {L: {datum: {sid: {stunde: {modell: wert}}}}}


def sichern(neu):
    if STUNDEN:
        import lauge_stunden
        print(f"Stundentemperaturen: {lauge_stunden.speichere_om(STUNDEN)} Tagesdateien geschrieben")
        STUNDEN.clear()
    for L, ms in neu.items():
        for m, werte in ms.items():
            speichere(m, werte, L)
            print(f"{MODELLE[m]} (Vorlauf {L} Tag{'e' if L > 1 else ''}): {len(werte)} Station-Tage gespeichert")


LOKAL = {"meteofrance_arome_france": "arome", "chmi_aladin_central_europe_2km": "aladin",
         "dmi_harmonie_arome_europe": "harmonie"}   # nur Vorlauf 1


def luecken_aus_eingang(heute):
    """Johnny 17.12.: In der frühen Verifikation (06/18 UTC) fehlten für den laufenden Tag alle
    Open-Meteo-Modelle, weil der normale Abruf erst am Folgetag ab 08 UTC kommt. Die Vorhersagen liegen
    aber längst im eigenen Eingang. Deshalb bei jedem Lauf, ohne Abruf: für heute−4 bis heute jede fehlende
    Station/Tag übernehmen (Globalmodelle Vorlauf 1–3, AROME/ALADIN Vorlauf 1). Vorhandene Werte bleiben."""
    namen = {n: k for k, n in MODELLE.items()}
    n = 0
    for L in (1, 2, 3):
        neu = {}
        for k in range(5):
            d = heute - timedelta(days=k)
            abruf = (d - timedelta(days=L)).isoformat()
            dateien = [(EINGANG / f"{abruf}.csv.gz", None)]
            if L == 1:
                dateien += [(EINGANG / f"{abruf}_{e}.csv.gz", kurz) for kurz, e in LOKAL.items()]
            for pfad, kurz in dateien:
                if not pfad.exists():
                    continue
                with gzip.open(pfad, "rt", encoding="utf-8") as f:
                    for r in csv.DictReader(f, delimiter=";"):
                        m = kurz or namen.get(r["modell"])
                        if not m or r["datum"] != d.isoformat():
                            continue
                        w = {g: float(r[g]) for g in GROESSEN if r.get(g) not in (None, "")}
                        if w:
                            neu.setdefault(m, {})[(r["station"], r["datum"])] = w
        for m, werte in neu.items():
            monate = {}
            for key in werte:
                monate.setdefault(key[1][:7], None)
            da = set()
            for monat in monate:
                da |= set(lade_monat(m, monat, L))
            fehlt = {key: w for key, w in werte.items() if key not in da}
            if fehlt:
                speichere(m, fehlt, L)
                n += len(fehlt)
    if n:
        print(f"Aus eigenem Eingang ergänzt (laufender Tag und Lücken, ohne Abruf): {n} Station-Tage")
    return n


def main():
    heute = datetime.now(timezone.utc).date()
    try:
        luecken_aus_eingang(heute)
    except Exception as e:  # noqa
        print("Lücken aus Eingang nicht ergänzt:", e)
    stand = ZIEL / "stand.txt"
    if datetime.now(timezone.utc).hour < 8 and not BACKFILL:
        print("Vor 08 UTC: Niederschlag des Vortags noch nicht vollständig, später.")
        return 0
    marke = ziel(2) / "rueckwaerts.txt"       # früheste Tag mit Vorlauf 2/3
    marke_tag = ziel(2) / "rueckwaerts_stand.txt"  # an welchem Tag zuletzt nachgeholt
    normal = BACKFILL or not (stand.exists() and stand.read_text().strip() == heute.isoformat())
    etappe = not (marke_tag.exists() and marke_tag.read_text().strip() == heute.isoformat())
    if not normal and not etappe:
        print("Open-Meteo heute schon geladen.")
        return 0

    mos = v.lade_mosmix_stationen()
    cdc = v.lade_cdc_stationen()
    ids = sorted(v.ordne_zu(cdc, mos))
    tage_zurueck = max(BACKFILL, 4)
    erster = heute - timedelta(days=tage_zurueck)
    letzter_tag = heute - timedelta(days=1)  # letzter vollständiger Tag
    if normal:
        print(f"{len(ids)} Stationen, Tage {erster} bis {letzter_tag}, Vorlauf 1–3 Tage, Modelle {', '.join(MODELLE.values())}")
        neu, fehlend = aus_eingang(ids, erster, letzter_tag)
        n = sum(len(w) for ms in neu.values() for w in ms.values())
        print(f"Aus eigenem Eingang (daten/lauge/eingang): {n} Station-Tage"
              + (", Previous Runs für " + ", ".join(f"Vorlauf {L}: {min(t)}–{max(t)}" for L, t in sorted(fehlend.items()))
                 if fehlend else ", keine Previous Runs nötig"))
        if fehlend:
            von = min(min(t) for t in fehlend.values())
            bis = max(max(t) for t in fehlend.values())
            try:
                pr = lade(cdc, ids, von, bis, sorted(fehlend), heute, zweck="Previous Runs")
            except RuntimeError:
                sichern(neu)          # eigener Eingang schon sichern, Lücken im nächsten Lauf
                return 0
            # nur die fehlenden Tage übernehmen, die Stundenwerte sammelt lade() selbst
            for L, ms in pr.items():
                tage = {t.isoformat() for t in fehlend[L]}
                for m, werte in ms.items():
                    neu[L][m].update({k: w for k, w in werte.items() if k[1] in tage})
        sichern(neu)
        ZIEL.mkdir(parents=True, exist_ok=True)
        stand.write_text(heute.isoformat())

    # Vorlauf 2 und 3 Tage rückwirkend nachholen, eine Etappe pro Tag (Tageslimit von Open-Meteo)
    frueheste = date.fromisoformat(marke.read_text().strip()) if marke.exists() else letzter_tag + timedelta(days=1)
    grenze = heute - timedelta(days=RUECKWAERTS_TAGE)
    # Open-Meteo erlaubt auch nur 5000 Einheiten je Stunde: Etappe nie im selben Lauf wie der normale Abruf
    if normal and etappe and frueheste > grenze:
        print("Vorlauf 2/3 nachholen: im nächsten Lauf (Stundenlimit)")
    elif etappe and frueheste > grenze:
        von = max(grenze, frueheste - timedelta(days=ETAPPE))
        bis = frueheste - timedelta(days=1)
        print(f"Vorlauf 2/3 nachholen: {von} bis {bis}")
        try:
            sichern(lade(cdc, ids, von, bis, [2, 3], heute))
        except RuntimeError:
            return 0
        frueheste = von
        ziel(2).mkdir(parents=True, exist_ok=True)
        marke.write_text(frueheste.isoformat())
        marke_tag.write_text(heute.isoformat())
    return 0


if __name__ == "__main__":
    sys.exit(main())
