"""
AROME (Météo-France, 2,5 km, Gebiet bis etwa 16° Ost) über Open-Meteo, nur Vorlauf 1 Tag (Johnny, 14.12.):
ein Lauf am Tag reicht, damit AROME in die Verifikation und ins Lauge-MOS einfließt.

- Vergangene Tage: Previous Runs (previous_day1) -> daten/openmeteo/meteofrance_arome_france/JJJJ-MM.csv.gz
  (gleiches Format wie die anderen Open-Meteo-Modelle). Beim ersten Mal 90 Tage in Etappen zu 11 Tagen.
- Morgen: einmal am Tag ab 08 UTC der aktuelle Lauf -> daten/lauge/eingang/JJJJ-MM-TT_arome.csv.gz
  (fester Eingang der verifizierten Lauge-Prognose, wie die anderen Modelle).
AROME rechnet nur rund 42–51 h voraus: Größen, deren Zeitfenster nicht ganz abgedeckt ist, bleiben leer.
Kosten: ~530 Einheiten am Tag (5 Größen, 528 Stationen), Etappen je ~530.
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


def abruf(api, cdc, ids, hourly, start, ende, zweck):
    if not om.buche(om.einheiten(len(ids), len(hourly), (ende - start).days + 1), zweck, om.reserve_updates()):
        raise RuntimeError("Kontingent")
    for b in range(0, len(ids), BLOCK):
        block = ids[b:b + BLOCK]
        url = (f"{api}?latitude={','.join(str(cdc[i]['lat']) for i in block)}"
               f"&longitude={','.join(str(cdc[i]['lon']) for i in block)}"
               f"&elevation={','.join(str(cdc[i]['hoehe']) for i in block)}"
               f"&hourly={','.join(hourly)}&models={KURZ}"
               f"&start_date={start.isoformat()}&end_date={ende.isoformat()}&timezone=UTC&wind_speed_unit=ms")
        antwort = om.hole_json(url)
        for sid, x in zip(block, antwort if isinstance(antwort, list) else [antwort]):
            yield sid, x.get("hourly", {})
        time.sleep(max(1.0, len(block) * ((len(hourly) + 9) // 10) / 600 * 60 * 1.1))


def vergangen(cdc, ids, von, bis, heute):
    # echte Tx/Tn, falls das Modell sie liefert (7 statt 5 Größen kosten gleich viel)
    extra = om.EXTREME if KURZ in om.extrem_modelle(cdc, ids) else []
    hourly = [f"{x}_previous_day1" for x in om.VARS + extra]
    neu = {}
    for sid, h in abruf(om.API, cdc, ids, hourly, von - timedelta(days=1), min(heute, bis + timedelta(days=1)),
                        NAME):
        reihen = {x: h.get(f"{x}_previous_day1") for x in om.VARS + extra}
        d = von
        while d <= bis:
            w = om.tageswerte(h.get("time", []), reihen, d)
            if w:
                neu[(sid, d.isoformat())] = w
            d += timedelta(days=1)
    om.speichere(KURZ, neu, 1)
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
    sys.exit(main())
