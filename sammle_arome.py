"""
AROME (Météo-France, 2,5 km, Gebiet bis etwa 16° Ost) über Open-Meteo, nur Vorlauf 1 Tag (Johnny, 14.12.):
ein Lauf am Tag reicht, damit AROME in die Verifikation und ins Lauge-MOS einfließt.

- Vergangene Tage: Previous Runs (previous_day1) -> daten/openmeteo/meteofrance_arome_france/JJJJ-MM.csv.gz
  (gleiches Format wie die anderen Open-Meteo-Modelle). Beim ersten Mal 90 Tage in Etappen zu 11 Tagen.
- Morgen: einmal am Tag ab 08 UTC der aktuelle Lauf -> daten/lauge/eingang/JJJJ-MM-TT_arome.csv.gz
  (fester Eingang der verifizierten Lauge-Prognose, wie die anderen Modelle).
AROME rechnet nur rund 42–51 h voraus: Größen, deren Zeitfenster nicht ganz abgedeckt ist, bleiben leer.
Kosten: ~530 Einheiten am Tag (5 Größen, 528 Stationen), Etappen je ~530.

Seit 17.12. (Kontingent sparen, Johnnys Wahl): AROME und ALADIN kommen in EINER Anfrage (2 Modelle x 5 Größen
= 10 Größen = eine Einheit je Station), für gestern und für morgen. Das spart ~1050 Einheiten am Tag.
Nur das Nachladen alter Tage (Etappen) läuft noch je Modell, bis beide 90 Tage haben.
Seit 2.1.2027 kommt HARMONIE (DMI) in derselben Anfrage dazu (siehe ZUSAMMEN).
Aufruf: python sammle_arome.py (sammle_aladin.py tut nichts mehr).
"""
import json
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import sammle_openmeteo as om
import verifiziere as v

KURZ = "meteofrance_arome_france"
NAME = "AROME"
ENDUNG = "arome"   # Eingangsdatei daten/lauge/eingang/JJJJ-MM-TT_{ENDUNG}.csv.gz
BASIS = Path(__file__).resolve().parent
STAND = om.ZIEL / KURZ / "stand.json"
RUECKWAERTS = 90
ETAPPE = 11      # 11 Tage + Rand = eine 14-Tage-Einheit
BLOCK = 50


# Beide Modelle: Kurzname -> (Name, Eingangsendung)
# Seit 2.1.2027 (Johnny) dazu HARMONIE (DMI HARMONIE AROME Europe, 2 km, ganz Deutschland mit Alpen): 3 Modelle x 5 Größen
# = 15 Größen = zwei Einheiten je Station, +528 je Abruf, +1.056 am Tag (gestern und morgen). Alte Tage lädt es in Etappen
# nach (Previous Runs ab 2.10.2026), wie AROME und ALADIN am Anfang.
ZUSAMMEN = {"meteofrance_arome_france": ("AROME", "arome"), "chmi_aladin_central_europe_2km": ("ALADIN", "aladin"),
            "dmi_harmonie_arome_europe": ("HARMONIE", "harmonie")}


def abruf(api, cdc, ids, hourly, start, ende, zweck, modelle=None):
    """hourly: Größen; mit mehreren Modellen zählt Open-Meteo Größen x Modelle."""
    modelle = modelle or [KURZ]
    n_groessen = len(hourly) * len(modelle)
    if not om.buche(om.einheiten(len(ids), n_groessen, (ende - start).days + 1), zweck, om.reserve_updates()):
        raise RuntimeError("Kontingent")
    for b in range(0, len(ids), BLOCK):
        block = ids[b:b + BLOCK]
        url = (f"{api}?latitude={','.join(str(cdc[i]['lat']) for i in block)}"
               f"&longitude={','.join(str(cdc[i]['lon']) for i in block)}"
               f"&elevation={','.join(str(cdc[i]['hoehe']) for i in block)}"
               f"&hourly={','.join(hourly)}&models={','.join(modelle)}"
               f"&start_date={start.isoformat()}&end_date={ende.isoformat()}&timezone=UTC&wind_speed_unit=ms")
        antwort = om.hole_json(url)
        for sid, x in zip(block, antwort if isinstance(antwort, list) else [antwort]):
            yield sid, x.get("hourly", {})
        time.sleep(max(1.0, len(block) * ((n_groessen + 9) // 10) / 600 * 60 * 1.1))


def vergangen(cdc, ids, von, bis, heute):
    # echte Tx/Tn, falls das Modell sie liefert (7 statt 5 Größen kosten gleich viel)
    extra = om.EXTREME if KURZ in om.extrem_modelle(cdc, ids) else []
    hourly = [f"{x}_previous_day1" for x in om.VARS + extra]
    neu = {}
    import lauge_stunden as ls
    stunden = {}
    tage = [von + timedelta(days=k) for k in range((bis - von).days + 1)]
    for sid, h in abruf(om.API, cdc, ids, hourly, von - timedelta(days=1), min(heute, bis + timedelta(days=1)),
                        NAME):
        reihen = {x: h.get(f"{x}_previous_day1") for x in om.VARS + extra}
        for x in om.VARS:
            ls.sammle_lokal(stunden, h.get("time", []), sid, reihen.get(x), NAME, tage, x)
        d = von
        while d <= bis:
            w = om.tageswerte(h.get("time", []), reihen, d)
            if w:
                neu[(sid, d.isoformat())] = w
            d += timedelta(days=1)
    om.speichere(KURZ, neu, 1)
    ls.speichere_lokal(stunden)
    print(f"{NAME}: {len(neu)} Station-Tage {von} bis {bis} gespeichert")
    return len(neu)


def morgen(cdc, ids, heute):
    import lauge_mos
    pfad = lauge_mos.ZIEL / "eingang" / f"{heute.isoformat()}_{ENDUNG}.csv.gz"
    if pfad.exists() or datetime.now(timezone.utc).hour < 8:
        return
    tag = heute + timedelta(days=1)
    zeilen = []
    for sid, h in abruf("https://api.open-meteo.com/v1/forecast", cdc, ids, om.VARS, heute, tag + timedelta(days=1),
                        f"{NAME} morgen"):
        w = om.tageswerte(h.get("time", []), {x: h.get(x) for x in om.VARS}, tag)
        if w:
            zeilen.append({"station": sid, "datum": tag.isoformat(), "modell": NAME, **{g: f"{w[g]:.2f}" for g in w}})
    lauge_mos.schreibe_eingang(pfad, zeilen)
    print(f"{NAME}: Vorhersage für {tag}: {len(zeilen)} Stationen")


def _reihe(h, var, m, modelle):
    return h.get(f"{var}_{m}") if len(modelle) > 1 else h.get(var)


def vergangen_zusammen(cdc, ids, von, bis, heute):
    """Gestern (und die Tage davor) für AROME und ALADIN in einer Anfrage."""
    modelle = list(ZUSAMMEN)
    # echte Tx/Tn nur, wenn sie ohne Mehrkosten hineinpassen (höchstens 10 Größen x Modelle)
    ext = [m for m in om.extrem_modelle(cdc, ids) if m in ZUSAMMEN]
    extra = om.EXTREME if ext and (len(om.VARS) + len(om.EXTREME)) * len(modelle) <= 10 else []
    hourly = [f"{x}_previous_day1" for x in om.VARS + extra]
    neu = {m: {} for m in modelle}
    import lauge_stunden as ls
    stunden = {}
    tage = [von + timedelta(days=k) for k in range((bis - von).days + 1)]
    for sid, h in abruf(om.API, cdc, ids, hourly, von - timedelta(days=1), min(heute, bis + timedelta(days=1)),
                        "Lokalmodelle", modelle):
        for m in modelle:
            for x in om.VARS:
                ls.sammle_lokal(stunden, h.get("time", []), sid, _reihe(h, f"{x}_previous_day1", m, modelle),
                                ZUSAMMEN[m][0], tage, x)
            reihen = {x: _reihe(h, f"{x}_previous_day1", m, modelle) for x in om.VARS + (extra if m in ext else [])}
            d = von
            while d <= bis:
                w = om.tageswerte(h.get("time", []), reihen, d)
                if w:
                    neu[m][(sid, d.isoformat())] = w
                d += timedelta(days=1)
    ls.speichere_lokal(stunden)
    for m in modelle:
        om.speichere(m, neu[m], 1)
        print(f"{ZUSAMMEN[m][0]}: {len(neu[m])} Station-Tage {von} bis {bis} gespeichert")


def morgen_zusammen(cdc, ids, heute):
    import lauge_mos
    pfade = {m: lauge_mos.ZIEL / "eingang" / f"{heute.isoformat()}_{e}.csv.gz" for m, (_, e) in ZUSAMMEN.items()}
    modelle = [m for m, p in pfade.items() if not p.exists()]
    if not modelle or datetime.now(timezone.utc).hour < 8:
        return
    tag = heute + timedelta(days=1)
    zeilen = {m: [] for m in modelle}
    import lauge_stunden as ls
    stunden = {}
    prognose = {ZUSAMMEN[m][0]: {} for m in modelle}   # Stundenwerte heute bis übermorgen (Anzeige)
    for sid, h in abruf("https://api.open-meteo.com/v1/forecast", cdc, ids, om.VARS, heute, tag + timedelta(days=1),
                        "Lokalmodelle morgen", modelle):
        for m in modelle:
            for var, k in PROGNOSE_VARS.items():
                reihe = _reihe(h, var, m, modelle) or []
                werte = {t[:13]: round(v, 2) for t, v in zip(h.get("time", []), reihe) if v is not None}
                if werte:
                    prognose[ZUSAMMEN[m][0]].setdefault(k, {})[sid] = werte
            for x in om.VARS:
                ls.sammle_lokal(stunden, h.get("time", []), sid, _reihe(h, x, m, modelle), ZUSAMMEN[m][0], [tag], x)
            w = om.tageswerte(h.get("time", []), {x: _reihe(h, x, m, modelle) for x in om.VARS}, tag)
            if w:
                zeilen[m].append({"station": sid, "datum": tag.isoformat(), "modell": ZUSAMMEN[m][0],
                                  **{g: f"{w[g]:.2f}" for g in w}})
    ls.speichere_lokal(stunden)
    speichere_prognose_rr(prognose)
    for m in modelle:
        lauge_mos.schreibe_eingang(pfade[m], zeilen[m])
        print(f"{ZUSAMMEN[m][0]}: Vorhersage für {tag}: {len(zeilen[m])} Stationen")


PROGNOSE_RR = om.ZIEL.parent / "stunden" / "lokal_rr" / "prognose.json.gz"
# Open-Meteo-Größe -> Kürzel; Wind in m/s (abruf), Sonne in Sekunden je Stunde
PROGNOSE_VARS = {"precipitation": "rr", "wind_gusts_10m": "fx", "wind_speed_10m": "ff", "sunshine_duration": "sd"}


def speichere_prognose_rr(prognose):
    """Stundenwerte von AROME und ALADIN für heute bis übermorgen (Johnny 19.12.: Wetterablauf stündlich aus den
    Lokalmodellen): Niederschlag, Böe, Wind, Sonne. Die Vorhersageseite verteilt damit die Lauge-Werte auf die Stunden.
    {"abruf": ISO, "AROME": {"rr": {station: {"JJJJ-MM-TTTHH": wert}}, "fx": …}, "ALADIN": …}; ohne neuen Abruf bleibt das Alte."""
    import gzip
    import json
    alt = {}
    if PROGNOSE_RR.exists():
        try:
            with gzip.open(PROGNOSE_RR, "rt", encoding="utf-8") as f:
                alt = json.load(f)
        except Exception:  # noqa
            alt = {}
    neu = {**alt, **{m: v for m, v in prognose.items() if v},
           "abruf": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%MZ")}
    PROGNOSE_RR.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(PROGNOSE_RR, "wt", encoding="utf-8") as f:
        json.dump(neu, f, separators=(",", ":"))
    print("Stundenwerte Lokalmodelle:", {m: {k: len(x) for k, x in v.items()} for m, v in prognose.items()})


def _stand(m):
    p = om.ZIEL / m / "stand.json"
    return p, (json.loads(p.read_text()) if p.exists() else {})


def main_zusammen():
    """Tageslauf für beide Modelle; Etappen (90 Tage zurück) noch je Modell."""
    global KURZ, NAME, ENDUNG, STAND
    heute = datetime.now(timezone.utc).date()
    mos = v.lade_mosmix_stationen()
    cdc = v.lade_cdc_stationen()
    ids = sorted(v.ordne_zu(cdc, mos))
    staende = {m: _stand(m) for m in ZUSAMMEN}
    # Erst die Vorhersage für morgen (Eingang fürs Lauge-MOS), dann die Vergangenheit: reicht das Kontingent
    # nur für einen Abruf, fehlt sonst ein Modell im Eingang (17.12.: ALADIN fehlte so)
    try:
        morgen_zusammen(cdc, ids, heute)
    except RuntimeError:
        print("AROME/ALADIN/HARMONIE morgen: Open-Meteo-Kontingent reicht gerade nicht, später.")
    try:
        offen = [m for m, (_, st) in staende.items() if st.get("tag") != heute.isoformat()]
        if offen and datetime.now(timezone.utc).hour >= 8:
            vergangen_zusammen(cdc, ids, heute - timedelta(days=4), heute - timedelta(days=1), heute)
            for m in ZUSAMMEN:
                staende[m][1]["tag"] = heute.isoformat()
        else:
            for m, (_, st) in staende.items():
                if st.get("etappe") == heute.isoformat():
                    continue
                frueh = date.fromisoformat(st.get("frueheste", (heute - timedelta(days=4)).isoformat()))
                if frueh > heute - timedelta(days=RUECKWAERTS):
                    KURZ, NAME = m, ZUSAMMEN[m][0]
                    von = max(heute - timedelta(days=RUECKWAERTS), frueh - timedelta(days=ETAPPE))
                    vergangen(cdc, ids, von, frueh - timedelta(days=1), heute)
                    st["frueheste"] = von.isoformat()
                    st["etappe"] = heute.isoformat()
                    break   # höchstens eine Etappe je Lauf
            else:
                # keine Etappe in diesem Lauf: Stundentemperaturen der Lokalmodelle nachladen (Johnny 17.12.)
                import lauge_stunden
                lauge_stunden.nachladen_lokal(cdc, ids)
    except RuntimeError:
        print("AROME/ALADIN: Open-Meteo-Kontingent reicht gerade nicht, später.")
    for m, (p, st) in staende.items():
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(st))
    return 0


def main():
    heute = datetime.now(timezone.utc).date()
    stand = json.loads(STAND.read_text()) if STAND.exists() else {}
    mos = v.lade_mosmix_stationen()
    cdc = v.lade_cdc_stationen()
    ids = sorted(v.ordne_zu(cdc, mos))
    try:
        if stand.get("tag") != heute.isoformat() and datetime.now(timezone.utc).hour >= 8:
            vergangen(cdc, ids, heute - timedelta(days=4), heute - timedelta(days=1), heute)
            stand["tag"] = heute.isoformat()
        elif stand.get("etappe") != heute.isoformat():
            frueh = date.fromisoformat(stand.get("frueheste", (heute - timedelta(days=4)).isoformat()))
            if frueh > heute - timedelta(days=RUECKWAERTS):
                von = max(heute - timedelta(days=RUECKWAERTS), frueh - timedelta(days=ETAPPE))
                vergangen(cdc, ids, von, frueh - timedelta(days=1), heute)
                stand["frueheste"] = von.isoformat()
                stand["etappe"] = heute.isoformat()
        morgen(cdc, ids, heute)
    except RuntimeError:
        print(f"{NAME}: Open-Meteo-Kontingent reicht gerade nicht, später.")
    STAND.parent.mkdir(parents=True, exist_ok=True)
    STAND.write_text(json.dumps(stand))
    return 0


if __name__ == "__main__":
    sys.exit(main_zusammen())
