"""
Bewölkung nach Stockwerken für das Lauge-MOS: ECMWF-IFS, GFS und UKMO über Open-Meteo auf dem
groben Gitter der Strömung (56 Punkte statt 528 Stationen, schont das Kontingent).

Johnnys Erfahrung: Im Winter treffen ICON und ICON-D2 die tiefen Wolken bei Inversionslagen oft gut
und damit auch die Temperatur, mittelhohe und hohe Wolken werden gern überschätzt (Warmfronten, die
nur Schleierwolken bringen). Die Lernstufe bekommt deshalb jede Schicht getrennt. ICON-D2/EU und
DWD-MOSMIX liefern ihre Wolken direkt (sammle_icon.py, sammle_mosmix.py), dieses Skript die übrigen.

daten/wolken/wolken.json:
  {"JJJJ-MM-TT": {"1": {"ECMWF-IFS": [[n_nacht, n_tag, nl_nacht, nl_tag, nmh_nacht, nmh_tag], ...], ...}, "2": ...}}
Nacht = 19–06 UTC (vor dem Tag), Tag = 07–18 UTC, Werte in %, nmh = Maximum aus mittel und hoch.
Kosten: ~450 Einheiten am Tag, einmalig ~2400 für 90 Tage rückwirkend. Dazu Höhenlage (14 Felder 950–300 hPa, ECMWF, halbes Gitter): ~60 am Tag plus Rückblick in 14-Tage-Etappen zu ~60.
"""
import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import sammle_openmeteo as om
from sammle_stroemung import GITTER

BASIS = Path(__file__).resolve().parent
ZIEL = BASIS / "daten" / "wolken"
DATEI = ZIEL / "wolken.json"
MODELLE = {"ecmwf_ifs": "ECMWF-IFS", "gfs_global": "GFS", "ukmo_global_deterministic_10km": "UKMO"}
VARS = ["cloud_cover", "cloud_cover_low", "cloud_cover_mid", "cloud_cover_high"]
RUECKWAERTS = 90
SCHLUESSEL = ["n_nacht", "n_tag", "nl_nacht", "nl_tag", "nmh_nacht", "nmh_tag"]


def tageswolken(zeiten, h, tag, endung):
    """[n_nacht, n_tag, nl_nacht, nl_tag, nmh_nacht, nmh_tag] oder None."""
    idx = {t: i for i, t in enumerate(zeiten)}

    def serie(var, a, b):
        werte = h.get(var + endung) or []
        out = []
        for st in range(a, b + 1):
            t = (datetime(tag.year, tag.month, tag.day) + timedelta(hours=st)).strftime("%Y-%m-%dT%H:%M")
            i = idx.get(t)
            if i is None or i >= len(werte) or werte[i] is None:
                return None
            out.append(werte[i])
        return out

    erg = []
    for a, b in ((-5, 6), (7, 18)):
        s = serie("cloud_cover", a, b)
        erg.append(round(sum(s) / len(s)) if s else None)
    for a, b in ((-5, 6), (7, 18)):
        s = serie("cloud_cover_low", a, b)
        erg.append(round(sum(s) / len(s)) if s else None)
    for a, b in ((-5, 6), (7, 18)):
        m, hh = serie("cloud_cover_mid", a, b), serie("cloud_cover_high", a, b)
        erg.append(round(sum(max(x, y) for x, y in zip(m, hh)) / len(m)) if m and hh else None)
    return None if all(x is None for x in erg) else erg


def abfrage(api, hourly, start, ende):
    url = (f"{api}?latitude={','.join(str(p[0]) for p in GITTER)}"
           f"&longitude={','.join(str(p[1]) for p in GITTER)}"
           f"&hourly={hourly}&models={','.join(MODELLE)}&start_date={start.isoformat()}&end_date={ende.isoformat()}"
           f"&timezone=UTC")
    antwort = om.hole_json(url)
    return antwort if isinstance(antwort, list) else [antwort]


def uebernehmen(daten, antwort, tag, L, suffix):
    n = 0
    for kurz, name in MODELLE.items():
        werte = [tageswolken(x["hourly"]["time"], x["hourly"], tag, f"{suffix}_{kurz}") for x in antwort]
        if all(w is not None for w in werte):
            daten.setdefault(tag.isoformat(), {}).setdefault(str(L), {})[name] = werte
            n += 1
    return n


def main():
    heute = datetime.now(timezone.utc).date()
    daten = json.loads(DATEI.read_text(encoding="utf-8")) if DATEI.exists() else {}
    stand = daten.pop("_stand", "")
    daten.pop("_gitter", None)
    if stand == heute.isoformat():
        print("Wolken heute schon geladen.")
        try:
            hoehenlage(heute)
        except Exception as e:  # noqa
            print("Höhenlage fehlgeschlagen:", e)
        return 0
    letzter = heute - timedelta(days=1)
    n = 0
    for i, L in enumerate((1, 2, 3)):
        # je Vorlauf: 90 Tage nachladen, solange er noch lückenhaft ist (z. B. Kontingent am ersten Tag)
        vorhanden = sum(1 for k, x in daten.items() if k < heute.isoformat() and len(x.get(str(L), {})) == len(MODELLE))
        erster = heute - timedelta(days=RUECKWAERTS if vorhanden < 60 else 5)
        if i:
            time.sleep(65)
        hourly = ",".join(f"{x}_previous_day{L}" for x in VARS)
        if not om.buche(om.einheiten(len(GITTER), len(VARS) * len(MODELLE), (letzter - erster).days + 2), "Wolken",
                        om.reserve_updates()):
            continue
        antwort = abfrage("https://previous-runs-api.open-meteo.com/v1/forecast", hourly,
                          erster - timedelta(days=1), letzter)
        tag = erster
        while tag <= letzter:
            n += uebernehmen(daten, antwort, tag, L, f"_previous_day{L}")
            tag += timedelta(days=1)
    time.sleep(2)
    # Kommende drei Tage aus den aktuellen Läufen
    if om.buche(om.einheiten(len(GITTER), len(VARS) * len(MODELLE), 5), "Wolken"):
        antwort = abfrage("https://api.open-meteo.com/v1/forecast", ",".join(VARS), heute - timedelta(days=1),
                          heute + timedelta(days=3))
        for L in (1, 2, 3):
            n += uebernehmen(daten, antwort, heute + timedelta(days=L), L, "")
    ZIEL.mkdir(parents=True, exist_ok=True)
    grenze = (heute - timedelta(days=400)).isoformat()
    aus = {"_stand": heute.isoformat() if n else stand, "_gitter": GITTER,
           **{k: daten[k] for k in sorted(daten) if k >= grenze}}
    DATEI.write_text(json.dumps(aus, separators=(",", ":")), encoding="utf-8")
    print(f"Wolken: {n} Tag/Vorlauf/Modell-Felder gespeichert, {len(aus) - 2} Tage in der Ablage")
    try:
        hoehenlage(heute)
    except Exception as e:  # noqa
        print("Höhenlage fehlgeschlagen:", e)
    arome_probe(heute)
    return 0


# ---------------------------------------------------------------- Höhenlage (Johnny, 14.12.)
# Geopotential 500 hPa und Temperatur 850 hPa (ECMWF-IFS, 12 UTC) auf dem Gitter, um Trog/Rücken und
# Lagenwechsel zu erkennen, dazu T500 (Kaltlufttropfen), Feuchte 925/850/500 hPa und Wind 925/850/700/500/300 hPa (Jetstream, Föhn):
# daten/wolken/hoehe.json {"_felder": HOEHE_VARS, "JJJJ-MM-TT": {"1": [[Werte in der Reihenfolge von HOEHE_VARS], ...]}}
HOEHE = ZIEL / "hoehe.json"
# Reihenfolge = Reihenfolge der Werte je Gitterpunkt (steht auch als "_felder" in der Datei)
# 19.12.: ECMWF hat keine 950-hPa-Fläche (Johnny bestätigt), Open-Meteo lehnte deshalb jede Abfrage mit
# HTTP 400 ab und die Ablage blieb leer. Jetzt 925 hPa, dazu 700 hPa (Kammhöhe der Alpen, Föhn).
HOEHE_VARS = ["geopotential_height_500hPa", "temperature_850hPa", "temperature_500hPa",      # Trog/Rücken, Kaltlufttropfen
              "relative_humidity_925hPa", "relative_humidity_850hPa", "relative_humidity_500hPa",
              "wind_speed_925hPa", "wind_direction_925hPa", "wind_speed_850hPa", "wind_direction_850hPa",
              "temperature_700hPa", "wind_speed_700hPa", "wind_direction_700hPa",
              "wind_speed_500hPa", "wind_direction_500hPa", "wind_speed_300hPa", "wind_direction_300hPa"]   # Jetstream


# Johnny (15.12.): gröber sammeln, damit das Open-Meteo-Kontingent für alle vier Lauge-Updates reicht.
# Halbes Gitter (jeder zweite Punkt), höchstens ein Versuch am Tag, Rückblick in Etappen zu 14 Tagen.
# Vorher buchte jeder Lauf ~110 Einheiten und speicherte nichts (Rückblick passte nie ins Kontingent).
HOEHE_GITTER = GITTER[::2]
ETAPPE = 14


def _zwoelf(x, tag, endung):
    h = x.get("hourly", {})
    zeiten = h.get("time", [])
    t = f"{tag.isoformat()}T12:00"
    if t not in zeiten:
        return None
    i = zeiten.index(t)
    w = [(h.get(v + endung) or [None] * len(zeiten))[i] for v in HOEHE_VARS]
    if w[0] is None:          # ohne Geopotential kein brauchbares Feld; einzelne fehlende Größen sind erlaubt
        return None
    return [None if x_ is None else round(x_, 1) for x_ in w]


def _abruf(basis, hourly, von, bis):
    url = (f"{basis}?latitude={','.join(str(p[0]) for p in HOEHE_GITTER)}"
           f"&longitude={','.join(str(p[1]) for p in HOEHE_GITTER)}"
           f"&hourly={hourly}&models=ecmwf_ifs025&start_date={von.isoformat()}&end_date={bis.isoformat()}&timezone=UTC")
    antwort = om.hole_json(url)
    return antwort if isinstance(antwort, list) else [antwort]


def hoehenlage(heute):
    daten = json.loads(HOEHE.read_text(encoding="utf-8")) if HOEHE.exists() else {}
    if daten.pop("_versuch", "") == heute.isoformat():
        return
    daten.pop("_stand", None)
    if daten.pop("_gitter", None) != json.loads(json.dumps(HOEHE_GITTER)) or daten.pop("_felder", HOEHE_VARS) != HOEHE_VARS:
        daten = {}      # Gitter oder Felder geändert: neu sammeln
    n = 0
    # 1) Kommende drei Tage (aktueller Lauf), zuerst, weil sie am wichtigsten sind
    if om.buche(om.einheiten(len(HOEHE_GITTER), len(HOEHE_VARS), 4), "Höhenlage"):
        antwort = _abruf("https://api.open-meteo.com/v1/forecast", ",".join(HOEHE_VARS), heute, heute + timedelta(days=3))
        for L in (1, 2, 3):
            tag = heute + timedelta(days=L)
            w = [_zwoelf(x, tag, "") for x in antwort]
            if all(x is not None for x in w):
                daten.setdefault(tag.isoformat(), {})[str(L)] = w
                n += 1
    # 2) Rückblick (Vorlauf 1) in Etappen: die jüngste noch fehlende Lücke von höchstens 14 Tagen
    letzter = heute - timedelta(days=1)
    fehlt = [letzter - timedelta(days=k) for k in range(RUECKWAERTS)
             if "1" not in daten.get((letzter - timedelta(days=k)).isoformat(), {})]
    if fehlt:
        bis = fehlt[0]
        von = max(fehlt[0] - timedelta(days=ETAPPE - 1), heute - timedelta(days=RUECKWAERTS))
        if om.buche(om.einheiten(len(HOEHE_GITTER), len(HOEHE_VARS), (bis - von).days + 1), "Höhenlage",
                    om.reserve_updates()):
            # Die Previous Runs führen keine Druckflächen (Probe 19.12.); die Forecast-API liefert für die
            # letzten 92 Tage die aneinandergereihten jüngsten Läufe (analysenah). Für den Lagenvergleich reicht das.
            antwort = _abruf("https://api.open-meteo.com/v1/forecast", ",".join(HOEHE_VARS), von, bis)
            tag = von
            while tag <= bis:
                w = [_zwoelf(x, tag, "") for x in antwort]
                if all(x is not None for x in w):
                    daten.setdefault(tag.isoformat(), {})["1"] = w
                    n += 1
                tag += timedelta(days=1)
    HOEHE.write_text(json.dumps({"_versuch": heute.isoformat(), "_gitter": HOEHE_GITTER, "_felder": HOEHE_VARS,
                                 **{k: daten[k] for k in sorted(daten)}}, separators=(",", ":")), encoding="utf-8")
    print(f"Höhenlage (halbes Gitter, {len(HOEHE_GITTER)} Punkte): {n} Tag/Vorlauf-Felder gespeichert, "
          f"{len(daten)} Tage in der Ablage")


def arome_probe(heute):
    """Einmal am Tag prüfen (1 Punkt, 1 Einheit), ob Open-Meteo AROME in den Previous Runs führt. Nur Ausgabe im Log."""
    for modell in ("meteofrance_arome_france", "meteofrance_arome_france_hd"):
        try:
            if not om.buche(1, "AROME-Probe"):
                return
            url = ("https://previous-runs-api.open-meteo.com/v1/forecast?latitude=52.45&longitude=13.3"
                   f"&hourly=temperature_2m_previous_day1,cloud_cover_low_previous_day1&models={modell}"
                   f"&start_date={(heute - timedelta(days=20)).isoformat()}&end_date={(heute - timedelta(days=1)).isoformat()}")
            h = om.hole_json(url, versuche=1).get("hourly", {})
            t = [x for x in h.get("temperature_2m_previous_day1") or [] if x is not None]
            c = [x for x in h.get("cloud_cover_low_previous_day1") or [] if x is not None]
            print(f"AROME-Probe {modell}: {len(t)} Stundenwerte Temperatur, {len(c)} tiefe Wolken (Vorlauf 1, 20 Tage, Berlin)")
        except Exception as e:  # noqa
            print(f"AROME-Probe {modell}: nicht verfügbar ({e})")


def fuer_stationen(stat_latlon):
    """Liefert f(tag, vorlauf) -> {Modellname: Array (N, 6)} (inverse Distanz der vier nächsten Gitterpunkte)."""
    import numpy as np
    if not DATEI.exists():
        return lambda tag, L: {}
    daten = json.loads(DATEI.read_text(encoding="utf-8"))
    gitter = np.array(daten.get("_gitter") or GITTER, dtype=float)
    st = np.asarray(stat_latlon, dtype=float)
    dx = (st[:, None, 1] - gitter[None, :, 1]) * np.cos(np.radians(st[:, None, 0]))
    dy = st[:, None, 0] - gitter[None, :, 0]
    nah = np.argsort(np.hypot(dx, dy), 1)[:, :4]
    w = 1.0 / np.maximum(np.take_along_axis(np.hypot(dx, dy), nah, 1), 0.05) ** 2
    w /= w.sum(1, keepdims=True)

    def f(tag, L):
        out = {}
        for name, werte in daten.get(tag.isoformat(), {}).get(str(L), {}).items():
            a = np.array([[np.nan if x is None else x for x in z] for z in werte], dtype=float)
            out[name] = (a[nah] * w[..., None]).sum(1)
        return out
    return f


if __name__ == "__main__":
    raise SystemExit(main())
