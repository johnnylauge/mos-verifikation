"""
Lauge-MOS: eigenes Multi-Modell-MOS, das aus den gesammelten Vorhersagen und
den Messungen täglich dazulernt.

Eingänge je Station und Tag (alle für den Folgetag gerechnet, wie auf der Seite):
  MOSMIX, ICON-D2, ICON-EU, ECMWF-IFS, ECMWF-AIFS, GFS, UKMO
  + Großwetterlage und Satellit (daten/wetterlage/wetterlage.json, sammle_wetterlage.py)

Stufe 1, Korrektur und Gewichtung: Für jedes Modell, jede Größe und jede Station
wird der Fehler der letzten Wochen verfolgt (exponentiell gewichtet, Halbwert
etwa 2 Wochen; Stationswerte zum bundesweiten Wert hin geschrumpft). Jede
Vorhersage wird um ihren Bias korrigiert, dann werden die Modelle mit 1/MSE
gewichtet gemittelt. Neue Modelle (z. B. MOSMIX ab Dezember) bekommen Gewicht,
sobald sie ein paar Tage Erfahrung haben.

Stufe 2, Lernstufe: Gradient Boosting lernt den verbleibenden Fehler aus der
Lage: Abweichung der einzelnen Modelle vom Mittel, Modellstreuung, die
Vorhersagen der anderen Größen (Sonne, Wind, Niederschlag, Spanne Tmax/Tmin),
Stationshöhe und -lage, Großwetterlage (Jenkinson-Collison, DWD-Kürzel, T850,
Inversion, Bewölkung, Hochnebel) und EUMETSAT-Klarheitsindex.

Vorlauf 1, 2 und 3 Tage (bis 72 h) werden getrennt gerechnet und gelernt, jeweils
mit den Eingängen desselben Vorlaufs (ICON-D2 nur 1 Tag).

Streng ohne Blick in die Zukunft: Ausgabetag ist D-L (L = Vorlauf). Gelernt wird
nur mit Messungen bis D-L-1 (die Messung des Ausgabetags liegt dann noch nicht
vor), die Wetterlage stammt von D-L-1. Rückwirkend gerechnete Tage werden genauso behandelt und als
"nachgerechnet" markiert, Prognosen vor Tagesbeginn als "live". Ein einmal
gespeicherter Tag wird nach seinem Beginn nicht mehr verändert.

Hinweise (hinweise.txt): Eigene Vorgaben wie "Inversion, ICON-D2 stärker"
verschieben die Gewichte. Lauge-MOS rechnet dann zusätzlich ohne Hinweis
und speichert beides, damit man sieht, ob der Hinweis geholfen hat.

Zusätzlich: Niederschlagswahrscheinlichkeit (>= 0,1 mm, eigener Klassifikator) und eine
Vorhersagetabelle mit Wettersymbol für ausgewählte Orte (prognose_tabelle).

Ergebnis: daten/lauge/JJJJ-MM.csv.gz und info.json (Vorlauf 1), daten/lauge/tag2/, tag3/
Benötigt numpy und scikit-learn. Aufruf über verifiziere.py.
"""
import csv
import gzip
import json
import math
import os
import re
import time
import urllib.request
import warnings
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import numpy as np

BASIS = Path(__file__).resolve().parent
DATEN = BASIS / "daten"
ZIEL = DATEN / "lauge"
HINWEISE = BASIS / "hinweise.txt"
EINGRIFFE = BASIS / "eingriffe.json"   # Johnnys Eingriffe per Polygon (Vorhersageseite, Button „Eingreifen“)

NAME = "Lauge-MOS"
GROESSEN = ["tmax", "tmin", "tmit", "rr", "fx", "ff", "sd"]
# Bedeckungsgrad (%) gesamt, tief, mittelhoch/hoch, Nacht 19–06 und Tag 07–18 UTC: nur Merkmal, keine Zielgröße.
# Johnny: ICON trifft die tiefen Wolken bei winterlichen Inversionen oft gut, mittelhohe/hohe Wolken
# (Warmfront mit nur Schleierwolken) werden gern überschätzt. Die Lernstufe sieht deshalb jede Schicht getrennt.
WOLKEN = ["n_nacht", "n_tag", "nl_nacht", "nl_tag", "nmh_nacht", "nmh_tag"]
# Größen, die ein Modell nicht ins Lauge-MOS gibt. HARMONIE (Rücktest 2.1.2027, 3.12.–1.1., 13.400 Station-Tage):
# Tmax 0,750 -> 0,746, Tmin 0,774 -> 0,772, Böe 1,140 -> 1,130, Sonne 0,706 -> 0,696, aber Niederschlag 1,365 -> 1,383
# und Wind 0,406 -> 0,413 schlechter; Wolken von HARMONIE brachten nichts (Sonne 0,709, Tmin in trüben Nächten gleich).
OHNE_GROESSE = {"HARMONIE": ("rr", "ff")}
EIN = ["MOSMIX", "ICON-D2", "ICON-EU", "ECMWF-IFS", "ECMWF-AIFS", "GFS", "UKMO", "AROME", "ALADIN", "HARMONIE"]
# Temperatur der freien Atmosphäre in Stationshöhe für die Gipfel (sammle_profil.py, Johnny 17.12.):
# erst nach dem Rücktest eingeschaltet
PROFIL = {"profil_ecmwf_ifs": "ECMWF-Profil", "profil_icon_eu": "ICON-Profil"}
MIT_PROFIL = os.environ.get("LAUGE_PROFIL", "0") == "1"
if MIT_PROFIL:
    EIN = EIN + list(PROFIL.values())
OPENMETEO = {"ecmwf_ifs": "ECMWF-IFS", "ecmwf_aifs025_single": "ECMWF-AIFS",
             "gfs_global": "GFS", "ukmo_global_deterministic_10km": "UKMO"}

START = date(2026, 10, 1)       # erste Lauge-Prognose (davor nur Lernzeit)
LAMBDA = 0.95                    # Gedächtnis je Tag (Halbwert ~13,5 Tage)
SCHRUMPF = 8.0                   # Station -> bundesweit (effektive Tage)
MIN_TAGE = float(os.environ.get("LAUGE_MIN_TAGE", "1"))                  # Erfahrung, ab der ein Modell mitzählt
NEU_LERNEN = 3                   # nachgerechnete Tage: Lernstufe alle 3 Tage neu
MIN_LERNTAGE = 14                # Tage mit Stufe-1-Werten, ab denen Stufe 2 lernt
HINWEIS_FAKTOR = {"stärker": 3.0, "schwächer": 1 / 3, "nur": None, "ohne": 0.0}

ALIAS = {
    "tmax": ["tmax"], "höchsttemperatur": ["tmax"], "maximum": ["tmax"],
    "tmin": ["tmin"], "tiefsttemperatur": ["tmin"], "minimum": ["tmin"],
    "tmit": ["tmit"], "mittel": ["tmit"],
    "temperatur": ["tmax", "tmin", "tmit"], "temperaturen": ["tmax", "tmin", "tmit"],
    "rr": ["rr"], "niederschlag": ["rr"], "regen": ["rr"],
    "fx": ["fx"], "böe": ["fx"], "böen": ["fx"], "boe": ["fx"],
    "ff": ["ff"], "wind": ["ff", "fx"],
    "sd": ["sd"], "sonne": ["sd"], "sonnenschein": ["sd"], "bewölkung": ["sd"],
    "alle": list(GROESSEN), "alles": list(GROESSEN),
}


# ---------------------------------------------------------------- Eingänge
def _tag(s):
    return datetime.strptime(s, "%Y-%m-%d").date()


def ordner(vorlauf):
    """Ablage je Vorlauf: daten/lauge (1 Tag), daten/lauge/tag2, daten/lauge/tag3."""
    return ZIEL if vorlauf == 1 else ZIEL / f"tag{vorlauf}"


def lade_vorhersagen(v, zuordnung, vorlauf=1, aktuell=None):
    """{(cid, datum_iso): {modell: {groesse: wert}}} aus allen gesammelten Läufen,
    jeweils mit `vorlauf` Tagen zwischen Lauf und Zieltag. Mit aktuell=heute werden für die
    kommenden Tage die neuesten Läufe (Updates) eingesetzt."""
    fc = {}

    def setze(cid, tag, modell, werte):
        if werte and modell in EIN:
            if modell in OHNE_GROESSE:
                werte = {g: x for g, x in werte.items() if g not in OHNE_GROESSE[modell]}
            fc.setdefault((cid, tag), {})[modell] = werte

    for pfad in sorted((DATEN / "mosmix").glob("MOSMIX_L_*.csv.gz")):
        lauf = pfad.name[9:19]
        tag = (datetime.strptime(lauf[:8], "%Y%m%d") + timedelta(days=vorlauf)).date()
        roh = v.lade_lauf(pfad)
        for cid, mid in zuordnung.items():
            if mid in roh:
                setze(cid, tag.isoformat(), "MOSMIX", v.vorhersage_tag(roh[mid], tag))
    for modell in ("icon-d2", "icon-eu") if vorlauf == 1 else ("icon-eu",):
        hoehen = v.lade_icon_hoehen(modell)
        for pfad in sorted((DATEN / modell).glob("*.csv.gz")):
            lauf = pfad.name[-17:-7]
            tag = (datetime.strptime(lauf[:8], "%Y%m%d") + timedelta(days=vorlauf)).date()
            roh = v.lade_lauf(pfad)
            for cid in zuordnung:
                if cid in roh:
                    setze(cid, tag.isoformat(), modell.upper(), v.icon_tag(roh[cid], tag, hoehen.get(cid, 0.0)))

    def lies_om(pfad, name, nur_fehlende):
        with gzip.open(pfad, "rt", encoding="utf-8") as f:
            for r in csv.DictReader(f, delimiter=";"):
                if r["station"] not in zuordnung:
                    continue
                k = (r["station"], r["datum"])
                if nur_fehlende and name in fc.get(k, {}):
                    continue
                setze(r["station"], r["datum"], name,
                      {g: float(r[g]) for g in GROESSEN + WOLKEN if r.get(g) not in (None, "")})

    # AROME und ALADIN nur mit Vorlauf 1 (sammle_arome.py / sammle_aladin.py, ein Lauf am Tag)
    nur1 = {"meteofrance_arome_france": "AROME", "chmi_aladin_central_europe_2km": "ALADIN",
            "dmi_harmonie_arome_europe": "HARMONIE"}   # HARMONIE seit 2.1.2027
    for kurz, name in {**OPENMETEO, **(nur1 if vorlauf == 1 else {}), **(PROFIL if MIT_PROFIL else {})}.items():
        om_ordner = DATEN / ("openmeteo" if vorlauf == 1 else f"openmeteo_t{vorlauf}")
        for pfad in sorted((om_ordner / kurz).glob("*.csv.gz")):
            lies_om(pfad, name, False)
    # Aktuelle Läufe für die kommenden Tage (nur wo noch kein Previous-Runs-Wert vorliegt)
    for pfad in sorted((ZIEL / "eingang").glob("*.csv.gz")):
        abruf = _tag(pfad.name[:10])
        with gzip.open(pfad, "rt", encoding="utf-8") as f:
            for r in csv.DictReader(f, delimiter=";"):
                if (_tag(r["datum"]) - abruf).days != vorlauf:
                    continue
                k = (r["station"], r["datum"])
                if r["station"] in zuordnung and r["modell"] not in fc.get(k, {}):
                    setze(r["station"], r["datum"], r["modell"],
                          {g: float(r[g]) for g in GROESSEN + WOLKEN if r.get(g) not in (None, "")})
    if aktuell:
        # Neuester MOSMIX-Lauf (MOSMIX_S stündlich oder L) für Tage ab morgen
        pfad = neuester_mosmix_aktuell()
        if pfad:
            lauf = pfad.name[9:19]
            tag = (datetime.strptime(lauf[:8], "%Y%m%d") + timedelta(days=vorlauf)).date()
            # Johnny 18.12.: auch der laufende Tag soll in der Anzeige aktuell sein (Vorlauf-1-Update rechnet
            # ihn mit), die Verifikation bleibt bei der festen Prognose. Fehlende Größen (z. B. Tmin, deren
            # Fenster schon lief) behalten den festen Eingang.
            tage_ = [tag] if tag > aktuell else []
            if vorlauf == 1 and tag != aktuell:
                tage_.append(aktuell)
            roh = v.lade_lauf(pfad) if tage_ else {}
            for t_ in tage_:
                for cid, mid in zuordnung.items():
                    if mid in roh:
                        w_ = v.vorhersage_tag(roh[mid], t_)
                        if t_ == aktuell:
                            w_ = {**fc.get((cid, t_.isoformat()), {}).get("MOSMIX", {}), **w_}
                        setze(cid, t_.isoformat(), "MOSMIX", w_)
        # Neueste Open-Meteo-Läufe
        dateien = sorted((AKTUELL / "eingang").glob("*.csv.gz"))
        if dateien:
            pfad = dateien[-1]
            abruf = _tag(pfad.name[:10])
            with gzip.open(pfad, "rt", encoding="utf-8") as f:
                for r in csv.DictReader(f, delimiter=";"):
                    if r["station"] not in zuordnung:
                        continue
                    w_ = {g: float(r[g]) for g in GROESSEN + WOLKEN if r.get(g) not in (None, "")}
                    if (_tag(r["datum"]) - abruf).days == vorlauf and r["datum"] > aktuell.isoformat():
                        setze(r["station"], r["datum"], r["modell"], w_)
                    elif vorlauf == 1 and r["datum"] == aktuell.isoformat() == abruf.isoformat():
                        setze(r["station"], r["datum"], r["modell"],
                              {**fc.get((r["station"], r["datum"]), {}).get(r["modell"], {}), **w_})
    return fc


def hole_openmeteo_aktuell(cdc, ids, heute):
    """Aktueller Lauf von IFS/AIFS/GFS/UKMO für die nächsten 3 Tage (einmal am Tag, ~1000 Einheiten).
    Diese Datei ist der feste Eingang der verifizierten Lauge-Prognose. Hat das 06-UTC-Update
    (ab 08 UTC) schon abgerufen, wird dessen Datei übernommen statt neu abzurufen."""
    pfad = ZIEL / "eingang" / f"{heute.isoformat()}.csv.gz"
    if datetime.now(timezone.utc).hour < 8:
        return
    if pfad.exists():
        with gzip.open(pfad, "rt", encoding="utf-8") as f:
            if any(r["datum"] == (heute + timedelta(days=3)).isoformat() for r in csv.DictReader(f, delimiter=";")):
                return
    zeilen = om_abruf(cdc, ids, heute, fest=True)
    schreibe_eingang(pfad, zeilen)
    schreibe_fest_stunden(heute)
    print(f"{NAME}: aktuelle Open-Meteo-Läufe für {heute + timedelta(days=1)} bis {heute + timedelta(days=3)}: {len(zeilen)} Werte")


def om_abruf(cdc, ids, heute, fest=False):
    """IFS/AIFS/GFS/UKMO, neuester Lauf, Tageswerte für heute+1 bis heute+3 (~1050 Einheiten).
    fest: Abruf für den festen Tageseingang. Er ersetzt seit 18.12. die Previous Runs (Johnny 17.12.,
    spart ~3.000 Einheiten am Tag), deshalb kommen dann auch die echten Tx/Tn (temperature_2m_max/min)
    der Modelle mit, die sie liefern (tx_x/tn_x für die Verifikation der Rohmodelle, ~530 Einheiten)."""
    import sammle_openmeteo as om
    # heute (Vorlauf 0) nur für die Anzeige des laufenden Tags im Update; feste Prognose und Lernen
    # nehmen nur Vorlauf 1–3
    tage = [heute + timedelta(days=k) for k in (0, 1, 2, 3)]
    vars_ = list(om.VARS)
    ext_m = []
    if fest:
        try:
            ext_m = [m for m in om.extrem_modelle(cdc, ids) if m in OPENMETEO]
        except Exception as e:  # noqa
            print(f"{NAME}: Extreme-Probe fehlgeschlagen:", e)
        if ext_m:
            vars_ += om.EXTREME
    # Der feste Eingang hat Vorrang (keine Reserve für andere); reicht der Platz nicht für die echten Tx/Tn,
    # dann ohne sie (sie dienen nur der Verifikation der Rohmodelle)
    reserve = 0 if fest or om.normal_heute_geladen() else 1100
    if not om.buche(om.einheiten(len(ids), len(vars_) * len(OPENMETEO), 5), "Lauge aktuell", reserve):
        if not ext_m:
            raise RuntimeError("Open-Meteo-Kontingent erschöpft")
        print(f"{NAME}: fester Eingang ohne echte Tx/Tn (Kontingent)")
        ext_m, vars_ = [], list(om.VARS)
        if not om.buche(om.einheiten(len(ids), len(vars_) * len(OPENMETEO), 5), "Lauge aktuell", reserve):
            raise RuntimeError("Open-Meteo-Kontingent erschöpft")
    zeilen = []
    stunden = {}
    for b in range(0, len(ids), 50):
        block = ids[b:b + 50]
        url = ("https://api.open-meteo.com/v1/forecast"
               f"?latitude={','.join(str(cdc[i]['lat']) for i in block)}"
               f"&longitude={','.join(str(cdc[i]['lon']) for i in block)}"
               f"&elevation={','.join(str(cdc[i]['hoehe']) for i in block)}"
               f"&hourly={','.join(vars_)}&models={','.join(OPENMETEO)}"
               f"&start_date={heute.isoformat()}&end_date={(heute + timedelta(days=4)).isoformat()}"
               f"&timezone=UTC&wind_speed_unit=ms")
        antwort = om.hole_json(url)
        antwort = antwort if isinstance(antwort, list) else [antwort]
        for sid, x in zip(block, antwort):
            h = x.get("hourly", {})
            for kurz, name in OPENMETEO.items():
                reihen = {var: h.get(f"{var}_{kurz}") for var in vars_
                          if var not in om.EXTREME or kurz in ext_m}
                for tag in tage:
                    w = om.tageswerte(h.get("time", []), reihen, tag)
                    if w:
                        zeilen.append({"station": sid, "datum": tag.isoformat(), "modell": name,
                                       **{g: f"{w[g]:.2f}" for g in w}})
                # Stundentemperaturen für Lauge stündlich
                tt = reihen.get("temperature_2m") or []
                for t, w in zip(h.get("time", []), tt):
                    if t[:10] > heute.isoformat():
                        stunden.setdefault(t[:10], {}).setdefault(sid, {}).setdefault(name, [None] * 24)[int(t[11:13])] = w
        # höchstens 600 Einheiten je Minute
        time.sleep(len(block) * ((len(vars_) * len(OPENMETEO) + 9) // 10) / 600 * 60 * 1.1)
    STUNDEN_LETZT.clear()
    STUNDEN_LETZT.update(stunden)
    return zeilen


STUNDEN_LETZT = {}   # Stundentemperaturen des letzten om_abruf {datum: {sid: {modell: [24]}}}


def schreibe_fest_stunden(heute):
    """Stundentemperaturen des festen Tageseingangs aufheben (daten/lauge/eingang/stunden_<Tag>.json.gz):
    sammle_openmeteo.py lernt daraus statt aus den Previous Runs."""
    with gzip.open(ZIEL / "eingang" / f"stunden_{heute.isoformat()}.json.gz", "wt", encoding="utf-8") as f:
        json.dump(STUNDEN_LETZT, f, separators=(",", ":"))


def schreibe_eingang(pfad, zeilen):
    pfad.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(pfad, "wt", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["station", "datum", "modell"] + GROESSEN + ["tx_x", "tn_x"], delimiter=";")
        w.writeheader()
        w.writerows(zeilen)


# ---------------------------------------------------------------- Updates (00, 06, 12, 18 UTC)
# Die verifizierte Lauge-Prognose bleibt bei ihren festen Eingängen (MOSMIX 09 UTC, ICON 06 UTC,
# Open-Meteo einmal am Tag), damit der Vergleich mit den anderen Modellen fair bleibt. Zusätzlich
# rechnet Lauge-MOS viermal am Tag eine aktualisierte Prognose mit den neuesten Läufen von
# DWD-MOSMIX (03/09/15/21 UTC) und ECMWF/AIFS/GFS/UKMO. Sie wird nur angezeigt (Karte, Tabelle)
# und liegt in daten/lauge/aktuell/. ICON bleibt beim 06-UTC-Lauf (Open-Meteo-Kontingent).
AKTUELL = ZIEL / "aktuell"
MOSMIX_AKTUELL = DATEN / "mosmix_aktuell"


def _lauf(pfad):
    """Laufzeit JJJJMMTTHH aus MOSMIX_L_… bzw. MOSMIX_S_…"""
    return pfad.name[9:19]


def neuester_mosmix_aktuell():
    """Neuester Lauf für die Updates: MOSMIX_S (stündlich) oder MOSMIX_L, je nachdem, was jünger ist."""
    laeufe = sorted(MOSMIX_AKTUELL.glob("MOSMIX_[LS]_*.csv.gz"), key=lambda p: (_lauf(p), p.name))
    return laeufe[-1] if laeufe else None


def mosmix_dateien_nach_lauf():
    """Alle gespeicherten MOSMIX-Läufe (Archiv L 09 und Update-Läufe L/S), nach Laufzeit sortiert."""
    return sorted([*(DATEN / "mosmix").glob("MOSMIX_L_*.csv.gz"), *MOSMIX_AKTUELL.glob("MOSMIX_[LS]_*.csv.gz")],
                  key=lambda p: (_lauf(p), p.name))


def update_slot(jetzt=None):
    """Aktueller Update-Termin 'JJJJ-MM-TTTHH' (00, 06, 12, 18 UTC). Der 06-UTC-Termin beginnt erst
    um 08 UTC, weil die 00-UTC-Läufe von ECMWF erst dann bei Open-Meteo vollständig sind."""
    jetzt = jetzt or datetime.now(timezone.utc)
    h = jetzt.hour // 6 * 6
    if h == 6 and jetzt.hour < 8:
        h = 0
    return f"{jetzt.date().isoformat()}T{h:02d}"


LAEUFE = AKTUELL / "laeufe.json"


def schreibe_laeufe(slot, jetzt=None):
    """Welche Läufe im Update stecken (Johnny 15.12.: Lauge-MOS und DWD-MOSMIX auf der Karte und im
    Stundenverlauf sollen denselben Startpunkt haben). Die Stundenkurve nimmt genau diesen MOSMIX-Lauf."""
    jetzt = jetzt or datetime.now(timezone.utc)
    mm = neuester_mosmix_aktuell()
    icon = sorted((DATEN / "icon-eu").glob("ICON-EU_*.csv.gz"))
    daten = {"slot": slot, "abruf": jetzt.strftime("%Y-%m-%dT%H:%MZ"),
             "mosmix": mm.name[:-7] if mm else None,
             "icon": icon[-1].name[8:18] if icon else None}
    LAEUFE.write_text(json.dumps(daten, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"{NAME}: Update {slot} mit {daten['mosmix']}, ICON {daten['icon']}, Open-Meteo-Abruf {daten['abruf']}")


def lies_laeufe():
    try:
        return json.loads(LAEUFE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def mosmix_fuer_karte():
    """MOSMIX-Lauf für Stundenverlauf und 12-h-Aufteilung: der Lauf des letzten Updates, sonst der neueste."""
    dateien = mosmix_dateien_nach_lauf()
    name = (lies_laeufe() or {}).get("mosmix")
    if name:
        for p in dateien:
            if p.name.startswith(name + "."):
                return p
        print(f"{NAME}: MOSMIX-Lauf des Updates ({name}) nicht im Zwischenspeicher, nehme den neuesten")
    return dateien[-1] if dateien else None


def update_faellig(jetzt=None):
    marke = AKTUELL / "stand.txt"
    return not (marke.exists() and marke.read_text().strip() == update_slot(jetzt))


# Updates ohne eigenen Open-Meteo-Abruf (nur DWD: MOSMIX_S, Messungen); leer = alle Updates holen
OM_AUSLASSEN = [x for x in os.environ.get("LAUGE_OM_AUSLASSEN", "00,12").split(",") if x]


def hole_update(cdc, ids, jetzt=None):
    """Neueste Open-Meteo-Läufe für das Update holen (daten/lauge/aktuell/eingang/<Termin>.csv.gz)."""
    jetzt = jetzt or datetime.now(timezone.utc)
    heute = jetzt.date()
    slot = update_slot(jetzt)
    pfad = AKTUELL / "eingang" / f"{slot}.csv.gz"
    fest = ZIEL / "eingang" / f"{heute.isoformat()}.csv.gz"
    # Fester Tageseingang: normalerweise der 06-UTC-Termin (ab 08 UTC). Fiel er aus (18.12.: Kontingent),
    # holt ihn der nächste Termin nach, auch einer ohne eigenen Open-Meteo-Abruf.
    fest_noetig = jetzt.hour >= 8 and not fest.exists()
    if fest_noetig and pfad.exists() and not slot.endswith("T06"):
        pfad.unlink()      # nur eine Kopie des vorigen Termins: frisch holen
    if not pfad.exists() and slot[-2:] in OM_AUSLASSEN and not fest_noetig:
        # Johnny 17.12. (Kontingent): 00- und 12-UTC-Update ohne neuen Open-Meteo-Abruf, die Globalmodelle
        # bleiben auf dem Stand des vorigen Updates (Datei aus dem Actions-Cache, unter dem neuen Termin)
        alt = [p for p in sorted((AKTUELL / "eingang").glob("20*.csv.gz"))
               if jetzt - datetime.strptime(p.name[:13], "%Y-%m-%dT%H").replace(tzinfo=timezone.utc) <= timedelta(hours=25)]
        if alt:
            import shutil
            shutil.copyfile(alt[-1], pfad)
            st = AKTUELL / "eingang" / f"stunden_{alt[-1].name[:13]}.json.gz"
            if st.exists():
                shutil.copyfile(st, AKTUELL / "eingang" / f"stunden_{slot}.json.gz")
            print(f"{NAME}: Update {slot} UTC ohne Open-Meteo-Abruf, Globalmodelle vom Update {alt[-1].name[:13]}")
    if not pfad.exists():
        zeilen = om_abruf(cdc, ids, heute, fest=fest_noetig)
        schreibe_eingang(pfad, zeilen)
        with gzip.open(AKTUELL / "eingang" / f"stunden_{slot}.json.gz", "wt", encoding="utf-8") as f:
            json.dump(STUNDEN_LETZT, f, separators=(",", ":"))
        print(f"{NAME}: Update {slot} UTC, neueste Open-Meteo-Läufe: {len(zeilen)} Werte")
    # 06-UTC-Termin (ab 08 UTC) dient zugleich als fester Tageseingang, spart einen Abruf
    if fest_noetig and pfad.exists():
        import shutil
        fest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(pfad, fest)
        st = AKTUELL / "eingang" / f"stunden_{slot}.json.gz"
        if st.exists():
            shutil.copyfile(st, ZIEL / "eingang" / f"stunden_{heute.isoformat()}.json.gz")
    # Windrichtung der Globalmodelle (Johnny 17.12., Ortsprognosen): einmal am Tag, nur bei einem Termin mit Abruf
    if slot[-2:] not in OM_AUSLASSEN and not (AKTUELL / "eingang" / f"richtung_{heute.isoformat()}.json.gz").exists():
        try:
            om_richtung(cdc, ids, heute)
        except Exception as e:  # noqa
            print(f"{NAME}: Windrichtung der Globalmodelle nicht geholt:", e)
    for muster in ("20*.csv.gz", "stunden_*.json.gz", "richtung_*.json.gz"):
        for alt in sorted((AKTUELL / "eingang").glob(muster))[:-2]:
            alt.unlink()


def om_richtung(cdc, ids, heute):
    """wind_direction_10m von IFS/AIFS/GFS/UKMO, stündlich heute bis heute+4 (1 Einheit je Station, ~530 am Tag).
    -> daten/lauge/aktuell/eingang/richtung_{heute}.json.gz {"start": "JJJJ-MM-TTT00", "dd": {sid: {modell: [Grad je Stunde]}}}"""
    import sammle_openmeteo as om
    if not om.buche(om.einheiten(len(ids), len(OPENMETEO), 5), "Lauge Windrichtung", 0 if om.normal_heute_geladen() else 3200):
        print(f"{NAME}: Windrichtung ausgelassen (Open-Meteo-Kontingent)")
        return
    dd = {}
    for b in range(0, len(ids), 50):
        block = ids[b:b + 50]
        url = ("https://api.open-meteo.com/v1/forecast"
               f"?latitude={','.join(str(cdc[i]['lat']) for i in block)}"
               f"&longitude={','.join(str(cdc[i]['lon']) for i in block)}"
               f"&hourly=wind_direction_10m&models={','.join(OPENMETEO)}"
               f"&start_date={heute.isoformat()}&end_date={(heute + timedelta(days=4)).isoformat()}&timezone=UTC")
        antwort = om.hole_json(url)
        antwort = antwort if isinstance(antwort, list) else [antwort]
        for sid, x in zip(block, antwort):
            h = x.get("hourly", {})
            dd[sid] = {name: h.get(f"wind_direction_10m_{kurz}") for kurz, name in OPENMETEO.items()
                       if any(v is not None for v in (h.get(f"wind_direction_10m_{kurz}") or []))}
        time.sleep(len(block) / 600 * 60 * 1.1)
    with gzip.open(AKTUELL / "eingang" / f"richtung_{heute.isoformat()}.json.gz", "wt", encoding="utf-8") as f:
        json.dump({"start": f"{heute.isoformat()}T00", "dd": dd}, f, separators=(",", ":"))
    print(f"{NAME}: Windrichtung der Globalmodelle für {len(dd)} Stationen")


def richtung_mittel(werte):
    """Vektormittel von Richtungen (Grad, woher), jede Quelle gleich gewichtet. -> (Grad, Einigkeit 0..1) oder None."""
    xs = [v for v in werte if v is not None]
    if not xs:
        return None
    u = sum(math.sin(math.radians(v)) for v in xs) / len(xs)
    w = sum(math.cos(math.radians(v)) for v in xs) / len(xs)
    r = math.hypot(u, w)
    if r < 1e-6:
        return None
    return round(math.degrees(math.atan2(u, w))) % 360, round(r, 2)


def lade_prognose(L, heute=None):
    """Ablage des Vorlaufs L, für noch nicht begonnene Tage durch das neueste Update ersetzt."""
    ab = lade_ablage(ordner(L))
    pfad = AKTUELL / f"tag{L}.csv.gz"
    heute = heute or datetime.now(timezone.utc).date()
    if pfad.exists():
        for (c, ds), r in lade_ablage_datei(pfad).items():
            if ds > heute.isoformat():
                ab[(c, ds)] = _eingriffe_uebertragen(r, ab.get((c, ds)))
    if L == 1 and HEUTE.exists():
        for (c, ds), r in lade_ablage_datei(HEUTE).items():
            if ds == heute.isoformat() and (c, ds) in ab:
                z = dict(ab[(c, ds)])
                for g in GROESSEN + ["pop"]:
                    if r.get(g) not in (None, ""):
                        for f in (g, f"ohne_hinweis_{g}", f"streu_{g}"):
                            if f in r:
                                z[f] = r[f]
                if r.get("erstellt"):
                    z["erstellt"] = r["erstellt"]
                ab[(c, ds)] = z
    return ab


# ---------------------------------------------------------------- laufender Tag in der Anzeige
# Johnny 18.12.: Tabelle und Karte sollen auch für heute die neueste Rechnung zeigen; nur die Verifikation
# bleibt bei der festen Prognose von gestern. Eine Größe wird nur übernommen, solange ihr Zeitfenster beim
# Update noch nicht begonnen hat (ein späterer Lauf kennt den schon vergangenen Teil nicht): dann gilt der
# letzte Stand davor. Tmin (18–06 UTC) beginnt schon am Vortag und bleibt daher immer fest.
HEUTE = AKTUELL / "heute.csv.gz"


def fenster_beginn(g, tag):
    """Beginn des Zeitfensters der Größe am Tag in Stunden UTC (negativ = Vortag)."""
    import verifiziere as vf
    if g == "tmax":
        return 6
    if g == "tmin":
        return -6
    if g in ("rr", "pop"):
        return 0 if tag >= vf.RR_STICHTAG else 6
    return 0


def schreibe_heute(zeilen, heute, jetzt):
    """Felder des laufenden Tags aus dem Update übernehmen, deren Fenster noch nicht begonnen hat."""
    h = int(update_slot(jetzt)[-2:])
    neu_g = [g for g in GROESSEN + ["pop"] if h <= fenster_beginn(g, heute)]
    alt = {k: r for k, r in lade_ablage_datei(HEUTE).items() if k[1] == heute.isoformat()} if HEUTE.exists() else {}
    if neu_g:
        for k, r in zeilen.items():
            z = dict(alt.get(k, {"station": k[0], "datum": k[1]}))
            for g in neu_g:
                for f in (g, f"ohne_hinweis_{g}", f"streu_{g}"):
                    z[f] = r.get(f, "")
            z["erstellt"] = r.get("erstellt", "")
            alt[k] = z
    with gzip.open(HEUTE, "wt", newline="", encoding="utf-8") as f:
        f.write(io_text(list(alt.values())))
    print(f"{NAME}: laufender Tag in der Anzeige: {', '.join(neu_g) or 'nichts neu'} "
          f"({len(alt)} Stationen)")


def _eingriffe_uebertragen(ru, ra):
    """Das Update entsteht nur um 00/06/12/18 UTC. Ist die feste Prognose neuer (z. B. nach einem Eingriff),
    gilt deren Stand der Eingriffe: Abstand Lauge-MOS⁺ minus Lauge-MOS auf das Update übertragen bzw. entfernen."""
    if not ra or ra.get("erstellt", "") <= ru.get("erstellt", ""):
        return ru
    ru = dict(ru)
    for g in GROESSEN:
        basis = ru.get(f"ohne_hinweis_{g}") or ru.get(g)
        mit, ohne_ = ra.get(g), ra.get(f"ohne_hinweis_{g}")
        if basis in (None, ""):
            continue
        if mit not in (None, "") and ohne_ not in (None, ""):
            x = float(basis) + float(mit) - float(ohne_)
            ru[g] = f"{max(x, 0.0) if g in ('rr', 'sd', 'fx', 'ff') else x:.2f}"
            ru[f"ohne_hinweis_{g}"] = basis
        elif ru.get(f"ohne_hinweis_{g}") not in (None, ""):
            ru[g], ru[f"ohne_hinweis_{g}"] = basis, ""
    return ru


# ---------------------------------------------------------------- Verifikationsstand einfrieren
# Johnny 20.12.: "Ich möchte, dass in der Verifikation das MOS von beiden Quellen zur selben Zeit genommen wird.
# Das Lauge-MOS soll auf der Seite stets aktuell sein, nur für die Verifikation eingefroren werden."
# Der verifizierte Stand (daten/lauge/, tag2/, tag3/) eines Ausgabetags entsteht beim ersten Lauf, in dem die
# festen Eingänge des Tages da sind (MOSMIX_L 09 UTC, Open-Meteo-Tagesabruf, AROME/ALADIN; nach 18 UTC auch ohne
# AROME/ALADIN), und wird danach nicht mehr überschrieben. Spätere Läufe gehen nur in aktuell/ (Anzeige).
# Johnnys Eingriffe und Hinweise wirken weiter: Lauge-MOS⁺ = eingefrorenes Lauge-MOS + (neues ⁺ minus neues rein).
def fester_eingang_da(ausgabe, jetzt):
    if not (DATEN / "mosmix" / f"MOSMIX_L_{ausgabe:%Y%m%d}09.csv.gz").exists():
        return False
    if not (ZIEL / "eingang" / f"{ausgabe.isoformat()}.csv.gz").exists():
        return False
    return (ZIEL / "eingang" / f"{ausgabe.isoformat()}_arome.csv.gz").exists() or jetzt.hour >= 18


def einfrieren(alt, neu, frieren):
    """alt: gespeicherte Zeile, neu: frisch gerechnete. Rückgabe: Zeile für die Ablage."""
    if not (alt and alt.get("eingefroren")):
        if frieren:
            neu = dict(neu)
            neu["eingefroren"] = neu["erstellt"]
        return neu
    out = dict(alt)
    for g in GROESSEN:
        basis = alt.get(f"ohne_hinweis_{g}") or alt.get(g)      # eingefrorenes reines Lauge-MOS
        mit, ohne_ = neu.get(g), neu.get(f"ohne_hinweis_{g}")
        if basis in (None, ""):
            continue
        if mit not in (None, "") and ohne_ not in (None, ""):
            x = float(basis) + float(mit) - float(ohne_)
            out[g] = f"{max(x, 0.0) if g in ('rr', 'sd', 'fx', 'ff') else x:.2f}"
            out[f"ohne_hinweis_{g}"] = basis
        else:
            out[g], out[f"ohne_hinweis_{g}"] = basis, ""
    return out


# ---------------------------------------------------------------- Wetterlage
JC_TYPEN = ["A", "C", "N", "NE", "E", "SE", "S", "SW", "W", "NW"]
WL_NAMEN = ["jc_typ", "jc_antizykl", "jc_zykl", "jc_F", "jc_Z", "jc_dir_s", "jc_dir_c", "dwd_NO", "dwd_SO",
            "dwd_SW", "dwd_NW", "wind700", "zykl925", "zykl500", "rf700", "t850", "t850_aenderung",
            "t850_spanne", "wolken_nacht", "wolken_tag", "wolken_tief_tag", "klar_nacht_anteil",
            "hochnebel_anteil", "inversion_06", "cape_max", "boe_max_modell", "druck_spanne_de",
            "druck_mittel_de", "rr_modell", "sat_klarheit", "sat_klarheit_nord", "sat_klarheit_sued"]


def wetterlage_vektor(w):
    if not w:
        return [math.nan] * len(WL_NAMEN)
    jc, dwd = w.get("jc") or {}, w.get("dwd") or {}
    typ = jc.get("typ", "")
    rest = typ[1:] if typ[:1] in ("A", "C") and len(typ) > 1 else typ
    grad = jc.get("herkunft_grad")
    an = dwd.get("anstroemung", "")

    def f(x):
        return math.nan if x is None else float(x)

    return ([JC_TYPEN.index(rest) if rest in JC_TYPEN else math.nan,
             1.0 if typ.startswith("A") else 0.0, 1.0 if typ.startswith("C") else 0.0,
             f(jc.get("F")), f(jc.get("Z")),
             math.sin(math.radians(grad)) if grad is not None else math.nan,
             math.cos(math.radians(grad)) if grad is not None else math.nan]
            + [1.0 if an == x else 0.0 for x in ("NO", "SO", "SW", "NW")]
            + [f(dwd.get(k)) for k in ("wind700", "zykl925", "zykl500", "rf700")]
            + [f(w.get(k)) for k in WL_NAMEN[15:]])


VARIANTEN = ("ohne", "mit", "wind", "ist", "mos")
# Johnny 18.12. (erst Rücktest): Lernstufe zusätzlich auf dem bias-korrigierten MOSMIX statt auf dem Modellmittel.
# Sie lernt dann, wann MOSMIX danebenliegt; Auswahl wie bei den anderen Varianten (30 Tage, 1 % Vorsprung).
MOS_GRUNDLAGE = os.environ.get("LAUGE_MOS_GRUNDLAGE", "0") == "1"
LETZTE_INFO = {}   # info der letzten erzeuge()-Rechnung (für Tests)
OHNE_KURZ = os.environ.get("LAUGE_KURZ") != "1"   # im Test (Okt.–Dez.) ohne Nutzen, daher aus
OHNE_STROEMUNG = os.environ.get("LAUGE_OHNE_STROEMUNG") == "1"
WL_AUSWAHL = [k for k in os.environ.get("LAUGE_WL", "").split(",") if k]
OHNE_STUFE2 = set(os.environ.get("LAUGE_OHNE_STUFE2", "rr").split(","))

# ---------------------------------------------------------------- Strömung (Bodenwind des Zieltags)
# Johnnys Erfahrung: Bei Kälte und Wind aus Ost bis Südsüdost bleibt es kälter als manche Modelle
# zeigen, milder wird es erst mit Südwest bis West. Merkmale aus der vorhergesagten Strömung
# (sammle_stroemung.py, ECMWF IFS, Tagesmittel des Windvektors, gleicher Vorlauf wie der Zieltag).
# Dazu (Johnny): Bei auflebendem Südwestwind, vor allem an Frontvorderseiten, wird es oft wärmer
# als die Modelle zeigen. Merkmale: Windzunahme und Druckfall gegenüber dem Vortag im Sektor Süd–West.
STROEMUNG_NAMEN = ["u10", "v10", "ff10", "ost_sso", "sw_w", "ost_kalt", "ff_aenderung", "p_aenderung",
                   "sw_auflebend", "sw_druckfall"]
KALT = 3.0      # °C Tagesmittel (Modellmittel), unterhalb gilt es als kalt


def richtung(u, v):
    """Meteorologische Windrichtung (woher) in Grad."""
    return (np.degrees(np.arctan2(-u, -v)) + 360.0) % 360.0


def stroemung_merkmale(uv, tmit, vortag=None):
    """(N, 10): u, v, Stärke, Sektor Ost–Südsüdost, Sektor Südwest–West, Ostwind-Kälte,
    Windzunahme und Druckänderung zum Vortag, auflebender Südwestwind, Südwest mit Druckfall."""
    N = len(tmit)
    if uv is None:
        return np.full((N, len(STROEMUNG_NAMEN)), np.nan)
    u, v, p = uv[:, 0], uv[:, 1], uv[:, 2]
    ff = np.hypot(u, v)
    dd = richtung(u, v)
    ost = ((dd >= 60) & (dd <= 170) & (ff >= 1.0)).astype(float)
    west = ((dd >= 200) & (dd <= 290) & (ff >= 1.0)).astype(float)
    sued_west = ((dd >= 170) & (dd <= 260) & (ff >= 1.0)).astype(float)
    kalt = np.where(np.isfinite(tmit), np.maximum(0.0, KALT - tmit), 0.0)
    if vortag is not None:
        dff = ff - np.hypot(vortag[:, 0], vortag[:, 1])
        dp = p - vortag[:, 2]
    else:
        dff = dp = np.full(N, np.nan)
    auflebend = np.where(np.isfinite(dff), sued_west * np.maximum(0.0, dff), np.nan)
    druckfall = np.where(np.isfinite(dp), sued_west * np.maximum(0.0, -dp), np.nan)
    return np.stack([u, v, ff, ost, west, ost * kalt, dff, dp, auflebend, druckfall], 1)


# Johnny: Bei Inversion mit zähem Nebel oder Hochnebel liegen ICON-D2, ICON-EU und UKMO bei der
# Temperatur (vor allem Tmax) meist besser, besonders in Flussniederungen.
# Ausgangslage (Johnny: "Die Ausgangslage muss gut erfasst werden"): Was haben die Stationen am
# Ausgabetag bisher gemessen, und wie weit lagen die Modelle dabei daneben? sammle_ist.py legt je Tag
# den höchsten Stundenwert 06–17 UTC und den tiefsten 00–08 UTC ab (DWD, 10-Minuten- bzw. Stundenwerte);
# dazu die Schneehöhe vom Vortag (KL, SHK_TAG). Die Variante "ist" bekommt das als Merkmale.
IST_QUELLE = os.environ.get("LAUGE_IST_QUELLE", "")      # "beob": Test mit den KL-Tageswerten
IST_NAMEN = ["ist_dtx", "ist_dtn", "ist_tx_morgen", "ist_tn_morgen", "ist_t17_tn", "schnee"]


# Johnny 20.12.: In der Verifikation sollen Lauge-MOS und MOSMIX zur selben Zeit entstehen. Der verifizierte
# Stand wird beim ersten Lauf nach Eingang von MOSMIX_L 09 UTC eingefroren (siehe einfrieren()); er darf daher
# vom Ausgabetag nur kennen, was bis etwa 09 UTC gemessen war: Tiefstwert 00–08 UTC und Schneehöhe, nicht den
# Höchstwert 06–17 UTC und nicht T 17 UTC. Gelernt wird dafür auch nur mit diesen Spalten (gleiche Merkmale
# beim Lernen und Vorhersagen). Die Updates für die Anzeige (aktuell/) nutzen weiter alles.
IST_FRUEH = os.environ.get("LAUGE_IST_FRUEH", "1") == "1"
IST_NACHMITTAG = [IST_NAMEN.index(k) for k in ("ist_dtx", "ist_tx_morgen", "ist_t17_tn")]


def lies_ist():
    """{datum (date): {cdc_id: {"tx": .., "tn": .., "t17": ..}}} aus daten/ist/ (sammle_ist.py)."""
    try:
        import sammle_ist
        return {_tag(ds): st for ds, st in sammle_ist.lies().items()}
    except Exception as e:  # noqa
        print(f"{NAME}: Ausgangslage nicht lesbar:", e)
        return {}


INVERSION_MODELLE = ["ICON-D2", "ICON-EU", "UKMO"]
INVERSION_NAMEN = ["inversion", "niederung", "inv_niederung"] + [f"inv_{m}" for m in INVERSION_MODELLE]


def niederung(stat, radius_km=30.0):
    """Wie tief eine Station unter ihrer Umgebung liegt (Mittel der Stationshöhen im Umkreis minus
    eigene Höhe, in 100 m, nicht negativ). Grobes Maß für Tal- und Flussniederungslage."""
    h, lat, lon = stat[:, 0], stat[:, 1], stat[:, 2]
    dx = (lon[:, None] - lon[None, :]) * 111.0 * np.cos(np.radians(lat[:, None]))
    dy = (lat[:, None] - lat[None, :]) * 111.0
    nah = (np.hypot(dx, dy) <= radius_km)
    mittel = (nah * h[None, :]).sum(1) / np.maximum(nah.sum(1), 1)
    return np.maximum(0.0, mittel - h) / 100.0


def inversion_merkmale(gi, C, S, st, nied):
    """(N, 6): Inversionsneigung (schwacher Wind, kleine Tagesspanne, tiefe Wolken), Niederung,
    beides zusammen, und die Abweichung von ICON-D2, ICON-EU, UKMO vom Mittel, gewichtet damit."""
    N = S.shape[1]
    spanne = S[GROESSEN.index("tmax")] - S[GROESSEN.index("tmin")]
    ff = st[:, 2]
    wolken = st[:, 3] if st.shape[1] > 3 else np.full(N, np.nan)
    schwach = np.clip((4.0 - ff) / 3.0, 0.0, 1.0)
    eng = np.clip((6.0 - spanne) / 5.0, 0.0, 1.0)
    trueb = np.where(np.isfinite(wolken), 0.4 + 0.6 * np.clip(wolken / 80.0, 0.0, 1.0), 0.7)
    inv = np.where(np.isfinite(ff) & np.isfinite(spanne), schwach * eng * trueb, np.nan)
    inv_n = inv * (1.0 + nied)
    cols = [inv, nied, inv_n] + [inv_n * (C[gi, EIN.index(m)] - S[gi]) for m in INVERSION_MODELLE]
    return np.stack(cols, 1)


# ---------------------------------------------------------------- Hinweise
LAENDER = {"Baden-Württemberg": "BW", "Bayern": "BY", "Berlin": "BE", "Brandenburg": "BB", "Bremen": "HB",
           "Hamburg": "HH", "Hessen": "HE", "Mecklenburg-Vorpommern": "MV", "Niedersachsen": "NI",
           "Nordrhein-Westfalen": "NW", "Rheinland-Pfalz": "RP", "Saarland": "SL", "Sachsen": "SN",
           "Sachsen-Anhalt": "ST", "Schleswig-Holstein": "SH", "Thüringen": "TH"}


REGION_NAMEN = ("Nord", "Ost", "Süd", "West", "Niederung", "Bergland")


def regionen(st):
    """Regionen einer Station: eine Himmelsrichtung (Nord ab 52,5° N, Süd unter 49,8° N, dazwischen Ost ab
    11° O, sonst West) und, je nach Höhe, Niederung (unter 200 m) oder Bergland (ab 500 m)."""
    if st["lat"] >= 52.5:
        r = ["Nord"]
    elif st["lat"] < 49.8:
        r = ["Süd"]
    else:
        r = ["Ost" if st["lon"] >= 11.0 else "West"]
    if st["hoehe"] < 200:
        r.append("Niederung")
    elif st["hoehe"] >= 500:
        r.append("Bergland")
    return r


def lies_eingriffe():
    """Eingriffe aus eingriffe.json: [{"id", "von", "bis", "polygon": [[lat, lon], …], "groessen": [...],
    "art": "verschieben"|"stärker"|"schwächer"|"nur"|"ohne"|"wolken", "wert" (bei verschieben), "modell",
    "wolken": {"nl_nacht": %, ...} (bei wolken), "hoehe_min", "hoehe_max", "begruendung"}]."""
    if not EINGRIFFE.exists():
        return []
    try:
        roh = json.loads(EINGRIFFE.read_text(encoding="utf-8"))
    except ValueError as e:
        print("eingriffe.json nicht lesbar:", e)
        return []
    out = []
    modelle = {m.lower(): m for m in EIN}
    modelle["dwd-mosmix"] = "MOSMIX"
    for e in roh if isinstance(roh, list) else []:
        if not isinstance(e, dict) or e.get("vorschlag") or e.get("aufgehoben"):
            continue    # Entscheidungen über Vorschläge und beendete Eingriffe
        try:
            von = _tag(e["von"])
            bis = _tag(e.get("bis") or e["von"])
            # Johnny (14.12.): mehrere Flächen je Eingriff ("polygone"), "polygon" bleibt die erste
            poly = [[(float(a), float(b)) for a, b in p] for p in (e.get("polygone") or [e["polygon"]])]
            poly = [p for p in poly if len(p) >= 3]
            gs = [g for g in e.get("groessen", []) if g in GROESSEN] or list(GROESSEN)
            art = e["art"]
            # und mehrere Modelle ("modelle"), "modell" bleibt das erste
            mods = [modelle.get(str(m).lower()) for m in (e.get("modelle") or [e.get("modell", "")])]
            mods = [m for m in mods if m]
            mod = mods[0] if mods else None
            wolken = {k: float(x) for k, x in (e.get("wolken") or {}).items() if k in WOLKEN_EINGRIFF and x is not None}
            kurve = None
            if art == "wolken":
                if not wolken:
                    continue
                gs = ["tmax", "tmin", "tmit", "sd"]
            elif art == "kurve":
                # Johnnys Temperaturkurve: stündliche Verschiebung (K) ab "start" (UTC-Stunde)
                k = e.get("kurve") or {}
                kurve = {"start": datetime.strptime(k["start"][:13], "%Y-%m-%dT%H"),
                         "delta": [float(x or 0.0) for x in k["delta"]]}
                if not any(kurve["delta"]):
                    continue
                gs = ["tmax", "tmin", "tmit"]
            elif not poly or art not in ("verschieben", *HINWEIS_FAKTOR) or (art != "verschieben" and not mod):
                continue
            if not poly:
                continue
            hmin = e.get("hoehe_min")
            hmax = e.get("hoehe_max")
            out.append({**e, "von": von, "bis": bis, "polygon": poly, "groessen": gs, "modell": mod, "modelle": mods, "wolken": wolken,
                        "kurve": kurve,
                        "wert": float(e.get("wert") or 0.0),
                        "hoehe_min": -1e9 if hmin in (None, "") else float(hmin),
                        "hoehe_max": 1e9 if hmax in (None, "") else float(hmax)})
        except (KeyError, TypeError, ValueError) as fehler:
            print("Eingriff übersprungen:", e.get("id"), fehler)
    return out


_STUNDEN_T = {}


def stunden_temperatur(zuordnung, ids, tag):
    """Temperatur je Station und UTC-Stunde (N, 30) von 18 UTC am Vortag bis 23 UTC am `tag`
    (Spalte 0 = Vortag 18 UTC, 6 = tag 00 UTC) aus dem neuesten MOSMIX-Lauf von vor dem Tag."""
    if tag in _STUNDEN_T:
        return _STUNDEN_T[tag]
    A = np.full((len(ids), 30), np.nan)
    gesucht = {zuordnung.get(c): i for i, c in enumerate(ids) if zuordnung.get(c)}
    t0 = datetime(tag.year, tag.month, tag.day) - timedelta(hours=6)
    for pfad in reversed(mosmix_dateien_nach_lauf()):
        if _lauf(pfad)[:8] >= tag.strftime("%Y%m%d"):
            continue     # nur Läufe von vor dem Tag
        try:
            with gzip.open(pfad, "rt", encoding="utf-8") as f:
                for r in csv.DictReader(f, delimiter=";"):
                    i = gesucht.get(r["station"])
                    if i is None or r.get("TTT") in (None, ""):
                        continue
                    k = int((datetime.strptime(r["zeit"][:13], "%Y-%m-%dT%H") - t0).total_seconds() // 3600)
                    if 0 <= k < 30:
                        A[i, k] = float(r["TTT"]) - 273.15
        except (OSError, ValueError, KeyError):
            continue
        if np.isfinite(A[:, 6:]).any():
            break
    _STUNDEN_T[tag] = A
    return A


def kurven_verschiebung(e, tag, T):
    """Aus Johnnys stündlicher Verschiebung (Eingriff "kurve") die Änderung von Tx, Tn und Tagesmittel je Station,
    in den Zeitfenstern der Verifikation: Tx 06–18 UTC, Tn 18 UTC am Vortag bis 06 UTC (Johnny 14.12.: vorher wurde
    Tn im Kalendertag gesucht, dann lag die kälteste Stunde oft am Abend außerhalb seiner Kurve).
    T: (N, 30) Stundentemperatur ab 18 UTC am Vortag (stunden_temperatur). Ohne Stundenkurve: Tx nach 11–15 UTC,
    Tn nach 03–07 UTC."""
    k = e["kurve"]
    t0 = datetime(tag.year, tag.month, tag.day) - timedelta(hours=6)
    d = np.zeros(30)
    for h in range(30):
        i = int((t0 + timedelta(hours=h) - k["start"]).total_seconds() // 3600)
        if 0 <= i < len(k["delta"]):
            d[h] = k["delta"][i]
    if not d.any():
        return None
    TX, TN, TAG = slice(12, 25), slice(0, 13), slice(6, 30)

    def extrem(f, w, ersatz):
        Tw = T[:, w]
        ok = np.isfinite(Tw).sum(1) >= 10
        Tf = np.where(np.isfinite(Tw), Tw, np.nanmean(Tw, 1, keepdims=True))
        return np.where(ok, f(Tf + d[w], 1) - f(Tf, 1), ersatz)

    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        tx = extrem(np.nanmax, TX, d[17:22].mean())
        tn = extrem(np.nanmin, TN, d[9:14].mean())
    return {"tmax": tx, "tmin": tn, "tmit": np.full(T.shape[0], d[TAG].mean())}


# Johnny setzt im Eingriff die Bewölkung (%) einer Schicht; wirkt über die Wolkenmerkmale der Lernstufe
# auf Temperatur und Sonne, die Sonne zusätzlich direkt im Verhältnis des freien Himmels.
WOLKEN_EINGRIFF = ["nl_nacht", "nl_tag", "nmh_nacht", "nmh_tag"]
LERN_ANTEIL = 0.5      # gelernte Eingriffe wirken nur halb so stark wie das Vorbild
LERN_WINKEL = 45.0     # Windrichtung im Gebiet darf so weit abweichen (Grad)
LERN_WOLKEN = 25.0     # tiefe Wolken im Gebiet (%) dürfen so weit abweichen
LERN_WIND = 3.0        # Windgeschwindigkeit (m/s) darf so weit abweichen


def gebietslage(st_roh, sel):
    """Lage im Gebiet laut ECMWF-Strömung des Zieltags: Windrichtung, -stärke, tiefe Wolken."""
    if st_roh is None or not np.asarray(sel).any():
        return None
    a = np.asarray(st_roh, dtype=float)[np.asarray(sel)]
    u, v_ = np.nanmean(a[:, 0]), np.nanmean(a[:, 1])
    if not (np.isfinite(u) and np.isfinite(v_)):
        return None
    wolken = np.nanmean(a[:, 3]) if a.shape[1] > 3 and np.isfinite(a[:, 3]).any() else np.nan
    dd = (math.degrees(math.atan2(-u, -v_)) + 360) % 360   # Herkunftsrichtung
    return {"dd": round(dd), "ff": round(float(math.hypot(u, v_)), 1),
            "wolken": None if not np.isfinite(wolken) else round(float(wolken), 2)}


# Gelernte Übertragungen: erst nach Johnnys OK wirksam ("ok") oder sofort ("sofort"), siehe Register der Seite
VORSCHLAG_MODUS = os.environ.get("LAUGE_VORSCHLAG", "ok")


def lies_entscheidungen():
    """{(vorschlag_id, tag_iso): "angenommen"|"verworfen"} aus eingriffe.json."""
    try:
        roh = json.loads(EINGRIFFE.read_text(encoding="utf-8")) if EINGRIFFE.exists() else []
    except ValueError:
        return {}
    return {(e["vorschlag"], e.get("tag", "")): e.get("entscheidung", "")
            for e in roh if isinstance(e, dict) and e.get("vorschlag")}


def lies_lernbeispiele():
    """Bewertete Eingriffe (verifiziere.py schreibt daten/lauge/eingriffe_bilanz.json)."""
    pfad = ZIEL / "eingriffe_bilanz.json"
    try:
        return json.loads(pfad.read_text(encoding="utf-8")) if pfad.exists() else []
    except ValueError:
        return []


def aehnlich(a, b):
    if not a or not b:
        return False
    if abs(a["ff"] - b["ff"]) > LERN_WIND:
        return False
    if min(a["ff"], b["ff"]) >= 2 and abs((a["dd"] - b["dd"] + 180) % 360 - 180) > LERN_WINKEL:
        return False
    if a.get("wolken") is not None and b.get("wolken") is not None and abs(a["wolken"] - b["wolken"]) > LERN_WOLKEN:
        return False
    return True


def gelernte_eingriffe(lernbsp, tag, st_roh, ids):
    """Johnnys erfolgreiche Eingriffe auf ähnliche Lagen übertragen (halb so stark, gleiche Stationen).
    Nur Bewertungen, deren Messung bis zwei Tage vor dem Zieltag vorliegt (kein Blick in die Zukunft).
    Ein Vorbild wird verworfen, sobald seine Übertragungen öfter geschadet als geholfen haben."""
    grenze = (tag - timedelta(days=2)).isoformat()
    bekannt = [b for b in lernbsp if b.get("tag") and b["tag"] <= grenze]
    bilanz = {}
    for b in bekannt:
        if b.get("gelernt_aus") and b.get("urteil") in ("geholfen", "geschadet"):
            x = bilanz.setdefault(b["gelernt_aus"], [0, 0])
            x[b["urteil"] == "geschadet"] += 1
    pos = {c: i for i, c in enumerate(ids)}
    out, gesehen = [], set()
    for b in bekannt:
        if b.get("gelernt_aus") or b.get("urteil") != "geholfen" or b["id"] in gesehen or b.get("art") in ("wolken", "kurve"):
            continue
        gut, schlecht = bilanz.get(b["id"], [0, 0])
        if schlecht > gut:
            continue
        stationen = [c for c in b.get("stationen_ids") or [] if c in pos]
        if not stationen or tag.isoformat() == b["tag"]:
            continue
        sel = np.zeros(len(ids), bool)
        sel[[pos[c] for c in stationen]] = True
        if not aehnlich(gebietslage(st_roh, sel), b.get("lage_strom")):
            continue
        gesehen.add(b["id"])
        mod = b.get("modell")
        mods = b.get("modelle") or ([mod] if mod else [])
        art = b["art"]
        if art in ("nur", "ohne"):      # harte Eingriffe nur abgeschwächt übertragen
            art = "stärker" if art == "nur" else "schwächer"
        out.append({"id": f"gelernt:{b['id']}", "von": tag, "bis": tag, "stationen": set(stationen),
                    "groessen": [g for g in b.get("groessen", []) if g in GROESSEN], "art": art,
                    "wert": LERN_ANTEIL * float(b.get("wert") or 0.0), "modell": mod, "modelle": mods, "gelernt_aus": b["id"],
                    "begruendung": f"gelernt aus {b['id']} ({b.get('begruendung') or 'ohne Begründung'})"})
    return out


def im_polygon(lat, lon, poly):
    """Punkt in Polygon (Strahlverfahren), poly = [(lat, lon), …] oder eine Liste solcher Flächen (dann: in einer davon)."""
    if poly and isinstance(poly[0][0], (list, tuple)):
        return any(im_polygon(lat, lon, p) for p in poly)
    drin = False
    j = len(poly) - 1
    for i in range(len(poly)):
        yi, xi = poly[i]
        yj, xj = poly[j]
        if (yi > lat) != (yj > lat) and lon < (xj - xi) * (lat - yi) / ((yj - yi) or 1e-12) + xi:
            drin = not drin
        j = i
    return drin


def anzeige_eingriffe(tag, ids, cdc, zuordnung):
    """Johnnys Verschiebungen (Wert hoch/runter, Temperaturkurve) für einen schon festgeschriebenen Tag:
    nur für die Anzeige der Vorhersagekarte, die Wertung nutzt weiter die feste Prognose. {Größe: (N,) K}."""
    out = {}
    for e in lies_eingriffe():
        if not e["von"] <= tag <= e["bis"] or e["art"] not in ("verschieben", "kurve"):
            continue
        sel = np.array([im_polygon(cdc[c]["lat"], cdc[c]["lon"], e["polygon"])
                        and e["hoehe_min"] <= (cdc[c].get("hoehe") or 0) <= e["hoehe_max"] for c in ids])
        if not sel.any():
            continue
        if e["art"] == "kurve":
            kv = kurven_verschiebung(e, tag, stunden_temperatur(zuordnung, ids, tag)) or {}
        else:
            kv = {g: np.full(len(ids), e["wert"]) for g in e["groessen"]}
        for g, x in kv.items():
            out.setdefault(g, np.zeros(len(ids)))[sel] += np.asarray(x)[sel]
    return out


def land_kuerzel(land):
    return LAENDER.get(land, land)


def lies_hinweise():
    """Zeilen wie: 2026-12-12 bis 2026-12-14: tmax tmin ICON-D2 stärker in BB MV  (# = Kommentar)
    Liefert [(von, bis, groessen, modell, wirkung, text, laender)]; laender = None heißt bundesweit."""
    out = []
    if not HINWEISE.exists():
        return out
    modelle = {m.lower(): m for m in EIN}
    modelle["dwd-mosmix"] = "MOSMIX"
    for zeile in HINWEISE.read_text(encoding="utf-8").splitlines():
        zeile = zeile.split("#")[0].strip()
        m = re.match(r"(\d{4}-\d{2}-\d{2})(?:\s*(?:bis|-|–)\s*(\d{4}-\d{2}-\d{2}))?\s*:\s*(.+)", zeile)
        if not m:
            continue
        von = _tag(m.group(1))
        bis = _tag(m.group(2)) if m.group(2) else von
        for teil in m.group(3).split(";"):
            woerter = re.findall(r"[\wäöüÄÖÜß\-]+", teil.lower())
            gs = sorted({g for wort in woerter for g in ALIAS.get(wort, [])})
            ms = [modelle[w] for w in woerter if w in modelle]
            wirk = [w for w in woerter if w in HINWEIS_FAKTOR]
            # Bundesländer nur als Großbuchstaben-Kürzel (BB, MV …), damit Wörter wie "st" nicht zählen
            laender = {w for w in re.findall(r"\b[A-Z]{2}\b", teil) if w in LAENDER.values()} or None
            if ms and wirk:
                for mod in ms:
                    out.append((von, bis, gs or list(GROESSEN), mod, wirk[-1], teil.strip(), laender))
    return out


# ---------------------------------------------------------------- Stufe 1
class Gedaechtnis:
    """Exponentiell gewichtete Fehlerstatistik je Modell, Größe, Station."""

    def __init__(self, n_st, lam=LAMBDA, schrumpf=SCHRUMPF, gruppe=None):
        shape = (len(GROESSEN), len(EIN), n_st)
        self.W, self.S1, self.S2 = np.zeros(shape), np.zeros(shape), np.zeros(shape)
        self.lam, self.schrumpf = lam, schrumpf
        self.gruppe = gruppe    # (N,) Gruppennummer: Schrumpfen zum Gruppenwert statt zum bundesweiten

    def altern(self):
        for a in (self.W, self.S1, self.S2):
            a *= self.lam

    def lernen(self, F, O, gewicht=None):
        """F: (G, M, N) Vorhersagen, O: (G, N) Messungen eines Tages. gewicht (G, N): Anteil, mit dem der Tag zählt."""
        e = O[:, None, :] - F
        ok = np.isfinite(e)
        e0 = np.where(ok, e, 0.0)
        g = 1.0 if gewicht is None else np.nan_to_num(gewicht)[:, None, :]
        self.W += ok * g
        self.S1 += e0 * g
        self.S2 += e0 * e0 * g

    def korrektur(self):
        """bias (G,M,N), mse (G,M,N), bundesweite Erfahrung (G,M)."""
        Wn = self.W.sum(2)
        with np.errstate(invalid="ignore", divide="ignore"):
            bn = self.S1.sum(2) / Wn
            mn = self.S2.sum(2) / Wn - bn ** 2
            mn_roh = self.S2.sum(2) / Wn
            k = self.schrumpf
            bz, mz, mrz = bn[..., None], mn[..., None], mn_roh[..., None]
            if self.gruppe is not None:
                bz, mz, mrz = (np.broadcast_to(x, self.W.shape).copy() for x in (bz, mz, mrz))
                for gr in np.unique(self.gruppe):
                    sel = self.gruppe == gr
                    if gr == 0 or not sel.any():
                        continue
                    Wg = self.W[..., sel].sum(2)
                    bg = self.S1[..., sel].sum(2) / Wg
                    mrg = self.S2[..., sel].sum(2) / Wg
                    ok = Wg > 0
                    bz[..., sel] = np.where(ok, bg, bn)[..., None]
                    mz[..., sel] = np.where(ok, mrg - bg ** 2, mn)[..., None]
                    mrz[..., sel] = np.where(ok, mrg, mn_roh)[..., None]
            bias = (self.S1 + k * bz) / (self.W + k)
            var_st = np.where(self.W > 0, self.S2 - self.S1 ** 2 / np.maximum(self.W, 1e-9), 0.0)
            mse = (var_st + k * mz) / (self.W + k)
            mse_roh = (self.S2 + k * mrz) / (self.W + k)
        # Niederschlag: keine additive Korrektur (sonst Regen aus dem Nichts), MSE roh
        i = GROESSEN.index("rr")
        bias[i] = 0.0
        mse[i] = mse_roh[i]
        return bias, np.maximum(mse, 0.05), Wn


# Johnny (15.12.): auf freien Gipfeln und Kämmen bestimmt nachts die Luftmasse die Temperatur, das Lauge-MOS
# ließ dort zu viel Auskühlung zu. Der Bias dieser Stationen schrumpft deshalb zum Wert der Gipfelgruppe statt
# zum bundesweiten (dort sind die Modelle ganz anders daneben, ECMWF Tmin z. B. +1,4 K statt −0,6 K).
# Tal- und Muldenlagen (Oberstdorf, Garmisch, Carlsfeld, Zinnwald …) gehören bewusst nicht dazu.
GIPFEL = {"05792": "Zugspitze", "01346": "Feldberg/Schwarzwald", "01832": "Großer Arber", "00722": "Brocken",
          "02349": "Hornisgrinde", "01358": "Fichtelberg", "05371": "Wasserkuppe", "02483": "Kahler Asten",
          "02638": "Klippeneck", "02290": "Hohenpeißenberg", "05426": "Weinbiet", "02601": "Kleiner Feldberg/Taunus",
          "04501": "Schmücke", "02618": "Kleiner Inselsberg", "03513": "Neuhaus am Rennweg"}
GIPFEL_GRUPPE = os.environ.get("LAUGE_GIPFEL", "1") == "1"


# Johnny (15.12.): Tmax und Tmin auf die Fenster 06–18 UTC bzw. 18–06 UTC lernen (wie MOSMIX, Karte, Turnier),
# statt auf die Extreme des Kalendertags. Messung aus sammle_txtn.py (tx12/tn12), wo sie fehlt, der Tageswert.
# Stufe-1-Test 15.10.–10.12. gegen die Fenster: Tn 1,396 -> 1,122 K (Bias +0,89 -> +0,11), Tx 0,918 -> 0,898 K.
FENSTER = os.environ.get("LAUGE_FENSTER", "1") == "1"


def fenster_beob(beob):
    """Kopie der Messungen, in der tmax/tmin durch tx12/tn12 ersetzt sind (falls vorhanden)."""
    if not FENSTER:
        return beob
    aus = {}
    for c, tage in beob.items():
        neu = {}
        for t, w in tage.items():
            if "tx12" in w or "tn12" in w:
                w = dict(w)
                if w.get("tx12") is not None:
                    w["tmax"] = w["tx12"]
                if w.get("tn12") is not None:
                    w["tmin"] = w["tn12"]
            neu[t] = w
        aus[c] = neu
    return aus


def gipfel_gruppe(ids):
    return np.array([1 if c in GIPFEL else 0 for c in ids]) if GIPFEL_GRUPPE else None


# Johnny (14.12., Frankfurt-Fall): unter geschlossener tiefer Wolkendecke strahlt es nachts kaum aus, Tmin bleibt höher.
# Bias je Modell deshalb getrennt für trübe und klare Nächte (bzw. Tage) gelernt und nach der vorhergesagten
# tiefen Bewölkung (Modellmittel) gemischt. An mit LAUGE_WOLKENBIAS=1.
WOLKENBIAS = os.environ.get("LAUGE_WOLKENBIAS", "0") == "1"   # noch aus: Test 14.12. siehe LIESMICH
WOLKE_KLAR, WOLKE_TRUEB = 30.0, 80.0      # % tiefe Wolken: darunter klar, darüber trüb, dazwischen gemischt


def trueb_anteil(nw):
    """Anteil 0..1 „trüb“ je Größe und Station aus den Wolken eines Tages (len(WOLKEN), M, N):
    Tmin nach den tiefen Wolken der Nacht, Tmax nach denen des Tages, Tagesmittel aus beiden."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        # tiefe Wolken, wo es sie gibt (MOSMIX, ICON, Gitter erst seit Dezember), sonst Gesamtbedeckung
        nacht = np.nanmean(nw[WOLKEN.index("nl_nacht")], 0)
        tag = np.nanmean(nw[WOLKEN.index("nl_tag")], 0)
        nacht = np.where(np.isfinite(nacht), nacht, np.nanmean(nw[WOLKEN.index("n_nacht")], 0))
        tag = np.where(np.isfinite(tag), tag, np.nanmean(nw[WOLKEN.index("n_tag")], 0))
    f = lambda x: np.clip((x - WOLKE_KLAR) / (WOLKE_TRUEB - WOLKE_KLAR), 0.0, 1.0)  # noqa: E731
    a = np.full((len(GROESSEN), nw.shape[-1]), np.nan)
    a[GROESSEN.index("tmin")] = f(nacht)
    a[GROESSEN.index("tmax")] = f(tag)
    a[GROESSEN.index("tmit")] = f((nacht + tag) / 2)
    return a


def wolken_bias(bias, ged_t, ged_k, anteil):
    """Bias (G, M, N) nach Bewölkung: wo der Wolkenanteil bekannt ist, Mischung aus Trüb- und Klar-Gedächtnis."""
    bt, _m, _w = ged_t.korrektur()
    bk, _m, _w = ged_k.korrektur()
    a = anteil[:, None, :]
    neu = a * bt + (1 - a) * bk
    return np.where(np.isfinite(a) & np.isfinite(neu), neu, bias)


def stufe1(F, bias, mse, Wn, faktor=None, anteile=False):
    """Kombination eines Tages. F (G,M,N). faktor (G,M,N) Hinweis-Gewichte oder None.
    anteile=True: zusätzlich der Anteil jedes Modells an der Mischung (G,M,N)."""
    C = F + bias
    w = 1.0 / mse
    w = np.where((Wn >= MIN_TAGE)[..., None] & np.isfinite(C), w, 0.0)
    if faktor is not None:
        # Ein per Hinweis bevorzugtes Modell ohne Erfahrung bekommt das mittlere Gewicht der anderen
        mittel = np.where(w > 0, w, 0.0).sum(1) / np.maximum((w > 0).sum(1), 1)
        mittel = np.where(mittel > 0, mittel, 1.0)
        neu_dabei = (faktor > 1) & (w == 0) & np.isfinite(F)
        w = np.where(neu_dabei, mittel[:, None, :], w)
        C = np.where(neu_dabei & ~np.isfinite(C), F, C)
        w = w * faktor
    sw = w.sum(1)
    with np.errstate(invalid="ignore", divide="ignore"):
        S = np.where(sw > 0, (w * np.nan_to_num(C)).sum(1) / sw, np.nan)
        streu = np.sqrt(np.where(sw > 0, (w * np.nan_to_num(C - S[:, None, :]) ** 2).sum(1) / sw, np.nan))
        if anteile:
            return C, S, streu, np.where(sw[:, None, :] > 0, w / sw[:, None, :], 0.0)
    return C, S, streu


# ---------------------------------------------------------------- Stufe 2
# Kurze Bilanz (Johnny): Liegen die Modelle weit auseinander, zählt, wer in den letzten Tagen
# gut lag. Eine zweite Fehlerstatistik mit kurzem Gedächtnis (Halbwert ~2,4 Tage) liefert ein
# eigenes Modellmittel; dessen Abstand zum normalen Mittel (und dasselbe mal Streuung) geht in die Lernstufe.
LAMBDA_KURZ = 0.75
SCHRUMPF_KURZ = 3.0


def merkmale(S, streu, C, F, stat, kurz=None, wolken=None):
    """Merkmalsmatrix je Größe: (G, N, K). kurz: Modellmittel mit kurzem Gedächtnis (G, N).
    wolken: Bedeckungsgrad (len(WOLKEN), M, N) in %, daraus Modellmittel und DWD-MOSMIX für Nacht und Tag."""
    G, M, N = C.shape
    out = []
    spanne = S[GROESSEN.index("tmax")] - S[GROESSEN.index("tmin")]
    if kurz is None:
        kurz = np.full_like(S, np.nan)
    if wolken is None:
        wolken = np.full((len(WOLKEN), M, N), np.nan)
    with np.errstate(invalid="ignore"), warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        n_mittel = np.nanmean(wolken, 1)                       # (W, N)
        n_icon = np.nanmean(wolken[:, [EIN.index("ICON-D2"), EIN.index("ICON-EU")]], 1)
    n_mos = wolken[:, EIN.index("MOSMIX")]
    wcols = [x[k] for x in (n_mittel, n_icon, n_mos) for k in range(len(WOLKEN))]
    for gi in range(G):
        d = kurz[gi] - S[gi]
        cols = [S[gi], streu[gi], np.isfinite(F[gi]).sum(0).astype(float), d, d * streu[gi]]
        cols += [C[gi, m] - S[gi] for m in range(M)]
        cols += [S[k] for k in range(G) if k != gi] + [spanne]
        cols += [stat[:, k] for k in range(stat.shape[1])]
        cols += wcols
        out.append(np.stack(cols, 1))
    return np.stack(out)


def lerne_stufe2(X, y):
    from sklearn.ensemble import HistGradientBoostingRegressor
    ok = np.isfinite(y) & np.isfinite(X[:, 0])
    if ok.sum() < 2000:
        return None
    mod = HistGradientBoostingRegressor(max_iter=120, learning_rate=0.05, max_leaf_nodes=15,
                                        min_samples_leaf=400, l2_regularization=1.0, random_state=0)
    mod.fit(X[ok], y[ok])
    return mod


def lerne_pop(X, y):
    from sklearn.ensemble import HistGradientBoostingClassifier
    ok = np.isfinite(y) & np.isfinite(X[:, 0])
    if ok.sum() < 2000:
        return None
    mod = HistGradientBoostingClassifier(max_iter=120, learning_rate=0.05, max_leaf_nodes=15,
                                         min_samples_leaf=400, l2_regularization=1.0, random_state=0)
    mod.fit(X[ok], (y[ok] >= 0.1).astype(int))
    return mod


# Bremse für Tmax/Tmin/Tmit (Johnny, 13.12.): die Lernstufe darf vom Modellmittel (Stufe 1) nur um
# a + b * Streuung der Modelle abweichen. Rückwärtstest 1.10.–11.12. mit 0,75/0,75: Tmin-MAE 1,359 -> 1,349 K,
# Fehler über 3 K 8,3 % -> 7,9 %, Tmax unverändert. LAUGE_BREMSE=aus schaltet sie ab, "a,b" setzt andere Werte.
_B = os.environ.get("LAUGE_BREMSE", "0.75,0.75")
BREMSE = tuple(float(x) for x in _B.split(",")) if _B and _B != "aus" else None


def bremsen(gi, p, S, streu):
    if BREMSE is None or GROESSEN[gi] not in ("tmax", "tmin", "tmit"):
        return p
    a, b = BREMSE
    lim = a + b * np.nan_to_num(streu, nan=0.0)
    return S + np.clip(p - S, -lim, lim)


def begrenzen(gi, x):
    if GROESSEN[gi] in ("rr", "fx", "ff", "sd"):
        x = np.maximum(x, 0.0)
    if GROESSEN[gi] == "rr":
        x = np.where(x < 0.05, 0.0, x)
    return x


# ---------------------------------------------------------------- Föhn (Johnny 18.12./2.1.)
# Föhn am bayerischen Alpenrand: alle Modelle 3–6 K zu kalt (18.12., 24.12., 1.1.), Gewichtung und Lernstufe
# (Bremse, min_samples_leaf) fangen das nicht. Deshalb eine eigene Tmax-Korrektur für Stationen am Alpenrand:
#   Korrektur = k_s * x_D,  x_D = max(0, Druckunterschied − 6 hPa) * min(1, 700-hPa-Südanteil / 55 km/h)
# (daten/foehn/tage.csv aus sammle_foehn.py, 06–18 UTC). k_s je Station aus früheren Tagen (Messung minus
# Lauge-MOS ohne Föhnkorrektur, nur Tage bis D−2), zum Wert der ganzen Gruppe geschrumpft, nicht negativ, höchstens 8 K.
# Rücktest 2.1. (19 Stationen, Okt.–Dez., Schwellen aus 27 Varianten gewählt, alle halfen): Tmax-MAE an Föhntagen
# 1,56 -> 1,34 K (17.11. 2,05 -> 1,13, 18.12. 2,93 -> 2,12, 30.12. 1,25 -> 1,01), alle Tage der Gruppe 1,130 -> 1,109 K.
# LAUGE_FOEHN=0 schaltet sie ab.
FOEHN = os.environ.get("LAUGE_FOEHN", "1") == "1"
FOEHN_M0, FOEHN_S0, FOEHN_LAMBDA, FOEHN_KAPPE = 6.0, 55.0, 20.0, 8.0
# x höchstens 5: am 1.1. (x 9,1, Föhn erst ab 15 UTC richtig stark) hätte die volle Stärke Garmisch um 5,6 K
# angehoben statt der nötigen 3,2 K; mit x ≤ 5 passen Garmisch, Piding und Kiefersfelden (±0,5 K). Im Rücktest bis 31.12. war x nie über 3,8.
FOEHN_XMAX = 5.0
FOEHN_DATEI = DATEN / "foehn" / "tage.csv"

# Mischung Tageswert und Stundenkurve (Johnny 2.1.2027): Tmax/Tmin = a · Lauge-Tageswert + (1 − a) · Extrem der
# Lauge-Stundenkurve (lauge_stunden, Tmax 06–18 UTC, Tmin 18–06 UTC, je 13 Stundenwerte, mindestens 10 vorhanden).
# Der erste Rücktest (81 Tage, a = 0,5 am besten) war durch die Tmin-Ablage vor dem 15.12. (anderes Fenster) verzerrt.
# Nachgerechnet mit den abgelegten Kurven, 16.–31.12., 7.100 Stationstage: a = 1 Tx 0,730 / Tn 0,752 K, a = 0,8
# 0,719 / 0,742, a = 0,5 0,743 / 0,766 K. Die Karte zeigt die Mischung, die Kurve wird auf sie verankert.
# Nur Kurven, die vor dem Lauf schon abgelegt waren (daten/lauge/stunden/L*/, keine Vorschau auf spätere Läufe).
# Föhnkorrektur, Hinweise und Eingriffe wirken weiter voll: gemischt wird das reine Lauge-MOS ohne Föhnkorrektur,
# danach kommen Föhn und der Unterschied mit/ohne Hinweis wieder dazu. Vorher: Spalten roh_tmax/roh_tmin
# (Lernstufe der Stundenkurve und Föhn lernen weiter an den ungemischten Werten). LAUGE_MISCHUNG=0 schaltet ab.
MISCHUNG = os.environ.get("LAUGE_MISCHUNG", "1") == "1"
MISCH_ANTEIL = {"tmax": 0.8, "tmin": 0.8}   # Anteil des Tageswerts
_KURVEN = {}


def _kurve(tag, ab_L):
    """Lauge-Stundenkurve {sid: [24]} für den Tag, aus dem kleinsten abgelegten Vorlauf ab ab_L."""
    for L_ in range(max(1, ab_L), 4):
        pfad = ZIEL / "stunden" / f"L{L_}" / f"{tag.isoformat()}.csv.gz"
        if pfad in _KURVEN:
            if _KURVEN[pfad]:
                return _KURVEN[pfad]
            continue
        k = {}
        if pfad.exists():
            try:
                with gzip.open(pfad, "rt", encoding="utf-8") as f:
                    for r in csv.DictReader(f, delimiter=";"):
                        k[r["station"]] = [float(r[f"h{h:02d}"]) if r.get(f"h{h:02d}") else np.nan for h in range(24)]
            except Exception as e:  # noqa
                print(f"{NAME}: Stundenkurve {pfad.name} nicht lesbar:", e)
        _KURVEN[pfad] = k
        if k:
            return k
    return {}


def kurven_extreme(ids, tag, L):
    """(Tx, Tn) der Lauge-Stundenkurve je Station (NaN, wo sie fehlt)."""
    heute_k, vor_k = _kurve(tag, L), _kurve(tag - timedelta(days=1), L - 1)
    tx, tn = np.full(len(ids), np.nan), np.full(len(ids), np.nan)
    for n, c in enumerate(ids):
        h, v = heute_k.get(c), vor_k.get(c)
        if h is not None:
            t_ = np.array(h[6:19])
            if np.isfinite(t_).sum() >= 10:
                tx[n] = np.nanmax(t_)
        if h is not None and v is not None:
            n_ = np.array(v[18:] + h[:7])
            if np.isfinite(n_).sum() >= 10:
                tn[n] = np.nanmin(n_)
    return tx, tn


def foehn_station(st):
    """Station am bayerisch-schwäbischen Alpenrand (ohne Gipfel über 1500 m)."""
    return st["lat"] < 48.0 and 9.6 < st["lon"] < 13.2 and st.get("hoehe", 0) < 1500


def lies_foehn():
    """{datum: [(lauf, m_max, s700_max)]} aus daten/foehn/tage.csv."""
    tab = {}
    if not FOEHN_DATEI.exists():
        return tab
    with FOEHN_DATEI.open(encoding="utf-8") as f:
        for r in csv.DictReader(f, delimiter=";"):
            if r.get("m_max"):
                tab.setdefault(r["datum"], []).append((r["lauf"], float(r["m_max"]), float(r.get("s700_max") or 0)))
    return tab


def foehn_x(tab, ds, bis=None):
    """Föhnstärke für Zieltag ds: neuester Abruf mit lauf <= bis (Prognose), sonst die Rückschau."""
    zeilen = tab.get(ds, [])
    prog = [z for z in zeilen if z[0] != "rueck" and (bis is None or z[0] <= bis)]
    z = max(prog) if prog else next((z for z in zeilen if z[0] == "rueck"), None)
    if z is None:
        return 0.0
    return min(FOEHN_XMAX, max(0.0, z[1] - FOEHN_M0) * min(1.0, max(0.0, z[2] / FOEHN_S0)))


# ---------------------------------------------------------------- Ablage
FELDER = (["station", "datum", "art", "erstellt", "eingefroren"] + GROESSEN + ["pop"] + [f"ohne_hinweis_{g}" for g in GROESSEN]
          + [f"{var}_wl_{g}" for var in VARIANTEN for g in GROESSEN] + ["streu_tmax", "streu_tmin"]
          + [f"w_{k}" for k in WOLKEN_EINGRIFF] + ["foehn", "roh_tmax", "roh_tmin"])


def lade_ablage(ziel=ZIEL):
    ab = {}
    for pfad in sorted(ziel.glob("20*.csv.gz")):
        ab.update(lade_ablage_datei(pfad))
    return ab


def lade_ablage_datei(pfad):
    with gzip.open(pfad, "rt", encoding="utf-8") as f:
        return {(r["station"], r["datum"]): r for r in csv.DictReader(f, delimiter=";")}


def speichere_ablage(ab, ziel=ZIEL):
    monate = {}
    for k, r in ab.items():
        monate.setdefault(k[1][:7], []).append(r)
    ziel.mkdir(parents=True, exist_ok=True)
    for monat, zeilen in monate.items():
        pfad = ziel / f"{monat}.csv.gz"
        neu = io_text(zeilen)
        if pfad.exists():
            with gzip.open(pfad, "rt", encoding="utf-8") as f:
                if f.read() == neu:
                    continue
        with gzip.open(pfad, "wt", newline="", encoding="utf-8") as f:
            f.write(neu)


def io_text(zeilen):
    import io
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=FELDER, delimiter=";", lineterminator="\n")
    w.writeheader()
    for r in sorted(zeilen, key=lambda r: (r["datum"], r["station"])):
        w.writerow({k: r.get(k, "") for k in FELDER})
    return buf.getvalue()


# ---------------------------------------------------------------- Hauptteil
def erzeuge(v, beob, zuordnung, cdc, jetzt=None, neu_rechnen=False, nur_stufe1=False, ohne_wetterlage=False,
            speichern=True, vorlauf=1, aktuell=False):
    """Rechnet alle fehlenden Lauge-MOS-Tage für einen Vorlauf (1, 2 oder 3 Tage).
    Liefert ({(cid, datum): {g: wert}}, ablage)."""
    L = vorlauf
    ziel = ordner(L)
    jetzt = jetzt or datetime.now(timezone.utc)
    heute = jetzt.date()
    ids = sorted(zuordnung)
    if speichern and L == 1 and not aktuell:
        try:
            hole_openmeteo_aktuell(cdc, ids, heute)
        except Exception as e:  # noqa
            print(f"{NAME}: aktuelle Open-Meteo-Läufe nicht verfügbar:", e)
    fc = lade_vorhersagen(v, zuordnung, L, aktuell=heute if aktuell else None)
    idx = {c: i for i, c in enumerate(ids)}
    N, G, M = len(ids), len(GROESSEN), len(EIN)
    tage_alle = sorted({_tag(k[1]) for k in fc})
    if not tage_alle:
        return {}, {}
    erster, letzter = tage_alle[0], min(tage_alle[-1], heute + timedelta(days=L))
    tage = [erster + timedelta(days=i) for i in range((letzter - erster).days + 1)]
    T = len(tage)
    ti = {t: i for i, t in enumerate(tage)}
    F = np.full((T, G, M, N), np.nan)
    NW = np.full((T, len(WOLKEN), M, N), np.nan)   # Bedeckungsgrad (%) je Modell, Nacht und Tag
    # Wolken von ECMWF, GFS und UKMO (Gitter, sammle_wolken.py) für die Modelle ohne eigene Stationswolken
    try:
        import sammle_wolken
        wolken_gitter = sammle_wolken.fuer_stationen([[cdc[c]["lat"], cdc[c]["lon"]] for c in ids])
        for t_i, tag in enumerate(tage):
            for name, a in wolken_gitter(tag, L).items():
                if name in EIN:
                    NW[t_i, :, EIN.index(name), :] = a.T[[sammle_wolken.SCHLUESSEL.index(k) for k in WOLKEN]]
    except Exception as e:  # noqa
        print("Wolken (Gitter) nicht verfügbar:", e)
    O = np.full((T, G, N), np.nan)
    for (cid, ds), ms in fc.items():
        t = _tag(ds)
        if t not in ti:
            continue
        for m, werte in ms.items():
            for g, x in werte.items():
                if g in GROESSEN:
                    F[ti[t], GROESSEN.index(g), EIN.index(m), idx[cid]] = x
                elif g in WOLKEN:
                    NW[ti[t], WOLKEN.index(g), EIN.index(m), idx[cid]] = x
    for cid, b in beob.items():
        if cid not in idx:
            continue
        for ds, werte in b.items():
            t = date(int(ds[:4]), int(ds[4:6]), int(ds[6:8]))
            if t in ti:
                for g, x in werte.items():
                    if g in GROESSEN:
                        O[ti[t], GROESSEN.index(g), idx[cid]] = x
    # Ausgangslage: Messungen des Ausgabetags bis zum Nachmittag, Schneehöhe
    IST_TX, IST_TN, IST_T17, SCHNEE = (np.full((T, N), np.nan) for _ in range(4))
    if IST_QUELLE.startswith("beob"):
        IST_TX, IST_TN = O[:, GROESSEN.index("tmax")].copy(), O[:, GROESSEN.index("tmin")].copy()
        if IST_QUELLE == "beob_tx":     # nur Höchstwert (Tiefstwert kann am Abend liegen)
            IST_TN[:] = np.nan
    else:
        for t, st in lies_ist().items():
            if t in ti:
                for c, w in st.items():
                    if c in idx:
                        for A, k in ((IST_TX, "tx"), (IST_TN, "tn"), (IST_T17, "t17")):
                            if w.get(k) is not None:
                                A[ti[t], idx[c]] = w[k]
    for cid, b in beob.items():
        if cid in idx:
            for ds, werte in b.items():
                t = date(int(ds[:4]), int(ds[4:6]), int(ds[6:8]))
                if t in ti and werte.get("schnee") is not None:
                    SCHNEE[ti[t], idx[cid]] = werte["schnee"]
    stat = np.array([[cdc[c]["hoehe"], cdc[c]["lat"], cdc[c]["lon"]] for c in ids])
    wl_alle = {}
    pfad_wl = DATEN / "wetterlage" / "wetterlage.json"
    if pfad_wl.exists():
        wl_alle = json.loads(pfad_wl.read_text(encoding="utf-8"))
    hinweise = lies_hinweise()
    eingriffe = lies_eingriffe()
    lernbsp = lies_lernbeispiele()
    entscheidungen = lies_entscheidungen()
    try:
        eingriffe_roh = json.loads(EINGRIFFE.read_text(encoding="utf-8")) if EINGRIFFE.exists() else []
    except ValueError:
        eingriffe_roh = []
    try:
        import sammle_stroemung
        strom = sammle_stroemung.fuer_stationen([[cdc[c]["lat"], cdc[c]["lon"]] for c in ids])
    except Exception as e:  # noqa
        print(f"{NAME}: Strömung nicht verfügbar:", e)
        strom = lambda tag, L: None  # noqa: E731

    ablage = lade_ablage(ziel) if not neu_rechnen else {}
    gr = gipfel_gruppe(ids)
    ged = Gedaechtnis(N, gruppe=gr)
    ged_k = Gedaechtnis(N, LAMBDA_KURZ, SCHRUMPF_KURZ, gruppe=gr)
    ged_trueb, ged_klar = Gedaechtnis(N, gruppe=gr), Gedaechtnis(N, gruppe=gr)   # Bias nach Bewölkung (WOLKENBIAS)
    S_all = np.full((T, G, N), np.nan)
    B_all = np.full((T, G, N), np.nan)   # MOSMIX bias-korrigiert (Grundlage der Variante "mos")
    X_all = [None] * T          # Merkmale ohne Wetterlage
    WL_all = [None] * T         # Wetterlage-Vektor des Tages (von D-2)
    ST_all = [None] * T         # Strömungsmerkmale des Zieltags (N, 10)
    STREU_all = [None] * T      # Modellstreuung (Stufe 1) je Tag (G, N)
    RG_all = [None] * T         # Johnnys Regeln je Größe: Strömung + Inversion (G, N, 16)
    IS_all = [None] * T         # Ausgangslage (N, len(IST_NAMEN))
    nied = niederung(stat)
    # Prognosen der Varianten (ohne, mit Wetterlage, mit Strömung) für die automatische Auswahl
    PV = {var: np.full((T, G, N), np.nan) for var in VARIANTEN}
    for (c, ds), r in ablage.items():
        t = _tag(ds)
        if t in ti and c in idx:
            for var, praefix in ((var, f"{var}_wl_") for var in VARIANTEN):
                for gi, g in enumerate(GROESSEN):
                    if r.get(praefix + g):
                        PV[var][ti[t], gi, idx[c]] = float(r[praefix + g])
    ergebnis = {}
    update = {}     # nur bei aktuell=True: neu gerechnete, noch nicht begonnene Tage
    cache = {}
    info = {"wetterlage_genutzt": {}, "stroemung_genutzt": {}, "ist_genutzt": {}, "mosmix_genutzt": {}, "vorschlaege": {}}
    check = []     # (Größe, Sektor, Fehler der Stufe 1) für die Prüfung von Johnnys Regel
    check_reg = []  # wie check, zusätzlich je Region
    REGIONEN_MASKE = {r: np.array([r in regionen(cdc[c]) for c in ids]) for r in REGION_NAMEN}
    inv_check_reg = {}  # Inversions-Check je Region: {Region: {Modell: [Summe |Fehler|, n]}}
    inv_check = {}  # Tmax bei Inversionsneigung: {Modell: [Summe |Fehler|, n]}
    neu = 0
    foehn_tab = lies_foehn() if FOEHN else {}
    foehn_maske = np.array([bool(cdc.get(c)) and foehn_station(cdc[c]) for c in ids]) if FOEHN else np.zeros(N, bool)
    foehn_roh = {}
    for t_i, tag in enumerate(tage):
        ged.altern()
        ged_k.altern()
        # Ausgabetag = D - L; an dem Tag liegen Messungen bis zum Vortag vor, also bis D-L-1
        if WOLKENBIAS:
            ged_trueb.altern()
            ged_klar.altern()
        if t_i >= L + 1:
            ged.lernen(F[t_i - L - 1], O[t_i - L - 1])
            ged_k.lernen(F[t_i - L - 1], O[t_i - L - 1])
            if WOLKENBIAS:
                a_ = trueb_anteil(NW[t_i - L - 1])
                ged_trueb.lernen(F[t_i - L - 1], O[t_i - L - 1], np.where(np.isfinite(a_), a_, 0.0))
                ged_klar.lernen(F[t_i - L - 1], O[t_i - L - 1], np.where(np.isfinite(a_), 1 - a_, 0.0))
        bias, mse, Wn = ged.korrektur()
        if WOLKENBIAS:
            bias = wolken_bias(bias, ged_trueb, ged_klar, trueb_anteil(NW[t_i]))
        C, S, streu = stufe1(F[t_i], bias, mse, Wn)
        _Ck, S_kurz, _sk = stufe1(F[t_i], *ged_k.korrektur())
        STREU_all[t_i] = streu
        S_all[t_i] = S
        cm = C[:, EIN.index("MOSMIX")]
        B_all[t_i] = np.where(np.isfinite(cm), cm, S)
        wl = wetterlage_vektor(wl_alle.get((tag - timedelta(days=L + 1)).isoformat()))
        if WL_AUSWAHL:
            wl = [wl[WL_NAMEN.index(k)] for k in WL_AUSWAHL]
        WL_all[t_i] = np.array(wl, dtype=float)
        X_all[t_i] = merkmale(S, streu, C, F[t_i], stat, wolken=NW[t_i])
        st_roh = strom(tag, L)
        ST_all[t_i] = stroemung_merkmale(st_roh, S[GROESSEN.index("tmit")],
                                         strom(tag - timedelta(days=1), L) if L > 0 else None)
        st4 = st_roh if st_roh is not None else np.full((N, 4), np.nan)
        st4 = np.concatenate([st4[:, :2], np.hypot(st4[:, 0], st4[:, 1])[:, None], st4[:, 3:4]], 1)
        kurz_d = (S_kurz - S) if not OHNE_KURZ else np.full_like(S, np.nan)
        # Ausgabetag D-L: bisherige Messung minus Lauge-Stufe-1 für denselben Tag (gleicher Vorlauf),
        # Messung minus Stufe 1 für den Zieltag (Persistenz), Schneehöhe vom Tag davor (KL, bis D-L-1)
        k_ = t_i - L
        if k_ >= 0:
            itx, itn = GROESSEN.index("tmax"), GROESSEN.index("tmin")
            IS_all[t_i] = np.stack([IST_TX[k_] - S_all[k_, itx], IST_TN[k_] - S_all[k_, itn],
                                    IST_TX[k_] - S[itx], IST_TN[k_] - S[itn],
                                    IST_T17[k_] - S[itn] if L == 1 else np.full(N, np.nan),
                                    SCHNEE[k_ - 1] if k_ >= 1 else np.full(N, np.nan)], 1)
        else:
            IS_all[t_i] = np.full((N, len(IST_NAMEN)), np.nan)
        if not aktuell and IST_FRUEH:
            IS_all[t_i][:, IST_NACHMITTAG] = np.nan   # verifizierter Stand: nur, was um 09 UTC gemessen war
        RG_all[t_i] = np.stack([np.concatenate([ST_all[t_i], inversion_merkmale(gi, C, S, st4, nied),
                                                np.stack([kurz_d[gi], kurz_d[gi] * streu[gi]], 1)], 1)
                                for gi in range(G)])

        if tag < START:
            continue
        ds = tag.isoformat()
        ausgabe = tag - timedelta(days=L)
        art = "live" if heute <= ausgabe else "nachgerechnet"
        if aktuell and L == 1 and tag == heute:
            art = "live"      # laufender Tag nur für die Anzeige (heute.csv.gz), nie in die Ablage
        fertig = all((c, ds) in ablage for c in ids if np.isfinite(S[:, idx[c]]).any())
        # Schon gerechnete Tage bleiben, wie sie sind; fehlt nur die Strömungsvariante (neu seit 13.12.),
        # wird sie nachgetragen, damit die Auswahl gleich genug Vergleichstage hat
        nur_wind = (art != "live" and fertig and np.isfinite(ST_all[t_i][:, :6]).all(1).any()
                    and not any(f"wind_wl_{g}" in ablage.get((c, ds), {}) for c in ids[:50] for g in ("tmax", "tmin")))
        # dasselbe für die Ausgangslage (neu seit 14.12.)
        nur_wind = nur_wind or (art != "live" and fertig and np.isfinite(IS_all[t_i][:, :2]).any()
                                and sum(np.isfinite(IS_all[k][:, :2]).any() for k in range(t_i - L)) >= MIN_LERNTAGE + NEU_LERNEN
                                and not any(ablage.get((c, ds), {}).get(f"ist_wl_{g}") for c in ids[:50]
                                            for g in ("tmax", "tmin")))
        if aktuell and art != "live":
            continue
        if aktuell:
            nur_wind = False
        if art != "live" and fertig and not nur_wind:
            for c in ids:
                r = ablage.get((c, ds))
                if r:
                    ergebnis[(c, ds)] = {g: float(r[g]) for g in GROESSEN if r.get(g)}
            continue

        # Hinweise für diesen Tag
        faktor = np.ones((G, M, len(ids)))
        hw_text = []
        for von, bis, gs, mod, wirk, text, laender in hinweise:
            if von <= tag <= bis:
                sel = np.ones(len(ids), bool) if laender is None else \
                    np.array([land_kuerzel(cdc[c]["land"]) in laender for c in ids])
                for g in gs:
                    gi = GROESSEN.index(g)
                    if wirk == "nur":
                        faktor[gi][:, sel] = np.minimum(faktor[gi][:, sel], 1e-6)
                        faktor[gi, EIN.index(mod), sel] = 1e6
                    else:
                        faktor[gi, EIN.index(mod), sel] *= HINWEIS_FAKTOR[wirk]
                hw_text.append(text)
        # Eingriffe per Polygon: Modellgewicht wie ein Hinweis, oder Wert direkt verschieben
        versch = np.zeros((G, len(ids)))
        NWh = NW[t_i].copy()            # Wolken mit Johnnys Eingriffen
        sd_faktor = np.ones(len(ids))   # Sonne direkt nach dem freien Himmel am Tag
        wolk_sel = np.zeros(len(ids), bool)
        gelernt = []
        for e in gelernte_eingriffe(lernbsp, tag, st_roh, ids):
            ent = entscheidungen.get((e["id"], ds))
            if ent == "verworfen":
                continue
            if ent == "angenommen" or VORSCHLAG_MODUS == "sofort":
                gelernt.append(e)
            elif tag >= heute:   # nur kommende Tage als Vorschlag zeigen
                vb = next((x for x in eingriffe_roh if x.get("id") == e["gelernt_aus"]), {})
                info["vorschlaege"][f"{e['id']}|{ds}"] = {
                    "id": e["id"], "tag": ds, "art": e["art"], "wert": e["wert"], "modell": e["modell"],
                    "groessen": e["groessen"], "begruendung": e["begruendung"], "gelernt_aus": e["gelernt_aus"],
                    "stationen": len(e["stationen"]), "polygon": vb.get("polygon")}
        for e in eingriffe + gelernt:
            if not e["von"] <= tag <= e["bis"]:
                continue
            sel = (np.array([c in e["stationen"] for c in ids]) if "stationen" in e else
                   np.array([im_polygon(cdc[c]["lat"], cdc[c]["lon"], e["polygon"])
                             and e["hoehe_min"] <= (cdc[c].get("hoehe") or 0) <= e["hoehe_max"] for c in ids]))
            if not sel.any():
                continue
            if e["art"] == "wolken":
                wolk_sel |= sel
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore", RuntimeWarning)
                    alt_tag = np.nanmean(NWh[WOLKEN.index("n_tag")][:, sel], 0)
                    for k, x in e["wolken"].items():
                        NWh[WOLKEN.index(k)][:, sel] = x
                    for zeit in ("nacht", "tag"):
                        if any(k.endswith(zeit) for k in e["wolken"]):
                            NWh[WOLKEN.index(f"n_{zeit}")][:, sel] = np.fmax(NWh[WOLKEN.index(f"nl_{zeit}")][:, sel],
                                                                          NWh[WOLKEN.index(f"nmh_{zeit}")][:, sel])
                    neu_tag = np.nanmean(NWh[WOLKEN.index("n_tag")][:, sel], 0)
                ok_ = np.isfinite(alt_tag) & np.isfinite(neu_tag)
                q = np.where(ok_, (100.0 - np.nan_to_num(neu_tag)) / np.maximum(100.0 - np.nan_to_num(alt_tag), 10.0), 1.0)
                if any(k.endswith("tag") for k in e["wolken"]):
                    sd_faktor[sel] *= np.clip(q, 0.0, 3.0)
            if e["art"] == "kurve":
                kv = kurven_verschiebung(e, tag, stunden_temperatur(zuordnung, ids, tag))
                for g, x in (kv or {}).items():
                    versch[GROESSEN.index(g), sel] += x[sel]
            for g in ([] if e["art"] in ("wolken", "kurve") else e["groessen"]):
                gi = GROESSEN.index(g)
                if e["art"] == "verschieben":
                    versch[gi, sel] += e["wert"]
                elif e["art"] == "nur":    # mehrere Modelle: nur diese, untereinander nach ihrer Güte
                    faktor[gi][:, sel] = np.minimum(faktor[gi][:, sel], 1e-6)
                    for m in e.get("modelle") or [e["modell"]]:
                        faktor[gi, EIN.index(m), sel] = 1e6
                else:
                    for m in e.get("modelle") or [e["modell"]]:
                        faktor[gi, EIN.index(m), sel] *= HINWEIS_FAKTOR[e["art"]]
            hw_text.append(f"Eingriff {e.get('id', '')}: {e.get('text') or e.get('begruendung', '')}".strip())
            info.setdefault("eingriffe", {})[f"{e.get('id', '')}|{tag.isoformat()}"] = {
                "id": e.get("id"), "tag": tag.isoformat(), "stationen": [c for c, x in zip(ids, sel) if x],
                "groessen": e["groessen"], "art": e["art"], "wert": e["wert"], "modell": e["modell"],
                "modelle": e.get("modelle"), "begruendung": e.get("begruendung", ""), "gelernt_aus": e.get("gelernt_aus"), "wolken": e.get("wolken"),
                "bereiche": e.get("bereiche"),
                "lage_strom": gebietslage(st_roh, sel)}
        betroffen = (faktor != 1).any((0, 1)) | (versch != 0).any(0) | wolk_sel
        mit_hinweis = bool(hw_text)
        if mit_hinweis:
            # gesetzte Wolken wirken auch über den Wolken-Bias (trübe Nacht -> Tmin höher)
            bias_h = wolken_bias(bias, ged_trueb, ged_klar, trueb_anteil(NWh)) if WOLKENBIAS and wolk_sel.any() else bias
            Ch, Sh, streuh, anteil_h = stufe1(F[t_i], bias_h, mse, Wn, faktor, anteile=True)
            anteil_r = stufe1(F[t_i], bias_h, mse, Wn, None, anteile=True)[3]
            Xh = merkmale(Sh, streuh, Ch, F[t_i], stat, wolken=NWh)

        def mit_wl(X, k):
            return np.concatenate([X, np.broadcast_to(WL_all[k], (X.shape[0], len(WL_all[k])))], 1)

        def mit_wind(X, k, gi):
            return np.concatenate([X, RG_all[k][gi]], 1)

        def mit_ist(X, k, gi):
            return np.concatenate([X, RG_all[k][gi], IS_all[k]], 1)

        # Lernstufe: nur Tage bis D-2 mit Messung
        lern = [k for k in range(t_i - L) if np.isfinite(S_all[k]).any()]
        endg = np.array(S)
        ohne_h = np.array(S)
        for gi in range(G):
            lernt = (not nur_stufe1 and GROESSEN[gi] not in OHNE_STUFE2 and len(lern) >= MIN_LERNTAGE)
            if not lernt:
                endg[gi] = begrenzen(gi, (Sh if mit_hinweis else S)[gi])
                ohne_h[gi] = begrenzen(gi, S[gi])
                continue
            # Nachgerechnete Tage: Lernstufe nur alle NEU_LERNEN Tage neu (spart Zeit, bleibt ohne
            # Blick in die Zukunft, weil ein älteres Modell nur noch ältere Messungen kennt)
            alt = cache.get(gi)
            if art == "live" or alt is None or t_i - alt[0] >= NEU_LERNEN:
                y = np.concatenate([O[k, gi] - S_all[k, gi] for k in lern])
                Xo = np.concatenate([X_all[k][gi] for k in lern])
                mods = {"ohne": lerne_stufe2(Xo, y)}
                if not ohne_wetterlage and len(WL_all[t_i]):
                    Xm = np.concatenate([mit_wl(X_all[k][gi], k) for k in lern])
                    mods["mit"] = lerne_stufe2(Xm, y)
                if not OHNE_STROEMUNG and np.isfinite(ST_all[t_i][:, :6]).any():
                    Xw = np.concatenate([mit_wind(X_all[k][gi], k, gi) for k in lern])
                    mods["wind"] = lerne_stufe2(Xw, y)
                if np.isfinite(IS_all[t_i][:, :2]).any() and sum(np.isfinite(IS_all[k][:, :2]).any() for k in lern) >= MIN_LERNTAGE:
                    Xi = np.concatenate([mit_ist(X_all[k][gi], k, gi) for k in lern])
                    mods["ist"] = lerne_stufe2(Xi, y)
                if MOS_GRUNDLAGE:
                    ym = np.concatenate([O[k, gi] - B_all[k, gi] for k in lern])
                    mods["mos"] = lerne_stufe2(Xo, ym)
                cache[gi] = alt = (t_i, mods)
            varianten = {"ohne": (alt[1]["ohne"], lambda X: X)}
            if "mit" in alt[1]:
                varianten["mit"] = (alt[1]["mit"], lambda X: mit_wl(X, t_i))
            if "wind" in alt[1] and np.isfinite(ST_all[t_i][:, :6]).all(1).any():
                varianten["wind"] = (alt[1]["wind"], lambda X, gi=gi: mit_wind(X, t_i, gi))
            if "ist" in alt[1] and np.isfinite(IS_all[t_i][:, :2]).any():
                varianten["ist"] = (alt[1]["ist"], lambda X, gi=gi: mit_ist(X, t_i, gi))
            if "mos" in alt[1]:
                varianten["mos"] = (alt[1]["mos"], lambda X: X)
            pv = {}
            for var, (mod, fx) in varianten.items():
                if mod is None:
                    continue
                # Mit Hinweis/Eingriff: Modellmischung Sh plus die Korrektur der Lernstufe aus den Merkmalen des reinen MOS.
                # Nur bei gesetzten Wolken die geänderten Merkmale (darüber wirkt der Eingriff). Johnny 14.12.: sonst
                # reagierte die Lernstufe auf die neue Mischung und „ICON-EU stärker“ machte das Saarland kälter,
                # obwohl ICON-EU wärmer war.
                XXh = np.where(wolk_sel[None, :, None], Xh, X_all[t_i]) if mit_hinweis else None
                for name, SS, XX in (("", S, X_all[t_i]), ("h", Sh if mit_hinweis else None, XXh)):
                    if SS is None:
                        continue
                    # Grundlage: Modellmittel, bei "mos" das bias-korrigierte MOSMIX (mit Hinweis um Sh − S verschoben)
                    basis = SS[gi] if var != "mos" else B_all[t_i, gi] + (SS[gi] - S[gi])
                    p = np.array(basis)
                    ok = np.isfinite(p)
                    if ok.any():
                        p[ok] = basis[ok] + mod.predict(fx(XX[gi])[ok])
                    pv[var + name] = begrenzen(gi, bremsen(gi, p, basis, STREU_all[t_i][gi]))
                PV[var][t_i, gi] = pv[var]
            # Auswahl: Variante mit kleinerem MAE in den letzten 30 Tagen (Messungen bis D-2)
            wahl = "ohne"
            fenster = slice(max(0, t_i - 30 - L), t_i - L)
            for var, schluessel, feld in (("mit", "wetterlage_genutzt", "mae_mit"),
                                          ("wind", "stroemung_genutzt", "mae_wind"),
                                          ("ist", "ist_genutzt", "mae_ist"),
                                          ("mos", "mosmix_genutzt", "mae_mos")):
                if var not in pv:
                    continue
                e = {x: np.abs(O[fenster, gi] - PV[x][fenster, gi]) for x in ("ohne", var)}
                ok = np.isfinite(e["ohne"]) & np.isfinite(e[var])
                tage_ok = ok.any(1).sum()
                info[schluessel][GROESSEN[gi]] = {
                    "tage": int(tage_ok),
                    feld: round(float(e[var][ok].mean()), 3) if ok.any() else None,
                    "mae_ohne": round(float(e["ohne"][ok].mean()), 3) if ok.any() else None}
            # Gewinner unter den Varianten mit mindestens 10 Vergleichstagen
            beste = None
            for var in pv:
                if var.endswith("h") or var == "ohne":
                    continue
                e = {x: np.abs(O[fenster, gi] - PV[x][fenster, gi]) for x in ("ohne", var)}
                ok = np.isfinite(e["ohne"]) & np.isfinite(e[var])
                if ok.any(1).sum() >= 10:
                    m = e[var][ok].mean() - e["ohne"][ok].mean()
                    # nur mit klarem Vorsprung (1 %), sonst springt die Auswahl im Rauschen hin und her
                    if m < -0.01 * e["ohne"][ok].mean() and (beste is None or m < beste[0]):
                        beste = (m, var)
            if beste:
                wahl = beste[1]
            for var, schluessel in (("mit", "wetterlage_genutzt"), ("wind", "stroemung_genutzt"), ("ist", "ist_genutzt"),
                                    ("mos", "mosmix_genutzt")):
                if GROESSEN[gi] in info[schluessel]:
                    info[schluessel][GROESSEN[gi]]["genutzt"] = wahl == var
            if wahl not in pv:
                wahl = next(iter(pv), None)
            if wahl is None:
                endg[gi] = begrenzen(gi, (Sh if mit_hinweis else S)[gi])
                ohne_h[gi] = begrenzen(gi, S[gi])
                continue
            ohne_h[gi] = pv[wahl]
            endg[gi] = pv[wahl + "h"] if mit_hinweis else pv[wahl]
        # Johnny (14.12./15.12.): Ein stärker gewichtetes Modell zieht Lauge-MOS⁺ in seine Richtung, gemessen am
        # fertigen reinen Lauge-MOS (nicht an der Mischung vor der Lernstufe): plus = rein + Σ Δanteil·(Modellwert − rein)
        # über die stärker (bzw. nur) gewichteten Modelle; ohne solche über die schwächer gewichteten (weg vom Modell).
        if mit_hinweis:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", RuntimeWarning)
                for gi in range(G):
                    hoch = faktor[gi] > 1
                    tief = (faktor[gi] < 1) & ~hoch.any(0)[None, :]
                    geaendert = hoch | tief
                    hat = geaendert.any(0) & ~wolk_sel
                    if not hat.any():
                        continue
                    da = np.where(geaendert, anteil_h[gi] - anteil_r[gi], 0.0)
                    # Richtung und Ziel: der Wert, den das Modell selbst rechnet (wie in Johnnys Karten), nicht bias-korrigiert
                    Fm = F[t_i][gi]
                    schub = np.nansum(np.where(geaendert & np.isfinite(Fm), da * (Fm - ohne_h[gi][None, :]), 0.0), 0)
                    endg[gi] = np.where(hat & np.isfinite(ohne_h[gi]), begrenzen(gi, ohne_h[gi] + schub), endg[gi])
        # Sonne bei gesetzter Tagesbewölkung: reines MOS mal Anteil freien Himmels (neu / vorher)
        if (sd_faktor != 1).any():
            gi = GROESSEN.index("sd")
            endg[gi] = np.where(sd_faktor != 1, begrenzen(gi, ohne_h[gi] * sd_faktor), endg[gi])
        # Verschiebungen aus Eingriffen zuletzt (die Variante "ohne_hinweis" bleibt unverschoben)
        if (versch != 0).any():
            for gi in range(G):
                if (versch[gi] != 0).any():
                    endg[gi] = begrenzen(gi, endg[gi] + versch[gi])
        # Niederschlagswahrscheinlichkeit (>= 0,1 mm, wie RSK) aus denselben Merkmalen gelernt
        gi = GROESSEN.index("rr")
        pop = np.full(N, np.nan)
        if not nur_stufe1 and len(lern) >= MIN_LERNTAGE:
            alt = cache.get("pop")
            if art == "live" or alt is None or t_i - alt[0] >= NEU_LERNEN:
                Xp = np.concatenate([X_all[k][gi] for k in lern])
                yp = np.concatenate([O[k, gi] for k in lern])
                cache["pop"] = alt = (t_i, lerne_pop(Xp, yp))
            if alt[1] is not None:
                XX, SS = (Xh, Sh) if mit_hinweis else (X_all[t_i], S)
                ok = np.isfinite(SS[gi])
                if ok.any():
                    pop[ok] = alt[1].predict_proba(XX[gi][ok])[:, 1]
        # Prüfung von Johnnys Regel: Fehler der Stufe 1 (Messung minus Modellmittel) je Sektor
        if np.isfinite(ST_all[t_i][:, :6]).all(1).any():
            for g in ("tmax", "tmin", "tmit"):
                gi = GROESSEN.index(g)
                f = O[t_i, gi] - S[gi]
                st_ = ST_all[t_i]
                kalt = S[GROESSEN.index("tmit")] < KALT
                for name, m in (("ost_kalt", (st_[:, 3] == 1) & kalt), ("sw_w_kalt", (st_[:, 4] == 1) & kalt),
                                ("sonst_kalt", (st_[:, 3] == 0) & (st_[:, 4] == 0) & kalt),
                                ("sw_auflebend", st_[:, 8] >= 1.0), ("sw_druckfall", st_[:, 9] >= 3.0)):
                    ok = m & np.isfinite(f)
                    if ok.any():
                        check.append((g, name, float(f[ok].sum()), int(ok.sum()),
                                      float((O[t_i, gi] - endg[gi])[ok & np.isfinite(endg[gi])].sum()),
                                      int((ok & np.isfinite(endg[gi])).sum())))
                    # dasselbe je Region (Nord/Ost/Süd/West, Niederung/Bergland)
                    for reg, rm in REGIONEN_MASKE.items():
                        okr = ok & rm
                        if okr.any():
                            check_reg.append((g, name, reg, float(f[okr].sum()), int(okr.sum()),
                                              float((O[t_i, gi] - endg[gi])[okr & np.isfinite(endg[gi])].sum()),
                                              int((okr & np.isfinite(endg[gi])).sum())))
        gi = GROESSEN.index("tmax")
        lage = RG_all[t_i][gi][:, 12]
        for name, m in (("inversion", lage >= 0.4), ("sonst", lage < 0.1)):
            for mi, mod in enumerate(EIN + ["Lauge-MOS"]):
                x = endg[gi] if mod == "Lauge-MOS" else F[t_i, gi, mi]
                ok = m & np.isfinite(x) & np.isfinite(O[t_i, gi])
                if ok.any():
                    a = inv_check.setdefault(name, {}).setdefault(mod, [0.0, 0])
                    a[0] += float(np.abs(O[t_i, gi] - x)[ok].sum())
                    a[1] += int(ok.sum())
                if ok.any() and name == "inversion":
                    for reg, rm in REGIONEN_MASKE.items():
                        if (ok & rm).any():
                            a = inv_check_reg.setdefault(reg, {}).setdefault(mod, [0.0, 0])
                            a[0] += float(np.abs(O[t_i, gi] - x)[ok & rm].sum())
                            a[1] += int((ok & rm).sum())
        if nur_wind:
            for c in ids:
                n = idx[c]
                r = ablage.get((c, ds))
                if r is not None:
                    for var in ("wind", "ist"):
                        r.update({f"{var}_wl_{g}": f"{PV[var][t_i, gi, n]:.2f}" for gi, g in enumerate(GROESSEN)
                                  if np.isfinite(PV[var][t_i, gi, n])})
                    ergebnis[(c, ds)] = {g: float(r[g]) for g in GROESSEN if r.get(g)}
            continue
        # Föhnkorrektur Tmax (siehe FOEHN); Lernen aus Lauge-MOS ohne Korrektur (Spalte "foehn" abgezogen)
        foehn_korr = np.zeros(N)
        if FOEHN and foehn_maske.any() and not nur_stufe1:
            gi = GROESSEN.index("tmax")
            for k in range(t_i):        # Lauge-MOS ohne Föhnkorrektur der Vortage aus der Ablage
                dk = tage[k].isoformat()
                for n in np.where(foehn_maske)[0]:
                    rk = ablage.get((ids[n], dk))
                    if (ids[n], dk) not in foehn_roh and rk and (rk.get("roh_tmax") or rk.get("tmax")):
                        foehn_roh[(ids[n], dk)] = float(rk.get("roh_tmax") or rk["tmax"]) - float(rk.get("foehn") or 0)
            xd = foehn_x(foehn_tab, ds, ausgabe.isoformat())
            if xd > 0:
                sxr, sxx = np.zeros(N), np.zeros(N)
                for k in lern:
                    xk = foehn_x(foehn_tab, tage[k].isoformat())
                    if xk <= 0:
                        continue
                    for n in np.where(foehn_maske)[0]:
                        roh = foehn_roh.get((ids[n], tage[k].isoformat()))
                        if roh is not None and np.isfinite(O[k, gi, n]):
                            sxr[n] += xk * (O[k, gi, n] - roh)
                            sxx[n] += xk * xk
                kg = sxr.sum() / sxx.sum() if sxx.sum() > 0 else 0.0
                ks = np.maximum(0.0, (sxr + FOEHN_LAMBDA * kg) / (sxx + FOEHN_LAMBDA))
                foehn_korr = np.where(foehn_maske, np.minimum(FOEHN_KAPPE, ks * xd), 0.0)
                info.setdefault("foehn", {})[ds] = {"x": round(xd, 2), "k_gruppe": round(kg, 3),
                                                    "stationen": int((foehn_korr > 0.05).sum()),
                                                    "max": round(float(foehn_korr.max()), 2)}
            for n in np.where(foehn_maske)[0]:
                if np.isfinite(endg[gi, n]):
                    foehn_roh[(ids[n], ds)] = float(endg[gi, n])
            if (foehn_korr > 0).any():
                endg[gi] = np.where(np.isfinite(endg[gi]), endg[gi] + foehn_korr, endg[gi])
                if mit_hinweis:
                    ohne_h[gi] = np.where(np.isfinite(ohne_h[gi]), ohne_h[gi] + foehn_korr, ohne_h[gi])
        # Mischung mit der Stundenkurve (siehe MISCHUNG)
        roh_misch = {}
        if MISCHUNG and not nur_stufe1:
            ex = dict(zip(("tmax", "tmin"), kurven_extreme(ids, tag, L)))
            for g, a in MISCH_ANTEIL.items():
                gi = GROESSEN.index(g)
                f_ = foehn_korr if g == "tmax" else 0.0
                ok = np.isfinite(ex[g]) & np.isfinite(endg[gi]) & (np.isfinite(ohne_h[gi]) if mit_hinweis else True)
                if not ok.any():
                    continue
                roh_misch[g] = np.where(ok, endg[gi], np.nan)
                basis = ohne_h[gi] if mit_hinweis else endg[gi]
                gem = a * (basis - f_) + (1 - a) * ex[g] + f_
                if mit_hinweis:
                    endg[gi] = np.where(ok, gem + endg[gi] - ohne_h[gi], endg[gi])
                    ohne_h[gi] = np.where(ok, gem, ohne_h[gi])
                else:
                    endg[gi] = np.where(ok, gem, endg[gi])
            if roh_misch and art == "live":
                info.setdefault("mischung", {"seit": ds, "anteil_tageswert": MISCH_ANTEIL})
        erstellt = jetzt.strftime("%Y-%m-%dT%H:%MZ")
        frieren = not aktuell and art == "live" and fester_eingang_da(ausgabe, jetzt)
        for c in ids:
            n = idx[c]
            werte = {g: float(endg[gi, n]) for gi, g in enumerate(GROESSEN) if np.isfinite(endg[gi, n])}
            if not werte:
                continue
            r = {"station": c, "datum": ds, "art": art, "erstellt": erstellt,
                 **{g: f"{x:.2f}" for g, x in werte.items()}}
            if np.isfinite(pop[n]):
                r["pop"] = f"{pop[n]:.3f}"
            if foehn_korr[n] > 0.005:
                r["foehn"] = f"{foehn_korr[n]:.2f}"
            for g, x in roh_misch.items():
                if np.isfinite(x[n]):
                    r[f"roh_{g}"] = f"{x[n]:.2f}"
            for g in ("tmax", "tmin"):
                x = STREU_all[t_i][GROESSEN.index(g), n]
                if np.isfinite(x):
                    r[f"streu_{g}"] = f"{x:.2f}"
            # Wolken (Mittel der Modelle, ohne Eingriffe) für den Regler der Eingriffskarte
            for k in WOLKEN_EINGRIFF:
                w_ = NW[t_i, WOLKEN.index(k), :, n]
                if np.isfinite(w_).any():
                    r[f"w_{k}"] = f"{np.nanmean(w_):.0f}"
            for var in VARIANTEN:
                r.update({f"{var}_wl_{g}": f"{PV[var][t_i, gi, n]:.2f}" for gi, g in enumerate(GROESSEN)
                          if np.isfinite(PV[var][t_i, gi, n])})
            if mit_hinweis and betroffen[n]:
                r.update({f"ohne_hinweis_{g}": f"{ohne_h[gi, n]:.2f}" for gi, g in enumerate(GROESSEN)
                          if np.isfinite(ohne_h[gi, n])})
            if not aktuell and art == "live":
                r = einfrieren(ablage.get((c, ds)), r, frieren)
                werte = {g: float(r[g]) for g in GROESSEN if r.get(g) not in (None, "")}
            (update if aktuell else ablage)[(c, ds)] = r
            ergebnis[(c, ds)] = werte
            neu += 1
        if mit_hinweis:
            info.setdefault("hinweise", {})[ds] = hw_text
            info.setdefault("hinweis_groessen", {})[ds] = sorted(
                {g for von, bis, gs, *_ in hinweise if von <= tag <= bis for g in gs}
                | {g for e in info.get("eingriffe", {}).values() if e.get("tag") == ds for g in e["groessen"]})
        info["stand"] = ds
        with np.errstate(invalid="ignore", divide="ignore"):
            w = np.where((Wn >= MIN_TAGE)[..., None], 1.0 / mse, 0.0).mean(2)
            w = w / w.sum(1, keepdims=True)
        info["gewichte"] = {g: {m: round(float(w[gi, mi]), 3) for mi, m in enumerate(EIN) if w[gi, mi] > 0}
                            for gi, g in enumerate(GROESSEN)}
        info["bias"] = {g: {m: round(float(np.nanmean(bias[gi, mi])), 2) for mi, m in enumerate(EIN)
                            if Wn[gi, mi] >= MIN_TAGE} for gi, g in enumerate(GROESSEN)}
        # Johnny 18.12.: Gewichte je Station (Klick auf die Vorhersagekarte) und je Region (Verifikationsseite).
        # Je Station normiert, die Region ist das Mittel ihrer Stationen.
        with np.errstate(invalid="ignore", divide="ignore"):
            ws = np.where((Wn >= MIN_TAGE)[..., None] & np.isfinite(mse) & (mse > 0), 1.0 / mse, 0.0)
            ws = ws / ws.sum(1, keepdims=True)
        ws = np.nan_to_num(ws)
        info["gewichte_region"] = {
            r: {g: {m: round(float(ws[gi, mi, rm].mean()), 3) for mi, m in enumerate(EIN) if ws[gi, mi, rm].mean() > 0}
                for gi, g in enumerate(GROESSEN)}
            for r, rm in REGIONEN_MASKE.items() if rm.any()}
        info["gewichte_station"] = {
            "stand": ds, "modelle": EIN, "groessen": GROESSEN,
            "st": {c: [[int(round(ws[gi, mi, n] * 100)) for mi in range(M)] for gi in range(G)]
                   for n, c in enumerate(ids) if ws[:, :, n].sum() > 0}}
    if check:
        tab = {}
        for g, name, s1, n1, s2, n2 in check:
            a = tab.setdefault(g, {}).setdefault(name, [0.0, 0, 0.0, 0])
            a[0] += s1; a[1] += n1; a[2] += s2; a[3] += n2
        info["stroemung_check"] = {g: {name: {"modelle": round(a[0] / a[1], 2) if a[1] else None, "n": a[1],
                                              "lauge": round(a[2] / a[3], 2) if a[3] else None}
                                       for name, a in d.items()} for g, d in tab.items()}
        treg = {}
        for g, name, reg, s1, n1, s2, n2 in check_reg:
            a = treg.setdefault(g, {}).setdefault(name, {}).setdefault(reg, [0.0, 0, 0.0, 0])
            a[0] += s1; a[1] += n1; a[2] += s2; a[3] += n2
        info["stroemung_check_region"] = {
            g: {name: {reg: {"modelle": round(a[0] / a[1], 2) if a[1] else None, "n": a[1],
                             "lauge": round(a[2] / a[3], 2) if a[3] else None} for reg, a in d2.items()}
                for name, d2 in d.items()} for g, d in treg.items()}
        print(f"{NAME} (Vorlauf {L}) Strömungs-Check, Messung minus Vorhersage bei Kälte "
              f"(Modellmittel nach Bias-Korrektur / Lauge):")
        for g, d in info["stroemung_check"].items():
            print("  " + g + ": " + ", ".join(f"{k} {x['modelle']} / {x['lauge']} (n={x['n']})" for k, x in d.items()))
    if inv_check:
        info["inversion_check"] = {k: {m: {"mae": round(a[0] / a[1], 2), "n": a[1]} for m, a in d.items()}
                                   for k, d in inv_check.items()}
        info["inversion_check_region"] = {k: {m: {"mae": round(a[0] / a[1], 2), "n": a[1]} for m, a in d.items()}
                                          for k, d in inv_check_reg.items()}
        print(f"{NAME} (Vorlauf {L}) Inversions-Check Tmax, MAE roh je Modell:")
        for k, d in info["inversion_check"].items():
            print(f"  {k}: " + ", ".join(f"{m} {x['mae']} (n={x['n']})" for m, x in d.items()))
    if aktuell:
        if speichern and update:
            AKTUELL.mkdir(parents=True, exist_ok=True)
            if L == 1:
                schreibe_heute({k: r for k, r in update.items() if k[1] == heute.isoformat()}, heute, jetzt)
            with gzip.open(AKTUELL / f"tag{L}.csv.gz", "wt", newline="", encoding="utf-8") as f:
                f.write(io_text([r for k, r in update.items() if k[1] > heute.isoformat()]))
        print(f"{NAME} Update (Vorlauf {L}): {len(update)} Station-Tage")
        return ergebnis, update
    if speichern:
        speichere_ablage(ablage, ziel)
        alt = {}
        pfad_info = ziel / "info.json"
        if pfad_info.exists():
            alt = json.loads(pfad_info.read_text(encoding="utf-8"))
        hw = {**alt.get("hinweise", {}), **info.get("hinweise", {})}
        hg = {**alt.get("hinweis_groessen", {}), **info.get("hinweis_groessen", {})}
        eg = {**alt.get("eingriffe", {}), **info.get("eingriffe", {})}
        info = {**alt, **info, "hinweise": hw, "hinweis_groessen": hg, "eingriffe": eg,
                "vorschlaege": {k: x for k, x in info.get("vorschlaege", {}).items() if x["tag"] >= heute.isoformat()}}
        # Der Strömungs-Check vom großen Nachrechnen bleibt stehen, bis ein späterer mehr Tage umfasst
        n_ = lambda c: sum(x["n"] for d in (c or {}).values() for x in d.values())  # noqa: E731
        if n_(alt.get("stroemung_check")) > n_(info.get("stroemung_check")):
            info["stroemung_check"] = alt["stroemung_check"]
        n2_ = lambda c: sum(x["n"] for d in (c or {}).values() for e in d.values() for x in e.values())  # noqa: E731
        if n2_(alt.get("stroemung_check_region")) > n2_(info.get("stroemung_check_region")):
            info["stroemung_check_region"] = alt["stroemung_check_region"]
        if n_(alt.get("inversion_check")) > n_(info.get("inversion_check")):
            info["inversion_check"] = alt["inversion_check"]
        if n_(alt.get("inversion_check_region")) > n_(info.get("inversion_check_region")):
            info["inversion_check_region"] = alt["inversion_check_region"]
        gst = info.pop("gewichte_station", None)
        if gst and L == 1:
            (ziel / "gewichte_station.json").write_text(json.dumps(gst, separators=(",", ":")), encoding="utf-8")
        pfad_info.write_text(json.dumps(info, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{NAME} (Vorlauf {L}): {neu} Station-Tage neu gerechnet, {len(ergebnis)} insgesamt")
    LETZTE_INFO.clear()
    LETZTE_INFO.update(info)
    return ergebnis, ablage


# ---------------------------------------------------------------- Vorhersagetabelle
TABELLE = [("00403", "Berlin-Dahlem"), ("01443", "Freiburg"), ("01424", "Frankfurt/Main"),
           ("02667", "Köln/Bonn"), ("02564", "Kiel")]


def tageslaenge(lat, tag):
    """Astronomisch mögliche Sonnenscheindauer in Stunden."""
    n = tag.timetuple().tm_yday
    dekl = math.radians(23.44) * math.sin(math.radians(360 / 365 * (n - 81)))
    x = -math.tan(math.radians(lat)) * math.tan(dekl)
    return 24 / math.pi * math.acos(max(-1.0, min(1.0, x)))


def wetter_symbol(tmax, tmin, rr, pop, sd, lat, tag, cape=None, sicht=None, nebel_lang=0):
    """Symbolname (für die SVG-Symbole der Seite) und Text aus Sonnenanteil, Niederschlag,
    Temperatur und, falls vorhanden, CAPE (Gewitter)."""
    anteil = (sd or 0) / max(tageslaenge(lat, tag), 1)
    # Johnny 29.12.: sonnig ab 80 %, heiter 60–80, wolkig 30–60, stark bewölkt (kleine Sonne) 10–30
    if anteil >= 0.8:
        himmel = ("sonnig", "sonnig")
    elif anteil >= 0.6:
        himmel = ("heiter", "heiter")
    elif anteil >= 0.3:
        himmel = ("wolkig", "wolkig")
    elif anteil >= 0.1:
        himmel = ("stark_bewoelkt", "stark bewölkt")
    else:
        himmel = ("bedeckt", "bedeckt")
    rr = rr or 0
    if pop is None:  # ältere Tage ohne gelernte Wahrscheinlichkeit
        pop = 0.7 if rr >= 0.5 else 0.0
    if pop < 0.3 or rr < 0.2:
        # Nebel: Sichtweite am Morgen (03–10 UTC) unter 1 km und trocken
        if sicht is not None and sicht < 1000:
            # Johnny 29.12.: Nebel pur, wenn er sich bis in den Tag hält (≥ 3 h unter 1 km, 11–16 UTC)
            if nebel_lang >= 3:
                return ("nebel", "Nebel")
            if himmel[0] in ("sonnig", "heiter"):
                return ("nebel_sonne", "Nebel, dann sonnig")
            if himmel[0] in ("wolkig", "stark_bewoelkt"):
                return ("nebel_wolke_sonne", "Nebel, dann wolkig")
            return ("hochnebel", "Hochnebel")  # Johnny 29.12.: bedeckt + Nebel
        return himmel
    # Johnny 29.12.: Gewitter gibt es auch im Winter -> keine Tmax-Grenze, CAPE-Schwelle nach Jahreszeit
    # (Winter reicht flache Konvektion mit wenig CAPE unter kalter Höhenluft)
    cape_grenze = 100 if tag.month in (11, 12, 1, 2, 3) else 250 if tag.month in (4, 10) else 400
    if cape is not None and cape >= cape_grenze and pop >= 0.4:
        # Johnny 29.12.: Schnee- und Schneeregengewitter mit 1, 2, 3 Stufen (< 1, 1–5, ab 5 mm)
        stufe = "_leicht" if rr < 1 else "_stark" if rr >= 5 else ""
        if tmax is not None and tmax <= 1.5:
            return ("gewitter_schnee" + stufe, "Schneegewitter")
        if tmax is not None and tmax <= 3.5 and (tmin or 0) <= 0.5:
            return ("gewitter_schneeregen" + stufe, "Gewitter mit Schneeregen")
        # Johnny 29.12.: 1 Strich bis 5 mm, 2 Striche 5–10 mm, 3 Striche ab 10 mm;
        # mit Sonne wie bei Schauern (Wahrscheinlichkeit < 60 %, Sonne ≥ 10 %)
        sonne = "_sonne" if pop < 0.6 and anteil >= 0.1 else ""
        if rr >= 10:
            return ("gewitter" + sonne + "_stark", "kräftige Gewitter")
        if rr >= 5:
            return ("gewitter" + sonne, "Gewitter mit Starkregen")
        return ("gewitter" + sonne + "_leicht", "Gewitter")
    schnee = tmax is not None and tmax <= 1.5
    misch = not schnee and tmax is not None and tmax <= 3.5 and (tmin or 0) <= 0.5
    if schnee:
        if pop < 0.6:
            return ("schneeschauer", "Schneeschauer")
        # Johnny 29.12.: 1, 2, 3, 5 Flocken; stark bleibt ab 5 mm
        if rr >= 5:
            return ("schnee_stark", "starker Schneefall")
        if rr >= 3:
            return ("schnee_kraeftig", "kräftiger Schneefall")
        return ("schnee_leicht", "leichter Schneefall") if rr < 1 else ("schnee", "Schneefall")
    if misch:
        if rr >= 5:
            return ("schneeregen_stark", "starker Schneeregen")
        return ("schneeregen_leicht", "leichter Schneeregen") if rr < 1 else ("schneeregen", "Schneeregen")
    # Johnny 29.12.: Regen und Schauer in vier Stufen (1, 2, 3, 5 Striche)
    if pop < 0.6 and anteil >= 0.1:
        if rr >= 10:
            return ("schauer_stark", "starke Schauer")
        if rr >= 5:
            return ("schauer_kraeftig", "kräftige Schauer")
        return ("schauer_leicht", "leichte Schauer") if rr < 1 else ("schauer", "Schauer")
    if rr >= 10:
        return ("starkregen", "starker Regen")
    if rr >= 5:
        return ("regen_kraeftig", "kräftiger Regen")
    return ("regen_leicht", "leichter Regen") if rr < 1 else ("regen", "Regen")


def hole_cape(cdc, ids, heute):
    """Höchste CAPE (06–18 UTC) und geringste Sichtweite am Morgen (03–10 UTC) je Tag für die wenigen
    Tabellenorte, Open-Meteo best match (~5 Einheiten). Liefert ({(sid, tag): cape}, {(sid, tag): sicht}, {(sid, tag): Stunden 11–16 UTC unter 1 km})."""
    try:
        import sammle_openmeteo as om
        url = ("https://api.open-meteo.com/v1/forecast"
               f"?latitude={','.join(str(cdc[i]['lat']) for i in ids)}"
               f"&longitude={','.join(str(cdc[i]['lon']) for i in ids)}"
               f"&hourly=cape,visibility&start_date={heute.isoformat()}&end_date={(heute + timedelta(days=3)).isoformat()}"
               "&timezone=UTC")
        antwort = om.hole_json(url, versuche=2)
        antwort = antwort if isinstance(antwort, list) else [antwort]
    except Exception as e:  # noqa
        print(f"{NAME}: CAPE/Sicht nicht verfügbar:", e)
        return {}, {}, {}
    cape, sicht, lang = {}, {}, {}
    for sid, x in zip(ids, antwort):
        h = x.get("hourly", {})
        for t, c, v in zip(h.get("time", []), h.get("cape", []), h.get("visibility", [])):
            k, std = (sid, t[:10]), int(t[11:13])
            if c is not None and 6 <= std <= 18:
                cape[k] = max(cape.get(k, 0), c)
            if v is not None and 3 <= std <= 10:
                sicht[k] = min(sicht.get(k, 1e9), v)
            if v is not None and 11 <= std <= 16 and v < 1000:
                lang[k] = lang.get(k, 0) + 1
    return cape, sicht, lang


def prognose_tabelle(cdc, jetzt=None):
    """Lauge-MOS für heute und die nächsten 3 Tage an ausgewählten Orten (Tag k aus dem Vorlauf k,
    heute aus der gestern ausgegebenen Prognose, in der Anzeige ergänzt um heute.csv.gz)."""
    jetzt = jetzt or datetime.now(timezone.utc)
    heute = jetzt.date()
    ablagen = {L: lade_prognose(L, heute) for L in (1, 2, 3)}
    cape, sicht, nebel_lang = hole_cape(cdc, [sid for sid, _ in TABELLE if sid in cdc], heute)
    orte = []
    for sid, name in TABELLE:
        if sid not in cdc:
            continue
        tage = []
        # Heute: die gestern ausgegebene Prognose (Vorlauf 1), dann Tag 1 bis 3
        for k, L in ((0, 1), (1, 1), (2, 2), (3, 3)):
            tag = heute + timedelta(days=k)
            r = ablagen[L].get((sid, tag.isoformat()))
            if not r:
                tage.append({"datum": tag.isoformat()})
                continue

            def z(k):
                return float(r[k]) if r.get(k) else None

            sym, text = wetter_symbol(z("tmax"), z("tmin"), z("rr"), z("pop"), z("sd"), cdc[sid]["lat"], tag,
                                      cape.get((sid, tag.isoformat())), sicht.get((sid, tag.isoformat())),
                                      nebel_lang.get((sid, tag.isoformat()), 0))
            tage.append({"datum": tag.isoformat(), "heute": k == 0, "tmax": z("tmax"), "tmin": z("tmin"), "rr": z("rr"),
                         "pop": z("pop"), "sd": z("sd"), "fx": z("fx"), "symbol": sym, "text": text,
                         "erstellt": r.get("erstellt")})
        orte.append({"id": sid, "name": name, "tage": tage})
    return {"stand": jetzt.strftime("%Y-%m-%d %H:%M UTC"), "orte": orte}


# ---------------------------------------------------------------- Vorhersagekarte (72 h in 12-h-Schritten)
_RR_MIX = {}


def art_aus_ww(c):
    """Niederschlagsart aus dem Wetterschlüssel (WMO 4677, ICON-D2 WW und MOSMIX ww): s Schnee, m Schneeregen,
    f gefrierender Regen/Sprühregen, r Regen (auch Schauer und Gewitter), None ohne Niederschlag."""
    if c is None:
        return None
    c = int(c)
    if c in (56, 57, 66, 67):
        return "f"
    if c in (68, 69, 83, 84):
        return "m"
    if 70 <= c <= 79 or c in (85, 86, 87, 88):
        return "s"
    if 50 <= c <= 67 or 80 <= c <= 82 or 91 <= c <= 99:
        return "r"
    return None


def stundenmix(zuordnung):
    """Stündlicher Ablauf je Klimastation {größe: {sid: {"JJJJ-MM-TTTHH": wert}}} als Mittel der verfügbaren
    Quellen: neuester MOSMIX-Lauf, AROME und ALADIN (sammle_arome, Abruf höchstens 36 h alt) und der neueste
    ICON-D2-Lauf (sammle_icon, höchstens 24 h alt). Johnny 19.12.: Wetterablauf aus den Lokalmodellen.
    rr Niederschlag (mm), fx Böe, ff Wind (m/s), sd Sonne (min), td Taupunkt (°C) als Mittel; dd ICON-D2-Richtung
    (für das Vektormittel), art Niederschlagsart (ICON-D2 WW, sonst MOSMIX ww). Die Lauge-Werte bleiben, nur ihre
    Verteilung auf die Stunden kommt hieraus. Stundenwert = vorangehende Stunde."""
    schluessel = (id(zuordnung), len(zuordnung))
    if _RR_MIX.get("schluessel") == schluessel:
        return _RR_MIX["mix"]
    # sp: Taupunktdifferenz T − Td je Modell (2.1.2027): der Taupunkt der Kurve wird daraus an der Lauge-Temperatur
    # gebildet, damit Höhen- und Temperaturfehler der Modelle wegfallen und Td nie über T liegt
    GR = ("rr", "fx", "ff", "sd", "td", "sp")
    quellen = {}   # name -> {größe: {sid: {stunde: wert}}}
    art_mos = {}
    pfad = mosmix_fuer_karte()
    if pfad:
        rueck = {}
        for sid, mid in zuordnung.items():
            rueck.setdefault(mid, []).append(sid)
        spalten = {"rr": ("RR1c", 1, 0), "fx": ("FX1", 1, 0), "ff": ("FF", 1, 0), "sd": ("SunD1", 1 / 60, 0),
                   "td": ("Td", 1, -273.15), "tt": ("TTT", 1, -273.15)}
        mos = {g: {} for g in GR + ("tt",)}

        def zahl(x):
            try:
                return float(x) if x not in (None, "") else None
            except ValueError:
                return None
        with gzip.open(pfad, "rt", encoding="utf-8") as f:
            for r in csv.DictReader(f, delimiter=";"):
                if r["station"] not in rueck:
                    continue
                t = r["zeit"][:13]
                for g, (sp, fak, add) in spalten.items():
                    v = zahl(r.get(sp))
                    if v is not None:
                        for sid in rueck[r["station"]]:
                            mos[g].setdefault(sid, {})[t] = v * fak + add
                a = art_aus_ww(zahl(r.get("ww")))
                if a:
                    for sid in rueck[r["station"]]:
                        art_mos.setdefault(sid, {})[t] = a
        tt = mos.pop("tt")
        mos["sp"] = {sid: {t: max(0.0, tt[sid][t] - v) for t, v in r.items() if t in tt.get(sid, {})}
                     for sid, r in mos["td"].items()}
        quellen["MOSMIX"] = mos
    jetzt = datetime.now(timezone.utc).replace(tzinfo=None)
    lokal = DATEN / "stunden" / "lokal_rr" / "prognose.json.gz"
    if lokal.exists():
        try:
            with gzip.open(lokal, "rt", encoding="utf-8") as f:
                d = json.load(f)
            if jetzt - datetime.strptime(d.get("abruf", "2000-01-01T00:00Z"), "%Y-%m-%dT%H:%MZ") < timedelta(hours=36):
                for m in ("AROME", "ALADIN"):
                    q = d.get(m) or {}
                    if q and "rr" not in q:       # erste Fassung: nur Niederschlag {sid: {stunde: mm}}
                        q = {"rr": q}
                    if q:
                        quellen[m] = {g: ({sid: {t: v / 60 for t, v in r.items()} for sid, r in x.items()}
                                          if g == "sd" else x) for g, x in q.items()}
        except Exception as e:  # noqa
            print("Lokalmodelle stündlich nicht lesbar:", e)
    dd_icon, art_icon = {}, {}
    icon = DATEN / "stunden" / "icon_rr" / "prognose.json.gz"
    if icon.exists():
        try:
            with gzip.open(icon, "rt", encoding="utf-8") as f:
                d = json.load(f)
            if jetzt - datetime.strptime(d["lauf"], "%Y-%m-%dT%H") < timedelta(hours=24):
                zt = d["zeiten"]
                quellen["ICON-D2"] = {g: {sid: {t: v for t, v in zip(zt, r) if v is not None}
                                          for sid, r in d[g].items()} for g in GR if g in d}
                if "t" in d and "td" in d:   # T_2M erst seit 2.1.2027 in der Datei
                    quellen["ICON-D2"]["sp"] = {
                        sid: {t: max(0.0, a - b) for t, a, b in zip(zt, r, d["td"].get(sid) or []) if a is not None and b is not None}
                        for sid, r in d["t"].items()}
                dd_icon = {sid: {t: v for t, v in zip(zt, r) if v is not None} for sid, r in (d.get("dd") or {}).items()}
                # Art auch für trockene Stunden merken (None), damit ICON-D2 dort Vorrang vor MOSMIX hat
                art_icon = {sid: {t: art_aus_ww(v) for t, v in zip(zt, r)} for sid, r in (d.get("ww") or {}).items()}
        except Exception as e:  # noqa
            print("ICON-D2 stündlich nicht lesbar:", e)
    mix = {g: {} for g in GR}
    for name, q in quellen.items():
        for g in GR:
            for sid, reihe in (q.get(g) or {}).items():
                if sid not in zuordnung:
                    continue
                ziel = mix[g].setdefault(sid, {})
                for t, v in reihe.items():
                    ziel.setdefault(t, []).append(v)
    out = {g: {sid: {t: sum(vs) / len(vs) for t, vs in r.items()} for sid, r in x.items()} for g, x in mix.items()}
    out["dd"] = dd_icon
    out["art"] = {sid: {**art_mos.get(sid, {}), **art_icon.get(sid, {})} for sid in set(art_mos) | set(art_icon)}
    _RR_MIX.clear()
    _RR_MIX.update({"schluessel": schluessel, "mix": out, "quellen": sorted(quellen),
                    "quellen_je": {g: sorted(n for n, q in quellen.items() if q.get(g)) for g in GR}})
    print("Stundenablauf aus:", {g: v for g, v in _RR_MIX["quellen_je"].items()})
    return out


def lade_schichtung():
    """Temperatur in 850/925 hPa je Gitterpunkt und Stunde (sammle_schichtung, höchstens 30 h alt) oder None."""
    pfad = DATEN / "stunden" / "schichtung.json"
    if not pfad.exists():
        return None
    try:
        d = json.loads(pfad.read_text(encoding="utf-8"))
        if datetime.now(timezone.utc).replace(tzinfo=None) - datetime.strptime(d["erstellt"], "%Y-%m-%dT%H:%MZ") \
                > timedelta(hours=30):
            return None
        d["index"] = {t: k for k, t in enumerate(d["zeiten"])}
        return d
    except Exception as e:  # noqa
        print("Schichtung nicht lesbar:", e)
        return None


SCHICHT_850_BIS = 1100   # m Stationshöhe, bis zu der 850 hPa als Schicht über dem Boden zählt
SCHICHT_925_BIS = 400


def niederschlagsart(t, td, t850, t925, modell):
    """Niederschlagsart einer Stunde (Johnny 19.12.): Lauge-Temperatur und Taupunkt (Feuchttemperatur) am Boden,
    Temperatur in 850/925 hPa (warme Schicht -> gefrierender Regen), die Art der Modelle (ICON-D2 WW, MOSMIX ww)
    nur als Hinweis im Übergangsbereich. -> s Schnee, m Schneeregen, f gefrierender Regen, r Regen, None unbekannt."""
    if t is None:
        return modell
    # Feuchttemperatur grob nach der Drittel-Regel: Tw ≈ T − (T − Td)/3 (verdunstende Flocken kühlen)
    tw = t - (t - td) / 3 if td is not None and td <= t else t
    warm = max([x for x in (t850, t925) if x is not None], default=None)
    if t <= 0.5:
        if warm is not None and warm >= 1.0:
            return "f"                       # warme Schicht schmilzt den Schnee, Regen gefriert am Boden
        if warm is not None and warm > 0:
            return "m"                       # schwache warme Schicht: teils angeschmolzen
        if warm is None and modell == "f":
            return "f"
    if t >= 4 or tw >= 2.0:
        return "r"
    if tw <= 0.5 and (warm is None or warm <= 0.5):
        return "s"
    if warm is not None and warm > 2.0 and t > 0.5:
        return "r"                           # Schnee schmilzt oben vollständig, am Boden kein Frost
    if modell in ("s", "m", "r"):
        return modell
    return "m"


def rr_stundenmix(zuordnung):
    return stundenmix(zuordnung)["rr"]


def mosmix_rr_anteile(zuordnung):
    """Niederschlag je Klimastation und 6-h-Fenster {(sid, ende_iso): mm}, Fenster enden um 00, 06, 12 und
    18 UTC. Seit 19.12. aus dem Stundenmix (rr_stundenmix: MOSMIX, AROME, ALADIN, ICON-D2), vorher nur MOSMIX."""
    out = {}
    for sid, reihe in rr_stundenmix(zuordnung).items():
        for tt, v in reihe.items():
            t = datetime.strptime(tt, "%Y-%m-%dT%H")
            # Stundenwert gilt für die vorangehende Stunde: (t-1h, t] -> Fenster mit Ende 00/06/12/18 UTC
            ende = t + timedelta(hours=(6 - t.hour % 6) % 6)
            k = (sid, ende.strftime("%Y-%m-%dT%H"))
            out[k] = out.get(k, 0.0) + v
    return out


def prognose_karte(cdc, zuordnung, jetzt=None):
    """Lauge-MOS-Werte aller Stationen für die nächsten 72 Stunden in 12-h-Schritten:
    Tag (06–18 UTC: Tmax, Sonne, Böe, Wind, Niederschlag 12 h, Wahrscheinlichkeit) und
    Nacht (18–06 UTC: Tmin, Niederschlag 12 h). Die Niederschlagssumme des Tages (00–00 UTC, bis
    20.12.2026 06–06 UTC) wird nach dem Verlauf im neuesten MOSMIX-Lauf auf die 12-h-Fenster
    aufgeteilt (ohne MOSMIX gleichmäßig)."""
    import verifiziere as vf
    jetzt = jetzt or datetime.now(timezone.utc)
    heute = jetzt.date()
    ablagen = {L: lade_prognose(L, heute) for L in (1, 2, 3)}
    anteile = mosmix_rr_anteile(zuordnung)
    ids = sorted({sid for ab in ablagen.values() for (sid, d) in ab if sid in cdc and d >= (heute - timedelta(days=1)).isoformat()})
    # 7. Feld: zugeordnete MOSMIX-Kennung (fünfstellig = Hauptstation mit WMO-Nummer, auf der Karte bevorzugt beschriftet)
    stationen = [[sid, cdc[sid]["name"], cdc[sid]["land"], round(cdc[sid]["lat"], 4), round(cdc[sid]["lon"], 4),
                  cdc[sid]["hoehe"], zuordnung.get(sid, "")] for sid in ids]

    def zeile(tag):
        k = (tag - heute).days
        L = min(max(k, 1), 3)
        return lambda sid: ablagen[L].get((sid, tag.isoformat())), L

    def zahl(r, k, nachkomma=1):
        try:
            return round(float(r[k]), nachkomma) if r and r.get(k) not in (None, "") else None
        except ValueError:
            return None

    def sechs(mid, tag):
        """Anteile der 6-h-Fenster 00–06, 06–12, 12–18, 18–24 UTC am Tag (gleich, wenn unbekannt).
        mid ist seit 19.12. die Klimastation (Stundenmix aus MOSMIX und Lokalmodellen)."""
        x = [anteile.get((mid, (datetime(tag.year, tag.month, tag.day) + timedelta(hours=h)).strftime("%Y-%m-%dT%H")))
             for h in (6, 12, 18, 24)]
        if any(v is None for v in x) or sum(x) <= 0:
            return [0.25] * 4
        return [v / sum(x) for v in x]

    def rr_teil(sid, r, tag, teil, r_folge=None):
        """teil 0: 06–18 UTC am Tag, 1: 18–06 UTC in der Nacht danach.
        Ab dem Stichtag ist rr die Summe 00–00 UTC: die Nacht nimmt 18–24 UTC vom Tag und
        00–06 UTC vom Folgetag (r_folge). Davor ist rr 06–06 UTC und reicht für beide Teile."""
        rr = zahl(r, "rr", 2)
        if rr is None:
            return None
        mid = sid   # Anteile je Klimastation (rr_stundenmix)
        if tag >= vf.RR_STICHTAG:
            q = sechs(mid, tag)
            if teil == 0:
                return round(rr * (q[1] + q[2]), 1)
            rf = zahl(r_folge, "rr", 2)
            if rf is None:
                return None
            return round(rr * q[3] + rf * sechs(mid, tag + timedelta(days=1))[0], 1)
        a = sum(anteile.get((mid, f"{tag.isoformat()}T{h}"), math.nan) for h in ("12", "18"))
        b = sum(anteile.get((mid, f"{(tag + timedelta(days=1)).isoformat()}T{h}"), math.nan) for h in ("00", "06"))
        if math.isnan(a) or math.isnan(b) or a + b <= 0:
            anteil = 0.5
        else:
            anteil = a / (a + b)
        return round(rr * (anteil if teil == 0 else 1 - anteil), 1)

    def ohne(r):
        """Zeile ohne Johnnys Hinweise und Eingriffe (reines Lauge-MOS); unverändert, wenn nichts angepasst war."""
        if not r or not any(r.get(f"ohne_hinweis_{g}") not in (None, "") for g in GROESSEN):
            return r
        return {**r, **{g: r[f"ohne_hinweis_{g}"] for g in GROESSEN if r.get(f"ohne_hinweis_{g}") not in (None, "")}}

    def nacht(hole, hole_v, vortag, hole_p=None):
        werte = {"tmin": [], "rr": [], "ut": [], "pop": []}
        for sid in ids:
            r = hole(sid)
            werte["tmin"].append(zahl(r, "tmin"))
            werte["ut"].append(zahl(r, "streu_tmin"))
            rv = hole_v(sid) if vortag >= heute else None
            werte["rr"].append(rr_teil(sid, rv, vortag, 1, r) if rv else None)
            # vorläufig der 24-h-Wert des Vortags, auf_12_stunden teilt ihn auf
            p = zahl(hole_p(sid), "pop", 3) if hole_p else None
            werte["pop"].append(None if p is None else round(p * 100))
        if all(v is None for v in werte["pop"]):
            werte.pop("pop")
        return werte

    def tagwerte(hole, tag):
        werte = {g: [] for g in ("tmax", "rr", "pop", "sd", "fx", "ff", "ut")}
        for sid in ids:
            r = hole(sid)
            werte["tmax"].append(zahl(r, "tmax"))
            werte["ut"].append(zahl(r, "streu_tmax"))
            werte["rr"].append(rr_teil(sid, r, tag, 0) if r else None)
            p = zahl(r, "pop", 3)
            werte["pop"].append(None if p is None else round(p * 100))
            werte["sd"].append(zahl(r, "sd"))
            werte["fx"].append(zahl(r, "fx"))
            werte["ff"].append(zahl(r, "ff"))
        return werte

    def rein(h):
        return lambda sid: ohne(h(sid))

    def wolken(hole, zeit):
        """Modellmittel der tiefen und mittelhohen/hohen Wolken (%) für den Regler der Eingriffskarte."""
        w = {k: [zahl(hole(sid), f"w_{k}_{zeit}", 0) for sid in ids] for k in ("nl", "nmh")}
        return {"wolken": w} if any(x is not None for v_ in w.values() for x in v_) else {}

    def mit_ohne(werte, werte_ohne):
        """Reines Lauge-MOS nur dort mitgeben, wo es von Lauge-MOS⁺ abweicht (Umschalter auf der Seite)."""
        o = {g: w for g, w in werte_ohne.items() if g != "ut" and w != werte.get(g)}
        return {"ohne": o} if o else {}

    # Eingriffe für den laufenden Tag: nur Anzeige (Lauge-MOS⁺), die Wertung bleibt bei der festen Prognose
    try:
        heute_eg = anzeige_eingriffe(heute, ids, cdc, zuordnung)
    except Exception as e:  # noqa
        print("Anzeige der heutigen Eingriffe nicht möglich:", e)
        heute_eg = {}

    def plus_heute(werte):
        neu = dict(werte)
        for g, x in heute_eg.items():
            if g in neu and (x != 0).any():
                neu[g] = [None if v is None else round(v + float(d), 1) for v, d in zip(neu[g], x)]
        return neu

    schritte = []
    ende_grenze = jetzt + timedelta(hours=72)
    for k in range(0, 4):
        tag = heute + timedelta(days=k)
        hole, L = zeile(tag)
        vortag = tag - timedelta(days=1)
        hole_v, _Lv = zeile(vortag) if vortag >= heute - timedelta(days=0) else (lambda sid: None, 1)
        # Nacht zum Tag: 18 UTC Vortag bis 06 UTC
        start = datetime(vortag.year, vortag.month, vortag.day, 18, tzinfo=timezone.utc)
        ende = start + timedelta(hours=12)
        if ende > jetzt and start < ende_grenze:
            hole_p = zeile(vortag)[0]
            werte = nacht(hole, hole_v, vortag, hole_p)
            schritte.append({"art": "nacht", "datum": tag.isoformat(), "start": start.strftime("%Y-%m-%dT%HZ"),
                             "ende": ende.strftime("%Y-%m-%dT%HZ"), "vorlauf": L, "werte": werte,
                             **mit_ohne(werte, nacht(rein(hole), rein(hole_v), vortag, rein(hole_p))), **wolken(hole, "nacht")})
        start = datetime(tag.year, tag.month, tag.day, 6, tzinfo=timezone.utc)
        ende = start + timedelta(hours=12)
        if ende > jetzt and start < ende_grenze:
            werte = tagwerte(hole, tag)
            rein_w = tagwerte(rein(hole), tag)
            if tag == heute and heute_eg:
                werte = plus_heute(werte)
            schritte.append({"art": "tag", "datum": tag.isoformat(), "start": start.strftime("%Y-%m-%dT%HZ"),
                             "ende": ende.strftime("%Y-%m-%dT%HZ"), "vorlauf": L, "werte": werte,
                             **({"nur_anzeige": True} if tag == heute and heute_eg else {}),
                             # Tagessumme 00–00 UTC (rein) für die Eingriffskarte, die 12-h-Werte sind aufgeteilt
                             **({"rr24": [zahl(ohne(hole(sid)), "rr") for sid in ids]} if tag >= vf.RR_STICHTAG else {}),
                             **mit_ohne(werte, rein_w), **wolken(hole, "tag")})
    for s_ in schritte:
        if all(v is None for v in s_["werte"].get("ut", [])):
            s_["werte"].pop("ut", None)
    # nur Schritte, für die es Werte gibt
    schritte = [s for s in schritte if any(v is not None for v in next(iter(s["werte"].values())))]
    stunden = stunden_mit_kurven(stationen, schritte, zuordnung, ids, cdc)
    try:
        auf_12_stunden(schritte, stunden)
    except Exception as e:  # noqa
        print("Böe/Wind/Wahrscheinlichkeit je 12 h nicht möglich:", e)
    return {"stand": jetzt.strftime("%Y-%m-%d %H:%M UTC"), "stationen": stationen, "schritte": schritte,
            "stunden": stunden}


def auf_12_stunden(schritte, stunden):
    """Johnny (14.12.): Böe, Wind und Niederschlagswahrscheinlichkeit je 12 h statt je Tag; Sonne bleibt Tagessumme.
    Böe = stärkste, Wind = mittlere Stunde des an den Lauge-Tageswert angepassten Stundenverlaufs im Fenster.
    Wahrscheinlichkeit: der 24-h-Wert des Tages wird nach dem Regenverlauf auf Tag und Nacht aufgeteilt,
    sodass 1 − (1 − p_Tag)(1 − p_Nacht) = p_24 bleibt. Die 24-h-Werte bleiben für die Eingriffskarte in tag24."""
    n_st = len(next(iter(schritte[0]["werte"].values()))) if schritte else 0
    leer = [None] * n_st
    t0 = datetime.strptime(stunden["start"], "%Y-%m-%dT%H") if stunden else None

    def fenster(s):
        if not t0:
            return []
        a = datetime.strptime(s["start"][:13], "%Y-%m-%dT%H")
        return [j for j in range(stunden["n"]) if a < t0 + timedelta(hours=j) <= a + timedelta(hours=12)]

    def reihe(k, i, jj):
        r = (stunden.get(k) or [])[i] if stunden and i < len(stunden.get(k) or []) else None
        return [r[j] for j in jj if r and r[j] is not None]

    def nass(i, jj):   # Gewicht des Fensters: Stunden mit Niederschlag, geglättet
        return sum(1 for v in reihe("rr", i, jj) if v >= 0.1) + 0.5

    tag_von = {s["datum"]: s for s in schritte if s["art"] == "tag"}
    # 24-h-Werte sichern (rein, für die Eingriffskarte)
    for s in tag_von.values():
        rein = {**s["werte"], **s.get("ohne", {})}
        s["tag24"] = {g: list(rein[g]) for g in ("fx", "ff", "pop") if g in rein}
        s["_plus24"] = {g: list(s["werte"][g]) for g in ("fx", "ff", "pop") if g in s["werte"]}
        s["_rein24"] = {g: list(rein[g]) for g in ("fx", "ff", "pop") if g in rein}

    for s in schritte:
        jj = fenster(s)
        tag = s["datum"] if s["art"] == "tag" else (_tag(s["datum"]) - timedelta(days=1)).isoformat()
        quelle = tag_von.get(s["datum"]) or tag_von.get(tag)  # Wind/Böe: Tag selbst, nachts der folgende Tag
        neu, ohne = {}, {}
        # Böe und Wind aus dem Stundenverlauf
        for g, f in (("fx", max), ("ff", lambda x: sum(x) / len(x))):
            if not quelle or g not in quelle["_plus24"]:
                continue
            p24, r24 = quelle["_plus24"][g], quelle["_rein24"][g]
            w, wo = [], []
            for i in range(n_st):
                x = reihe(g, i, jj)
                v = round(f(x), 1) if len(x) >= 6 else (p24[i] if s["art"] == "tag" else None)
                w.append(v)
                wo.append(None if v is None or r24[i] is None or not p24[i] else round(v * r24[i] / p24[i], 1))
            neu[g] = w
            if wo != w:
                ohne[g] = wo
        # Wahrscheinlichkeit
        if s["art"] == "tag":
            t24 = tag_von[s["datum"]]
            pp, pr = t24["_plus24"].get("pop"), t24["_rein24"].get("pop")
            gegen = next((x for x in schritte if x["art"] == "nacht"
                          and x["datum"] == (_tag(s["datum"]) + timedelta(days=1)).isoformat()), None)
        else:
            t24 = tag_von.get(tag)
            if t24:
                pp, pr = t24["_plus24"].get("pop"), t24["_rein24"].get("pop")
            else:   # Nacht zu heute: 24-h-Wert von gestern steht vorläufig im Schritt
                pp = s["werte"].get("pop")
                pr = {**s["werte"], **s.get("ohne", {})}.get("pop")
            gegen = t24
        if pp is not None:
            jg = fenster(gegen) if gegen else []
            w, wo = [], []
            for i in range(n_st):
                a, b = nass(i, jj), (nass(i, jg) if jg else None)
                anteil = a / (a + b) if b else 0.5
                def teil(p):
                    return None if p is None else round(100 * (1 - (1 - min(p, 99.9) / 100) ** anteil))
                w.append(teil(pp[i]))
                wo.append(teil(pr[i]) if pr else teil(pp[i]))
            neu["pop"] = w
            if wo != w:
                ohne["pop"] = wo
        if s["art"] == "tag":
            s["werte"].update(neu)
        else:
            # nachts hinter Niederschlag einreihen
            s["werte"].update({g: neu[g] for g in ("pop", "fx", "ff") if g in neu})
        if ohne:
            s.setdefault("ohne", {}).update(ohne)
        for g in ("fx", "ff", "pop"):
            if s.get("ohne", {}).get(g) == s["werte"].get(g):
                s["ohne"].pop(g, None)
        if "ohne" in s and not s["ohne"]:
            s.pop("ohne")
    for s in tag_von.values():
        s.pop("_plus24", None)
        s.pop("_rein24", None)


def stunden_mit_kurven(stationen, schritte, zuordnung, ids, cdc):
    """Stundenverlauf für die Karte. Bei Johnnys Temperaturkurven (Eingriff "kurve") wird der Verlauf an den
    Werten ohne Kurve verankert und dann Stunde für Stunde um seine gezogene Verschiebung geändert,
    sodass er genau die gezogene Kurve zeigt (statt nur über Tmax/Tmin)."""
    try:
        kurven = [e for e in lies_eingriffe() if e["art"] == "kurve"]
    except Exception:  # noqa
        kurven = []
    if not kurven:
        return prognose_stunden(stationen, schritte, zuordnung)
    anker = [{**st, "werte": {**st["werte"], **{g: list(st["werte"][g]) for g in ("tmax", "tmin") if g in st["werte"]}}}
             for st in schritte]
    zusatz = {}   # Stationsindex -> {Stunde (datetime UTC): K}
    for e in kurven:
        sel = [i for i, c in enumerate(ids) if im_polygon(cdc[c]["lat"], cdc[c]["lon"], e["polygon"])
               and e["hoehe_min"] <= (cdc[c].get("hoehe") or 0) <= e["hoehe_max"]]
        if not sel:
            continue
        for k, d in enumerate(e["kurve"]["delta"]):
            if d:
                h = e["kurve"]["start"] + timedelta(hours=k)
                for i in sel:
                    zusatz.setdefault(i, {})[h] = zusatz.get(i, {}).get(h, 0.0) + d
        for st in anker:
            tag = _tag(st["datum"])
            g = "tmax" if st["art"] == "tag" else "tmin"
            if not e["von"] <= tag <= e["bis"] or g not in st["werte"]:
                continue
            kv = kurven_verschiebung(e, tag, stunden_temperatur(zuordnung, ids, tag))
            if not kv:
                continue
            for i in sel:
                v = st["werte"][g][i]
                if v is not None:
                    st["werte"][g][i] = v - float(kv[g][i])
    out = prognose_stunden(stationen, anker, zuordnung)
    if not out or not zusatz:
        return out
    t0 = datetime.strptime(out["start"], "%Y-%m-%dT%H")
    for i, dz in zusatz.items():
        for k in ("t", "th", "td"):
            reihe = out[k][i] if k in out and i < len(out[k]) else None
            if not reihe:
                continue
            for j in range(len(reihe)):
                d = dz.get(t0 + timedelta(hours=j))
                if d and reihe[j] is not None:
                    reihe[j] = round(reihe[j] + d, 1)
    return out


def _verankert(T, schritte, si, stunden):
    """Stundenreihe so verschoben, dass ihr Höchst- (Tag-Schritt) und Tiefstwert (Nacht-Schritt) den Lauge-Werten
    der Schritte entsprechen; dazwischen wird die Verschiebung linear übergeblendet."""
    anker = []
    for s in schritte:
        a = datetime.strptime(s["start"][:13], "%Y-%m-%dT%H")
        w = (s["werte"].get("tmax" if s["art"] == "tag" else "tmin") or [])
        w = w[si] if si < len(w) else None
        ii = [i for i, h in enumerate(stunden) if a - timedelta(hours=1) < h <= a + timedelta(hours=12) and T[i] is not None]
        if w is None or not ii:
            continue
        i0 = (max if s["art"] == "tag" else min)(ii, key=lambda i: T[i])
        anker.append((i0, w - T[i0]))
    anker.sort()
    T2 = []
    for i, v in enumerate(T):
        if v is None or not anker:
            T2.append(v)
            continue
        if i <= anker[0][0]:
            d = anker[0][1]
        elif i >= anker[-1][0]:
            d = anker[-1][1]
        else:
            for (i1, d1), (i2, d2) in zip(anker, anker[1:]):
                if i1 <= i <= i2:
                    d = d1 + (d2 - d1) * (i - i1) / max(i2 - i1, 1)
                    break
        T2.append(v + d)
    return T2


def prognose_stunden(stationen, schritte, zuordnung):
    """Stundenverlauf je Station: Kurve des neuesten DWD-MOSMIX-Laufs, an die Lauge-MOS-Werte angepasst.
    Temperatur: verschoben, sodass Höchst- (06–18 UTC) und Tiefstwert (18–06 UTC) den Lauge-Werten
    entsprechen (dazwischen linear). Niederschlag je 12 h, Sonne und Wind je Tag auf die Lauge-Summen bzw.
    -Mittel skaliert, Böen so, dass das Tagesmaximum passt. Zusätzlich die unveränderte MOSMIX-Temperatur."""
    pfad = mosmix_fuer_karte()
    if not pfad or not schritte:
        return {}
    gesucht = {zuordnung.get(st[0]) for st in stationen} - {None}
    roh = {}
    with gzip.open(pfad, "rt", encoding="utf-8") as f:
        for r in csv.DictReader(f, delimiter=";"):
            if r["station"] in gesucht:
                roh.setdefault(r["station"], {})[r["zeit"][:13]] = r
    start = datetime.strptime(schritte[0]["start"][:13], "%Y-%m-%dT%H")
    ende = datetime.strptime(schritte[-1]["ende"][:13], "%Y-%m-%dT%H")
    stunden = []
    t = start + timedelta(hours=1)
    while t <= ende:
        stunden.append(t)
        t += timedelta(hours=1)
    n = len(stunden)

    def z(x, f=float):
        try:
            return f(x) if x not in (None, "") else None
        except ValueError:
            return None

    aus = {k: [] for k in ("t", "tm", "rr", "ff", "fx", "sd", "dd", "dd6", "td", "art", "_sp")}
    mix = stundenmix(zuordnung)
    schicht = lade_schichtung()
    richtung = None
    rp = sorted((AKTUELL / "eingang").glob("richtung_*.json.gz"))
    if rp:
        try:
            with gzip.open(rp[-1], "rt", encoding="utf-8") as f:
                richtung = json.load(f)
        except Exception as e:  # noqa
            print("Windrichtung: Datei nicht lesbar:", e)
    b0 = start.replace(hour=start.hour // 6 * 6)
    bloecke = []
    while b0 < ende:
        bloecke.append(b0)
        b0 += timedelta(hours=6)
    for si, st in enumerate(stationen):
        r = roh.get(zuordnung.get(st[0]), {})
        zeile = [r.get(h.strftime("%Y-%m-%dT%H"), {}) for h in stunden]
        T = [None if z(x.get("TTT")) is None else z(x.get("TTT")) - 273.15 for x in zeile]
        RR = [z(x.get("RR1c")) for x in zeile]
        FF = [z(x.get("FF")) for x in zeile]
        FX = [z(x.get("FX1")) for x in zeile]
        SD = [None if z(x.get("SunD1")) is None else z(x.get("SunD1")) / 60 for x in zeile]
        DD = [z(x.get("DD")) for x in zeile]
        TD = [None if z(x.get("Td")) is None else z(x.get("Td")) - 273.15 for x in zeile]
        # Johnny 19.12.: Ablauf aus dem Mittel von MOSMIX, AROME, ALADIN und ICON-D2 (wo vorhanden)
        hk = [h.strftime("%Y-%m-%dT%H") for h in stunden]

        def gemischt(g, roh):
            m = mix[g].get(st[0]) or {}
            return [m.get(k, v) for k, v in zip(hk, roh)]
        SP = [None if t_ is None or d_ is None else max(0.0, t_ - d_) for t_, d_ in zip(T, TD)]
        RR, FF, FX, SD, TD, SP = (gemischt("rr", RR), gemischt("ff", FF), gemischt("fx", FX), gemischt("sd", SD),
                                  gemischt("td", TD), gemischt("sp", SP))
        DDi = [(mix["dd"].get(st[0]) or {}).get(k) for k in hk]
        ART_M = [(mix["art"].get(st[0]) or {}).get(k) for k in hk]
        if all(v is None for v in T):
            for k in aus:
                aus[k].append(None)
            continue
        idx = {h: i for i, h in enumerate(stunden)}

        def fenster(a, b):  # Stunden mit Ende in (a, b]
            return [idx[h] for h in stunden if a < h <= b]

        # Temperatur: Anker an Extremstunden
        T2 = _verankert(T, schritte, si, stunden)
        # Taupunkt (2.1.2027): Lauge-Temperatur minus Taupunktdifferenz der Modelle; ohne Differenz höchstens T
        TD = [(t2 - sp if sp is not None else min(td, t2)) if t2 is not None and (sp is not None or td is not None)
              else td for t2, td, sp in zip(T2, TD, SP)]
        # Niederschlag je 12-h-Schritt
        RR2 = list(RR)
        for s in schritte:
            a = datetime.strptime(s["start"][:13], "%Y-%m-%dT%H")
            w = s["werte"].get("rr", [None] * len(stationen))[si]
            ii = [i for i in fenster(a, a + timedelta(hours=12)) if RR[i] is not None]
            if w is None:
                continue
            if not ii:  # MOSMIX ohne Stundenwerte: Lauge-Menge gleichmäßig verteilen
                ii = fenster(a, a + timedelta(hours=12))
                for i in ii:
                    RR2[i] = w / len(ii)
                continue
            summe = sum(RR[i] for i in ii)
            for i in ii:
                RR2[i] = RR[i] * w / summe if summe > 0 else w / len(ii)
        # Sonne, Wind, Böe je Tag (Werte stehen im Tag-Schritt, gelten 00–24 UTC)
        SD2, FF2, FX2 = list(SD), list(FF), list(FX)
        for s in schritte:
            if s["art"] != "tag":
                continue
            tag0 = datetime.strptime(s["datum"], "%Y-%m-%d")
            ii = fenster(tag0, tag0 + timedelta(days=1))
            for werte, neu, k, art in ((SD, SD2, "sd", "summe"), (FF, FF2, "ff", "mittel"), (FX, FX2, "fx", "max")):
                w = s["werte"].get(k, [None] * len(stationen))[si]
                jj = [i for i in ii if werte[i] is not None]
                if w is None or not jj:
                    continue
                if art == "summe":
                    basis = sum(werte[i] for i in jj)
                    ziel = w * 60
                elif art == "mittel":
                    basis = sum(werte[i] for i in jj) / len(jj)
                    ziel = w
                else:
                    basis = max(werte[i] for i in jj)
                    ziel = w
                for i in jj:
                    neu[i] = werte[i] * ziel / basis if basis > 0 else werte[i]
                    if k == "sd":
                        neu[i] = min(neu[i], 60.0)
        rund = lambda xs: [None if v is None else round(v, 1) for v in xs]  # noqa: E731
        aus["t"].append(rund(T2))
        aus["tm"].append(rund(T))
        aus["rr"].append(rund(RR2))
        aus["ff"].append(rund(FF2))
        aus["fx"].append(rund(FX2))
        aus["sd"].append([None if v is None else round(v) for v in SD2])
        aus["td"].append(rund(TD))
        aus["_sp"].append(SP)
        # Niederschlagsart je Stunde mit Niederschlag: Lauge-Temperatur, Taupunkt, 850/925 hPa, Modellart als Hinweis
        gp = None
        if schicht:
            gp = min(range(len(schicht["gitter"])),
                     key=lambda k: (schicht["gitter"][k][0] - st[3]) ** 2 + ((schicht["gitter"][k][1] - st[4]) * 0.65) ** 2)

        def hoehe(feld, k):
            j = schicht["index"].get(k) if schicht else None
            reihe = schicht[feld][gp] if schicht and gp is not None else None
            return reihe[j] if reihe and j is not None and j < len(reihe) else None
        # Warme Schicht nur aus Druckflächen deutlich über der Station (2.1.2027): 925 hPa (~750 m) nur unter 400 m,
        # 850 hPa (~1.450 m) nur unter 1.100 m Stationshöhe; sonst lagen die Flächen unter oder auf Höhe der Station
        h_st = st[5] if len(st) > 5 and st[5] is not None else 0
        m850, m925 = h_st < SCHICHT_850_BIS, h_st < SCHICHT_925_BIS
        ART = [niederschlagsart(T2[j], TD[j], hoehe("t850", hk[j]) if m850 else None,
                                hoehe("t925", hk[j]) if m925 else None, ART_M[j])
               if (RR2[j] or 0) > 0 else None for j in range(n)]
        aus["art"].append("".join(a or "-" for a in ART) if any(ART) else None)
        # Windrichtung (Johnny 17.12.): Vektormittel aus MOSMIX und den Globalmodellen, noch ohne Lernen
        om_dd = (richtung.get("dd", {}).get(st[0]) or {}) if richtung else {}
        r0 = datetime.strptime(richtung["start"], "%Y-%m-%dT%H") if richtung else None
        def quellen(i):
            q = [DD[i], DDi[i]]
            if r0 is not None:
                k = int((stunden[i] - r0).total_seconds() // 3600)
                q += [reihe[k] for reihe in om_dd.values() if reihe and 0 <= k < len(reihe)]
            return q
        mittel = [richtung_mittel(quellen(i)) for i in range(n)]
        aus["dd"].append([m[0] if m else None for m in mittel])
        # 6-h-Blöcke 00–06, 06–12, 12–18, 18–24 UTC (Stunden mit Ende im Block), [Richtung, Einigkeit]
        bl = []
        for b0 in bloecke:
            ii = [i for i, h in enumerate(stunden) if b0 < h <= b0 + timedelta(hours=6)]
            m = richtung_mittel([v for i in ii for v in quellen(i)])
            bl.append([m[0], m[1]] if m else None)
        aus["dd6"].append(bl)
    # Lauge-MOS stündlich (eigenes Stundenmodell, falls schon gelernt)
    pfad_h = ZIEL / "stunden" / "aktuell.json"
    if pfad_h.exists():
        try:
            st_ = json.loads(pfad_h.read_text(encoding="utf-8"))
            th = []
            for st in stationen:
                reihe = [(st_.get(h.strftime("%Y-%m-%d"), {}).get(st[0]) or [None] * 24)[h.hour] for h in stunden]
                th.append(reihe if any(x is not None for x in reihe) else None)
            if any(x is not None for x in th):
                # Kurve auf die Kartenwerte verankern (Mischung, lauge_mos.MISCHUNG): Extrem je 12-h-Schritt = Kartenwert,
                # dazwischen linear, wie bei der MOSMIX-Kurve
                for si_, reihe in enumerate(th):
                    if reihe:
                        th[si_] = [None if x is None else round(x, 1) for x in _verankert(reihe, schritte, si_, stunden)]
                aus["th"] = th
                # Taupunkt an der angezeigten Kurve (Lauge stündlich) bilden, damit er nie darüber liegt
                for si_, reihe in enumerate(th):
                    if not reihe or not aus["td"][si_] or not aus["_sp"][si_]:
                        continue
                    sp_ = aus["_sp"][si_]
                    aus["td"][si_] = [td_ if h_ is None else round(h_ - sp_[j], 1) if sp_[j] is not None
                                      else (None if td_ is None else min(td_, h_)) for j, (td_, h_) in enumerate(zip(aus["td"][si_], reihe))]
        except Exception as e:  # noqa
            print("Lauge stündlich: aktuell.json nicht lesbar:", e)
    # Unsicherheitsband (Johnny 2.1.): halbe Breite des mittleren 80-%-Bereichs aus den Fehlern der Stundenkurve
    # der letzten 3 Wochen je Vorlauf und UTC-Stunde (lauge_stunden, info.json). Bei normalverteilten Fehlern
    # ist das 1,28·σ = 1,28·1,25·MAE ≈ 1,6·MAE.
    band = {}
    pfad_i = ZIEL / "stunden" / "info.json"
    if pfad_i.exists():
        try:
            pr = json.loads(pfad_i.read_text(encoding="utf-8")).get("pruefung", {})
            for L_, x in pr.items():
                mh = (x.get("Lauge-MOS") or {}).get("mae_h")
                if mh and all(v is not None for v in mh):
                    band[L_] = [round(1.6 * v, 2) for v in mh]
        except Exception as e:  # noqa
            print("Lauge stündlich: info.json nicht lesbar:", e)
    if band:
        aus["band"] = band
    aus.pop("_sp", None)
    return {"start": stunden[0].strftime("%Y-%m-%dT%H"), "n": n, "lauf": pfad.name[:-7],
            "dd6_start": bloecke[0].strftime("%Y-%m-%dT%H") if bloecke else None,
            "dd_quellen": ["MOSMIX"] + (["ICON-D2"] if mix["dd"] else [])
            + sorted({m for x in (richtung or {}).get("dd", {}).values() for m in x}),
            "rr_quellen": _RR_MIX.get("quellen_je", {}).get("rr", ["MOSMIX"]),
            "ablauf_quellen": _RR_MIX.get("quellen_je", {}), **aus}
