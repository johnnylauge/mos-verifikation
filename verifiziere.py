"""
Gleicht gesammelte MOSMIX-Läufe mit DWD-Messungen (Climate Data Center,
Tageswerte KL, "recent") ab und erzeugt
  - daten/verifikation.csv   (alle Paare Vorhersage/Messung)
  - karte.html               (interaktive Deutschlandkarte)

Die Messdaten haben beim DWD ein Archiv (ca. 500 Tage rückwirkend), deshalb
kann dieses Skript jederzeit neu laufen. Nur MOSMIX muss täglich gesammelt werden.

Nur Python-Standardbibliothek. Aufruf:  python verifiziere.py
"""
import csv
import gzip
import io
import json
import os
import math
import sys
import time
import zipfile
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

BASIS = Path(__file__).resolve().parent
DATEN = BASIS / "daten"
MOS_DIR = DATEN / "mosmix"
OBS_DIR = DATEN / "beobachtung"
KL_URL = "https://opendata.dwd.de/climate_environment/CDC/observations_germany/climate/daily/kl/recent/"

# Zuordnung CDC-Station <-> MOSMIX-Station über Koordinaten
MAX_ABSTAND_KM = 3.0
MAX_HOEHENDIFF_M = 100.0

# Vorlaufzeit: Lauf vom Tag D-1 verifiziert Tag D (Folgetag)
VORLAUF_TAGE = 1

# Größen: Schlüssel -> (Titel, Einheit, Klassenbreite für die Kartenfarben, Spalte in KL-Daten)
GROESSEN = {
    "tmax": ("Höchsttemperatur (Tageswert)", "°C", 1.0, "TXK"),
    "tmin": ("Tiefsttemperatur (Tageswert)", "°C", 1.0, "TNK"),
    # Messung im selben Fenster wie die Vorhersage (sammle_txtn.py, 10-Minuten-Extreme);
    # verglichen wird mit derselben Vorhersage wie bei tmax/tmin
    "tx12": ("Höchsttemperatur 06–18 UTC", "°C", 1.0, None),
    "tn12": ("Tiefsttemperatur 18–06 UTC", "°C", 1.0, None),
    "tmit": ("Tagesmitteltemperatur", "°C", 1.0, "TMK"),
    "rr":   ("Niederschlag (00–00 UTC, bis 20.12.2026 06–06 UTC)", "mm", 2.0, "RSK"),
    "fx":   ("Max. Windböe", "m/s", 2.0, "FX"),
    "ff":   ("Mittlere Windgeschwindigkeit", "m/s", 1.0, "FM"),
    "sd":   ("Sonnenscheindauer (DUETT)", "h", 1.0, "SDK"),
}


# Niederschlag: bis 20.12.2026 06–06 UTC (wie KL RSK), ab dem 21.12. 00–00 UTC (Johnny, 17.12.).
# Der Stichtag liegt hinter den schon gespeicherten Tageswerten mit 72 h Vorlauf (Open-Meteo, Lauge-MOS),
# damit Vorhersage und Messung immer dasselbe Fenster haben.
RR_STICHTAG = date(2026, 12, 21)


def rr_stunden(tag):
    """Stunden (relativ zu 00 UTC des Tages, Wert gilt für die Stunde davor) der Niederschlagssumme."""
    return (1, 24) if tag >= RR_STICHTAG else (7, 30)


VORHERSAGE = None  # Lauge-MOS-Vorhersagekarte, von main() gefüllt

def hole(url, versuche=3):
    for i in range(versuche):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "mos-verifikation/1.0"})
            with urllib.request.urlopen(req, timeout=120) as r:
                return r.read()
        except Exception as e:  # noqa
            if getattr(e, "code", None) == 404:
                return None
            if i == versuche - 1:
                raise
            time.sleep(5)


# ---------------------------------------------------------------- Stationen
def lade_mosmix_stationen():
    with open(DATEN / "mosmix_stationen.csv", encoding="utf-8") as f:
        return {r["station"]: r for r in csv.DictReader(f, delimiter=";")}


def aktiv_grenze(text, tage):
    """Stichtag JJJJMMTT für "Station liefert noch" (bis_datum der DWD-Stationsliste ab diesem Tag).
    Normal: heute minus `tage`. Schreibt der DWD die Enddaten nicht fort (Feiertage 28.12.: nur noch 64 von
    ~470 Stationen), fällt sonst fast alles heraus: Bleiben dabei weniger als 80 % der Stationen, die in den
    letzten 60 Tagen noch geliefert haben, gilt heute minus 60 Tage."""
    from datetime import date as _d, timedelta as _td
    enden = [p[2] for z in text.splitlines()[2:] if len(p := z.split()) >= 9 and p[0].isdigit()]
    eng = (_d.today() - _td(days=tage)).strftime("%Y%m%d")
    weit = (_d.today() - _td(days=max(60, tage))).strftime("%Y%m%d")
    n_eng, n_weit = sum(e >= eng for e in enden), sum(e >= weit for e in enden)
    if n_weit and n_eng < 0.8 * n_weit:
        print(f"Stationsliste: nur {n_eng} von {n_weit} Stationen mit Enddatum ab {eng}, nehme ab {weit}")
        return weit
    return eng


def lade_cdc_stationen():
    roh = hole(KL_URL + "KL_Tageswerte_Beschreibung_Stationen.txt")
    try:
        text = roh.decode("utf-8")
    except UnicodeDecodeError:
        text = roh.decode("latin-1")
    # 28.12.: Über die Feiertage schrieb der DWD die Enddaten (bis_datum) nicht fort, mit "heute minus
    # 10 Tage" fielen fast alle Stationen heraus (siehe aktiv_grenze).
    grenze = aktiv_grenze(text, 10)
    st = {}
    for zeile in text.splitlines()[2:]:
        p = zeile.split()
        if len(p) < 9 or not p[0].isdigit():
            continue
        if p[2] < grenze:
            continue  # Station liefert nicht mehr
        st[p[0].zfill(5)] = {
            "id": p[0].zfill(5), "hoehe": float(p[3]), "lat": float(p[4]), "lon": float(p[5]),
            "name": " ".join(p[6:-2]), "land": p[-2],
        }
    return st


def abstand_km(a_lat, a_lon, b_lat, b_lon):
    r = 6371.0
    p1, p2 = math.radians(a_lat), math.radians(b_lat)
    dp, dl = p2 - p1, math.radians(b_lon - a_lon)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(h))


def ordne_zu(cdc, mos):
    paare = {}
    for c in cdc.values():
        best = None
        for m in mos.values():
            mlat, mlon = float(m["lat"]), float(m["lon"])
            if abs(mlat - c["lat"]) > 0.05 or abs(mlon - c["lon"]) > 0.08:
                continue
            d = abstand_km(c["lat"], c["lon"], mlat, mlon)
            dh = abs(float(m["hoehe"]) - c["hoehe"])
            if d <= MAX_ABSTAND_KM and dh <= MAX_HOEHENDIFF_M and (best is None or d < best[0]):
                best = (d, m["station"])
        if best:
            ms = best[1]
            if ms not in paare or best[0] < paare[ms][0]:
                paare[ms] = (best[0], c["id"])
    return {cid: ms for ms, (_, cid) in paare.items()}  # cdc_id -> mosmix_id


# ---------------------------------------------------------------- Messungen
def lade_beobachtung(cid):
    OBS_DIR.mkdir(parents=True, exist_ok=True)
    pfad = OBS_DIR / f"KL_{cid}.zip"
    if not pfad.exists() or time.time() - pfad.stat().st_mtime > 6 * 3600:
        roh = hole(KL_URL + f"tageswerte_KL_{cid}_akt.zip")
        if roh is None:
            return cid, {}
        pfad.write_bytes(roh)
    zf = zipfile.ZipFile(pfad)
    name = [n for n in zf.namelist() if n.startswith("produkt_klima_tag")][0]
    text = zf.read(name).decode("latin-1")
    werte = {}
    kopf = None
    for zeile in text.splitlines():
        teile = [t.strip() for t in zeile.split(";")]
        if kopf is None:
            kopf = teile
            continue
        if len(teile) < len(kopf):
            continue
        r = dict(zip(kopf, teile))
        tag = r["MESS_DATUM"]
        werte[tag] = {}
        for g, (_, _, _, spalte) in GROESSEN.items():
            v = r.get(spalte, "-999")
            try:
                v = float(v)
            except ValueError:
                continue
            if v > -998:
                werte[tag][g] = v
        # Schneehöhe (cm) für die Ausgangslage im Lauge-MOS, keine Verifikationsgröße
        try:
            sh = float(r.get("SHK_TAG", "-999"))
            if sh > -998:
                werte[tag]["schnee"] = sh
        except ValueError:
            pass
    return cid, werte


# ---------------------------------------------------------------- Vorhersage
def lade_lauf(pfad):
    daten = {}
    with gzip.open(pfad, "rt", encoding="utf-8") as f:
        for r in csv.DictReader(f, delimiter=";"):
            daten.setdefault(r["station"], {})[r["zeit"]] = r
    return daten


def zahl(r, e):
    if r is None:
        return None
    v = r.get(e, "")
    return float(v) if v not in ("", None) else None


def vorhersage_tag(reihe, tag):
    """Leitet die Tageswerte für Tag `tag` (date) aus den MOSMIX-Stundenwerten ab."""
    def t(d, h):
        return (datetime(d.year, d.month, d.day) + timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M")

    def serie(e, start_h, ende_h):  # Stunden relativ zu 00 UTC des Tages, inkl. Ende
        out = []
        for h in range(start_h, ende_h + 1):
            v = zahl(reihe.get(t(tag, h)), e)
            if v is None:
                return None
            out.append(v)
        return out

    erg = {}
    # Höchsttemperatur: TX um 18 UTC = Maximum 06–18 UTC
    v = zahl(reihe.get(t(tag, 18)), "TX")
    if v is None:
        s = serie("TTT", 6, 18)
        v = max(s) if s else None
    if v is not None:
        erg["tmax"] = v - 273.15
    # Tiefsttemperatur: TN um 06 UTC = Minimum 18 UTC Vortag – 06 UTC
    v = zahl(reihe.get(t(tag, 6)), "TN")
    if v is None:
        s = serie("TTT", -6, 6)
        v = min(s) if s else None
    if v is not None:
        erg["tmin"] = v - 273.15
    # Tagesmittel aus 24 Stundenwerten 01–24 UTC
    s = serie("TTT", 1, 24)
    if s:
        erg["tmit"] = sum(s) / len(s) - 273.15
    # Niederschlag 00–00 UTC (bis 20.12.2026: 06 UTC Tag bis 06 UTC Folgetag, wie RSK)
    a, b = rr_stunden(tag)
    v = zahl(reihe.get(t(tag, b)), "RRdc")
    if v is None:
        s = serie("RR1c", a, b)
        v = sum(s) if s else None
    if v is not None:
        erg["rr"] = v
    s = serie("FX1", 1, 24)
    if s:
        erg["fx"] = max(s)
    s = serie("FF", 1, 24)
    if s:
        erg["ff"] = sum(s) / len(s)
    s = serie("SunD1", 1, 24)
    if s:
        erg["sd"] = sum(s) / 3600.0
    wolken_tag(erg, serie, ("N", "Nl", "Nm", "Nh"))
    return erg


def wolken_tag(erg, serie, namen):
    """Bedeckungsgrad (%) für das Lauge-MOS (keine Zielgröße): gesamt, tief und mittelhoch/hoch
    (das Maximum aus mittel und hoch), je als Mittel der Nacht 19–06 UTC und des Tages 07–18 UTC."""
    gesamt, tief, mittel, hoch = namen
    for zeit, a, b in (("nacht", -5, 6), ("tag", 7, 18)):
        for k, e in (("n", gesamt), ("nl", tief)):
            s = serie(e, a, b)
            if s:
                erg[f"{k}_{zeit}"] = sum(s) / len(s)
        m, h = serie(mittel, a, b), serie(hoch, a, b)
        if m and h and len(m) == len(h):
            erg[f"nmh_{zeit}"] = sum(max(x, y) for x, y in zip(m, h)) / len(m)


# ---------------------------------------------------------------- ICON
def icon_tag(reihe, tag, hdiff):
    """Tageswerte aus ICON-Stundenwerten (gleiche Zeitfenster wie bei MOSMIX).
    hdiff = Modellhöhe minus Stationshöhe (m) für die Temperatur-Höhenkorrektur."""
    def t(h):
        return (datetime(tag.year, tag.month, tag.day) + timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M")

    def serie(e, a, b):
        # ICON-EU ab +78 h nur dreistündlich: Lücken sind erlaubt, solange alle 3-h-Termine da sind
        out = []
        for h in range(a, b + 1):
            v = zahl(reihe.get(t(h)), e)
            if v is None:
                if h % 3 == 0:
                    return None
                continue
            out.append(v)
        return out or None

    korr = 0.0065 * hdiff  # Standard-Temperaturgradient 0,65 K / 100 m
    erg = {}
    s = serie("TMAX_2M", 7, 18)
    if s:
        erg["tmax"] = max(s) - 273.15 + korr
    s = serie("TMIN_2M", -5, 6)
    if s:
        erg["tmin"] = min(s) - 273.15 + korr
    s = serie("T_2M", 1, 24)
    if s:
        erg["tmit"] = sum(s) / len(s) - 273.15 + korr
    a, b = rr_stunden(tag)
    a, b = zahl(reihe.get(t(a - 1)), "TOT_PREC"), zahl(reihe.get(t(b)), "TOT_PREC")
    if a is not None and b is not None:
        erg["rr"] = max(0.0, b - a)
    s = serie("VMAX_10M", 1, 24)
    if s:
        erg["fx"] = max(s)
    wolken_tag(erg, serie, ("CLCT", "CLCL", "CLCM", "CLCH"))
    return erg


def lade_icon_hoehen(modell):
    pfad = DATEN / modell / "punkte.csv"
    if not pfad.exists():
        return {}
    with open(pfad, encoding="utf-8") as f:
        return {r["station"]: float(r["hoehe_modell"]) - float(r["hoehe_station"])
                for r in csv.DictReader(f, delimiter=";")}


# ---------------------------------------------------------------- DUETT (Sonnenschein)
DUETT_URL = ("https://opendata.dwd.de/climate_environment/CDC/derived_germany/climate/"
             "hourly/duett/sunshine_duration/recent/")


def duett_zuordnung(cdc_ids, cdc):
    roh = hole(DUETT_URL + "sd_duett_Beschreibung_Stationen.txt")
    if roh is None:
        return {}
    try:
        text = roh.decode("utf-8")
    except UnicodeDecodeError:
        text = roh.decode("latin-1")
    duett = []
    for zeile in text.splitlines()[2:]:
        p = zeile.split()
        if len(p) >= 7 and p[0].isdigit():
            duett.append((p[0], float(p[4]), float(p[5])))
    out = {}
    for cid in cdc_ids:
        c = cdc[cid]
        best = min(duett, key=lambda d: abstand_km(c["lat"], c["lon"], d[1], d[2]), default=None)
        if best and abstand_km(c["lat"], c["lon"], best[1], best[2]) <= 1.0:
            out[cid] = best[0]
    return out


def lade_duett(paar):
    cid, did = paar
    OBS_DIR.mkdir(parents=True, exist_ok=True)
    pfad = OBS_DIR / f"DUETT_{did}.zip"
    if not pfad.exists() or time.time() - pfad.stat().st_mtime > 6 * 3600:
        roh = hole(DUETT_URL + f"stundenwerte_duett_SD_{did}_akt.zip")
        if roh is None:
            return cid, {}
        pfad.write_bytes(roh)
    zf = zipfile.ZipFile(pfad)
    name = [n for n in zf.namelist() if n.startswith("produkt")][0]
    stunden = {}
    for zeile in zf.read(name).decode("latin-1").splitlines()[1:]:
        t = [x.strip() for x in zeile.split(";")]
        if len(t) >= 4:
            try:
                v = float(t[3])
            except ValueError:
                continue
            if v > -998:
                stunden[t[1]] = v
    # Tagessumme: Stunden 01–24 UTC (wie MOSMIX SunD1), in Stunden
    tage = {}
    for k in {k[:8] for k in stunden}:
        d = datetime.strptime(k, "%Y%m%d")
        werte = [stunden.get((d + timedelta(hours=h)).strftime("%Y%m%d%H")) for h in range(1, 25)]
        if all(w is not None for w in werte):
            tage[k] = sum(werte) / 60.0
    return cid, tage


# ---------------------------------------------------------------- Hauptteil
LAUGE_PLUS = "Lauge-MOS⁺"   # mit Johnnys Hinweisen und Eingriffen
MODELLE_BASIS = ["Lauge-MOS", LAUGE_PLUS, "MOSMIX", "ICON-D2", "ICON-EU", "ECMWF-IFS", "ECMWF-AIFS", "GFS", "UKMO", "AROME", "ALADIN",
                 "ECMWF-Profil", "ICON-Profil"]   # Profile: nur Gipfelstationen, Temperatur (sammle_profil.py)
VORLAEUFE = [1, 2, 3]  # Tage zwischen Lauf und Zieltag


def mname(modell, vorlauf):
    """Name eines Modells je Vorlauf: Vorlauf 1 ohne Zusatz, sonst z. B. "GFS (Tag 2)"."""
    return modell if vorlauf == 1 else f"{modell} (Tag {vorlauf})"


MODELLE = [mname(m, L) for L in VORLAEUFE for m in MODELLE_BASIS]
OPENMETEO = {"ecmwf_ifs": "ECMWF-IFS", "ecmwf_aifs025_single": "ECMWF-AIFS", "gfs_global": "GFS", "ukmo_global_deterministic_10km": "UKMO",
             "meteofrance_arome_france": "AROME",   # AROME nur Vorlauf 1 (sammle_arome.py)
             "chmi_aladin_central_europe_2km": "ALADIN",   # ALADIN (CHMI) nur Vorlauf 1 (sammle_aladin.py)
             "profil_ecmwf_ifs": "ECMWF-Profil", "profil_icon_eu": "ICON-Profil"}   # nur Gipfel (sammle_profil.py)


def main():
    laeufe = sorted(MOS_DIR.glob("MOSMIX_L_*.csv.gz"))
    if not laeufe:
        print("Noch keine MOSMIX-Läufe gesammelt. Zuerst sammle_mosmix.py ausführen.")
        return 1
    mos = lade_mosmix_stationen()
    print("Lade CDC-Stationsliste ...")
    cdc = lade_cdc_stationen()
    zuordnung = ordne_zu(cdc, mos)
    print(f"{len(zuordnung)} Stationen mit MOSMIX- und Messdaten zugeordnet.")

    print("Lade Messungen ...")
    with ThreadPoolExecutor(max_workers=8) as ex:
        beob = dict(ex.map(lade_beobachtung, zuordnung.keys()))
    # Sonnenscheindauer aus DUETT (Satellit + Boden) statt Stationsmessung SDK
    try:
        dz = duett_zuordnung(zuordnung.keys(), cdc)
        with ThreadPoolExecutor(max_workers=8) as ex:
            sonne = dict(ex.map(lade_duett, dz.items()))
        letzte = max((max(v) for v in sonne.values() if v), default="-")
        print(f"DUETT-Sonnenschein für {len(dz)} Stationen, letzter vollständiger Tag: {letzte}")
        for cid, b in beob.items():
            for tag_s in b:
                b[tag_s].pop("sd", None)
            for tag_s, v in sonne.get(cid, {}).items():
                b.setdefault(tag_s, {})["sd"] = v
    except Exception as e:  # noqa
        print("DUETT nicht verfügbar, nutze SDK:", e)

    # Tx 06–18 UTC und Tn 18–06 UTC aus den 10-Minuten-Extremwerten
    try:
        import sammle_txtn
        sammle_txtn.aktualisiere(sorted(zuordnung))
        n12 = 0
        for cid, tage in sammle_txtn.lade().items():
            if cid in beob:
                for tag_s, d in tage.items():
                    beob[cid].setdefault(tag_s, {}).update(d)
                    n12 += len(d)
        print(f"Tx/Tn 12 h: {n12} Messwerte")
        # Stationen ohne 10-min-Extreme (Bundeswehr, Berlin-Dahlem): aus der Stundenmeldung (06/18 UTC)
        try:
            import vorlaeufig
            mit_10min = set(sammle_txtn.lade())
            ohne = {c for c in zuordnung if c not in mit_10min}
            neu = vorlaeufig.sichere_poi(cdc, sorted(zuordnung), ohne)
            n_poi = 0
            for cid, tage in vorlaeufig.lade_poi().items():
                if cid in beob and cid in ohne:
                    for tag_s, d in tage.items():
                        z = beob[cid].setdefault(tag_s, {})
                        for g, v in d.items():
                            if g not in z:
                                z[g] = v
                                n_poi += 1
            print(f"Tx/Tn 12 h aus Stundenmeldungen ({len(ohne)} Stationen ohne 10-min-Daten): {neu} neu, {n_poi} genutzt")
        except Exception as e:  # noqa
            print("Tx/Tn 12 h aus Stundenmeldungen nicht verfügbar:", e)
    except Exception as e:  # noqa
        print("Tx/Tn 12 h nicht verfügbar:", e)

    # Niederschlag 00–00 UTC aus den Stundenwerten; ab dem Stichtag ersetzt er RSK (06–06 UTC)
    try:
        import sammle_rr24
        sammle_rr24.aktualisiere(sorted(zuordnung))
        rr24 = sammle_rr24.lade()
        n24, weg, kontrolle = 0, 0, []
        for cid, b in beob.items():
            tage = rr24.get(cid, {})
            for tag_s, d in tage.items():
                if "rr06" in d and "rr" in b.get(tag_s, {}):
                    kontrolle.append(abs(d["rr06"] - b[tag_s]["rr"]))
            for tag_s in set(b) | set(tage):
                if tag_s < RR_STICHTAG.strftime("%Y%m%d"):
                    continue
                if "rr24" in tage.get(tag_s, {}):
                    b.setdefault(tag_s, {})["rr"] = tage[tag_s]["rr24"]
                    n24 += 1
                elif "rr" in b.get(tag_s, {}):
                    del b[tag_s]["rr"]   # RSK (06–06 UTC) passt ab dem Stichtag nicht mehr
                    weg += 1
        if kontrolle:
            kontrolle.sort()
            print(f"Niederschlag 00–00 UTC: {n24} Tageswerte ab {RR_STICHTAG}, {weg} ohne Stundenwerte entfallen; "
                  f"Kontrolle Stundensumme 06–06 gegen RSK: n={len(kontrolle)}, "
                  f"mittlere Abweichung {sum(kontrolle) / len(kontrolle):.2f} mm, "
                  f"Median {kontrolle[len(kontrolle) // 2]:.2f} mm")
    except Exception as e:  # noqa
        print("Niederschlag 00–00 UTC nicht verfügbar:", e)

    # Frühe Verifikation (Johnny 17.12.): nach 06 UTC Tn 18–06 und der Vortag 00–00 UTC, nach 18 UTC Tx 06–18,
    # vorläufig aus den 10-min- und Stundenwerten des Registers Beobachtung; endgültige Werte haben Vorrang
    try:
        import vorlaeufig
        print(f"Vorläufige Messwerte (10-min/Stundenmeldung): {vorlaeufig.ergaenze(beob, rr_ab=RR_STICHTAG)} ergänzt")
    except Exception as e:  # noqa
        print("Vorläufige Messwerte nicht verfügbar:", e)

    zeilen = []
    FENSTER = {"tx12": "tmax", "tn12": "tmin"}  # Fenstergröße -> Vorhersagegröße

    def paare(modell, lauf, tag, cid, sid, vh):
        obs = beob.get(cid, {}).get(tag.strftime("%Y%m%d"))
        if not obs:
            return 0
        n = 0
        for g in GROESSEN:
            q = FENSTER.get(g, g)
            if q in vh and g in obs:
                zeilen.append((modell, tag.isoformat(), lauf, cid, sid, g, round(vh[q], 2), obs[g]))
                n += 1
        return n

    for pfad in laeufe:
        lauf = pfad.name[9:19]
        fc = lade_lauf(pfad)
        for L in VORLAEUFE:
            tag = (datetime.strptime(lauf[:8], "%Y%m%d") + timedelta(days=L)).date()
            n = sum(paare(mname("MOSMIX", L), lauf, tag, cid, mid, vorhersage_tag(fc[mid], tag))
                    for cid, mid in zuordnung.items() if mid in fc)
            if n:
                print(f"MOSMIX {lauf} -> {tag} (Vorlauf {L}): {n} Paare")

    for modell in ("icon-d2", "icon-eu"):
        hoehen = lade_icon_hoehen(modell)
        for pfad in sorted((DATEN / modell).glob("*.csv.gz")):
            lauf = pfad.name[-17:-7]
            fc = lade_lauf(pfad)
            for L in (VORLAEUFE if modell == "icon-eu" else [1]):
                tag = (datetime.strptime(lauf[:8], "%Y%m%d") + timedelta(days=L)).date()
                n = sum(paare(mname(modell.upper(), L), lauf, tag, cid, cid, icon_tag(fc[cid], tag, hoehen.get(cid, 0.0)))
                        for cid in zuordnung if cid in fc)
                if n:
                    print(f"{modell.upper()} {lauf} -> {tag} (Vorlauf {L}): {n} Paare")

    # Globalmodelle über Open-Meteo (Wert 24/48/72 h vor Gültigkeit), bereits als Tageswerte gespeichert
    for L in VORLAEUFE:
        ordner = DATEN / ("openmeteo" if L == 1 else f"openmeteo_t{L}")
        for kurz, name in OPENMETEO.items():
            n = 0
            for pfad in sorted((ordner / kurz).glob("*.csv.gz")):
                with gzip.open(pfad, "rt", encoding="utf-8") as f:
                    for r in csv.DictReader(f, delimiter=";"):
                        if r["station"] not in zuordnung:
                            continue
                        # Sonne bei Open-Meteo nur aus Strahlung abgeleitet, kein Modellausgabewert -> weglassen
                        vh = {g: float(r[g]) for g in GROESSEN if g != "sd" and r.get(g) not in (None, "")}
                        # echte Modellextreme, wo Open-Meteo sie liefert (sammle_openmeteo.EXTREME)
                        for x, g in (("tx_x", "tmax"), ("tn_x", "tmin")):
                            if r.get(x) not in (None, ""):
                                vh[g] = float(r[x])
                        tag = datetime.strptime(r["datum"], "%Y-%m-%d").date()
                        n += paare(mname(name, L), "Open-Meteo", tag, r["station"], r["station"], vh)
            if n:
                print(f"{name} (Vorlauf {L}): {n} Paare")

    # Lauge-MOS: eigenes Multi-Modell-MOS, lernt täglich aus allen Modellen und den Messungen
    lauge_info = {}
    try:
        import lauge_mos
        # Update um 00, 06, 12, 18 UTC: neueste Läufe holen (vor der festen Prognose, weil das
        # 06-UTC-Update zugleich deren Tageseingang liefert)
        update = lauge_mos.update_faellig()
        slot = lauge_mos.update_slot()
        if update:
            try:
                lauge_mos.hole_update(cdc, sorted(zuordnung))
            except Exception as e:  # noqa
                print(f"{lauge_mos.NAME}: Update-Abruf fehlgeschlagen:", e)
                update = False
        # Ausgangslage: heutige Messungen (10-Minuten-Werte) und die der Vortage (Stundenwerte)
        try:
            import sammle_ist
            sammle_ist.aktualisiere(sorted(zuordnung))
        except Exception as e:  # noqa
            print("Ausgangslage nicht verfügbar:", e)
        beob_l = lauge_mos.fenster_beob(beob)   # Tmax/Tmin im Fenster 06–18 / 18–06 UTC (Johnny 15.12.)
        for L in VORLAEUFE:
            lauge, ablage = lauge_mos.erzeuge(sys.modules[__name__], beob_l, zuordnung, cdc, vorlauf=L)
            # Lauge-MOS = reines MOS (ohne Johnnys Hinweise und Eingriffe), Lauge-MOS⁺ = mit ihnen.
            # Wo nichts eingegriffen wurde, sind beide gleich; so zeigt der Modellvergleich direkt den Effekt.
            rein, plus = {}, False
            for (cid, ds), vh in lauge.items():
                r = ablage.get((cid, ds)) or {}
                ohne = {g: float(r[f"ohne_hinweis_{g}"]) for g in vh if r.get(f"ohne_hinweis_{g}") not in (None, "")}
                plus = plus or bool(ohne)
                rein[(cid, ds)] = {**vh, **ohne}
            # Lauf-Angabe für die Seite: Zeitpunkt der letzten Rechnung vor Tagesbeginn ("live"),
            # rückwirkend gerechnete Tage als "nachgerechnet" (Johnny 18.12.: exakten Lauf zeigen)
            def lauge_lauf(cid, ds):
                r = ablage.get((cid, ds)) or {}
                if r.get("art") == "live" and r.get("erstellt"):
                    return "Lauge " + r["erstellt"]
                return "nachgerechnet" if r.get("art") else "täglich"
            n = sum(paare(mname(lauge_mos.NAME, L), lauge_lauf(cid, ds), datetime.strptime(ds, "%Y-%m-%d").date(), cid, cid, vh)
                    for (cid, ds), vh in rein.items())
            if plus:
                for (cid, ds), vh in lauge.items():
                    paare(mname(LAUGE_PLUS, L), lauge_lauf(cid, ds), datetime.strptime(ds, "%Y-%m-%d").date(), cid, cid, vh)
            print(f"{lauge_mos.NAME} (Vorlauf {L}): {n} Paare{', mit Lauge-MOS⁺' if plus else ''}")
            if L == 1:
                lauge_info = lauge_bilanz(ablage, beob_l)
        if update:
            for L in VORLAEUFE:
                lauge_mos.erzeuge(sys.modules[__name__], beob_l, zuordnung, cdc, vorlauf=L, aktuell=True)
            (lauge_mos.AKTUELL / "stand.txt").write_text(slot + "\n")
            lauge_mos.schreibe_laeufe(slot)
            # Lauge stündlich (Temperatur): 90 Tage Stundenwerte nachladen (Etappen, nicht im
            # 06-UTC-Termin, der mit dem großen täglichen Abruf zusammenfällt), dann lernen und rechnen
            try:
                import lauge_stunden
                if not slot.endswith("T06"):
                    lauge_stunden.nachladen(cdc, sorted(zuordnung))
                lauge_stunden.main(sys.modules[__name__], zuordnung, cdc)
            except Exception as e:  # noqa
                import traceback
                traceback.print_exc()
                print("Lauge stündlich fehlgeschlagen:", e)
        lauge_info["prognose"] = lauge_mos.prognose_tabelle(cdc)
        # Prüfzahlen des stündlichen Lauge-MOS (Fehler-Tagesgang) für die Verifikationsseite
        try:
            import lauge_stunden
            pfad = lauge_stunden.AUSGABE / "info.json"
            if pfad.exists():
                lauge_info["stunden"] = json.loads(pfad.read_text(encoding="utf-8"))
        except Exception as e:  # noqa
            print("Lauge stündlich: info.json nicht lesbar:", e)
        global VORHERSAGE
        VORHERSAGE = lauge_mos.prognose_karte(cdc, zuordnung)
        VORHERSAGE["tabelle"] = lauge_info["prognose"]
        # Eingriffe für die Vorhersageseite: Bilanz (ohne Stationslisten) und noch laufende Flächen
        VORHERSAGE["eingriffe"] = [{k: x for k, x in e.items() if k not in ("stationen_ids", "lage")}
                                   for e in lauge_info.get("eingriffe", [])]
        heute_iso = datetime.now(timezone.utc).date().isoformat()
        # Register: laufende Eingriffe (abgelaufene und beendete fallen raus) und offene Vorschläge
        VORHERSAGE["eingriffe_aktiv"] = [
            {k: e.get(k) for k in ("id", "von", "bis", "polygon", "groessen", "art", "wert", "modell", "wolken",
                                   "hoehe_min", "hoehe_max", "begruendung", "mittel_vorher", "mittel_nachher", "einheit",
                                   "kurve", "bereiche", "einzel", "polygone", "modelle")}
            for e in (json.loads(lauge_mos.EINGRIFFE.read_text(encoding="utf-8")) if lauge_mos.EINGRIFFE.exists() else [])
            if isinstance(e, dict) and not e.get("vorschlag") and not e.get("aufgehoben")
            and str(e.get("bis") or e.get("von") or "") >= heute_iso]
        vorschlaege = {}
        for L in VORLAEUFE:
            pi = lauge_mos.ordner(L) / "info.json"
            if pi.exists():
                vorschlaege.update(json.loads(pi.read_text(encoding="utf-8")).get("vorschlaege", {}))
        VORHERSAGE["vorschlaege"] = sorted((x for x in vorschlaege.values() if x.get("tag", "") > heute_iso),
                                           key=lambda x: (x["tag"], x["id"]))
        marke = lauge_mos.AKTUELL / "stand.txt"
        VORHERSAGE["update"] = marke.read_text().strip() if marke.exists() else None
        VORHERSAGE["laeufe"] = lauge_mos.lies_laeufe()
    except Exception as e:  # noqa
        import traceback
        traceback.print_exc()
        print("Lauge-MOS fehlgeschlagen:", e)

    with open(DATEN / "verifikation.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(["modell", "datum", "lauf", "station_cdc", "station_modell", "groesse",
                    "vorhersage", "messung", "differenz_messung_minus_vorhersage"])
        for z in zeilen:
            w.writerow(list(z) + [round(z[7] - z[6], 2)])  # Messung minus Vorhersage

    try:
        tagesbilanz(zeilen, cdc)
    except Exception as e:  # noqa
        print("Tagesbilanz fehlgeschlagen:", e)
    baue_karte(zeilen, cdc, zuordnung, lauge_info)
    print(f"Fertig: {len(zeilen)} Paare. Karte: {BASIS / 'karte.html'}")
    return 0


def tagesbilanz(zeilen, cdc, tage=14):
    """Fehler der letzten Tage je Modell, Größe und Region (Vorlauf 1) plus die größten Lauge-Fehler je Tag:
    daten/lauge/tagesbilanz.json. Für die Wochenbilanz und um schlechte Tage schnell zu verstehen."""
    import lauge_mos
    alle_tage = sorted({z[1] for z in zeilen})[-tage:]
    grenze = set(alle_tage)
    summe = {}
    lauge = {}
    for modell, tag, _lauf, cid, _sid, g, vh, obs in zeilen:
        if tag not in grenze or " (Tag " in modell or cid not in cdc:
            continue
        d = obs - vh
        for reg in ["Deutschland"] + lauge_mos.regionen(cdc[cid]):
            x = summe.setdefault(tag, {}).setdefault(g, {}).setdefault(reg, {}).setdefault(modell, [0, 0.0, 0.0])
            x[0] += 1
            x[1] += d
            x[2] += abs(d)
        if modell in ("Lauge-MOS", "MOSMIX"):
            lauge.setdefault((tag, g, cid), {})[modell] = vh
            lauge[(tag, g, cid)]["obs"] = obs
    aus = {}
    for tag, gs in summe.items():
        for g, regs in gs.items():
            ziel = aus.setdefault(tag, {}).setdefault(g, {})
            for reg, ms in regs.items():
                ziel[reg] = {m: {"n": n, "bias": round(b / n, 2), "mae": round(a / n, 2)} for m, (n, b, a) in ms.items() if n}
            # größte Lauge-Fehler mit MOSMIX zum Vergleich
            fehler = [(abs(x["obs"] - x["Lauge-MOS"]), cid, x) for (t, g_, cid), x in lauge.items()
                      if t == tag and g_ == g and "Lauge-MOS" in x]
            ziel["schlimmste"] = [{"station": cid, "name": cdc[cid]["name"], "hoehe": cdc[cid]["hoehe"],
                                   "mess": round(x["obs"], 1), "lauge": round(x["Lauge-MOS"], 1),
                                   "mosmix": None if "MOSMIX" not in x else round(x["MOSMIX"], 1)}
                                  for _, cid, x in sorted(fehler, reverse=True)[:12]]
    (DATEN / "lauge" / "tagesbilanz.json").write_text(json.dumps(aus, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")


def schloss():
    """Passwortsperre der Eingriffskarte: aus dem GitHub-Secret EINGRIFF_PASSWORT wird ein gesalzener,
    langsamer Hash (PBKDF2-SHA256); nur der landet auf der Seite, das Passwort nie. Ohne Secret: offen."""
    import hashlib
    pw = os.environ.get("EINGRIFF_PASSWORT", "")
    if not pw:
        return None
    # festes Salz, damit der Hash zwischen den Läufen gleich bleibt (der Browser merkt sich das Entsperren)
    salz = hashlib.sha256(b"mos-verifikation/eingriff").hexdigest()[:32]
    runden = 300000
    h = hashlib.pbkdf2_hmac("sha256", pw.encode("utf-8"), bytes.fromhex(salz), runden).hex()
    return {"salz": salz, "runden": runden, "hash": h}


def lauge_bilanz(ablage, beob):
    """Gewichte, Bias und Wirkung der eigenen Hinweise für die Webseite."""
    import lauge_mos
    pfad = DATEN / "lauge" / "info.json"
    info = json.loads(pfad.read_text(encoding="utf-8")) if pfad.exists() else {}
    hinweise = {}
    for (cid, ds), r in ablage.items():
        if not any(r.get(f"ohne_hinweis_{g}") for g in lauge_mos.GROESSEN):
            continue
        obs = beob.get(cid, {}).get(ds.replace("-", ""), {})
        for g in lauge_mos.GROESSEN:
            if r.get(g) and r.get(f"ohne_hinweis_{g}") and g in obs:
                h = hinweise.setdefault(ds, {}).setdefault(g, [0, 0.0, 0.0])
                h[0] += 1
                h[1] += abs(obs[g] - float(r[g]))
                h[2] += abs(obs[g] - float(r[f"ohne_hinweis_{g}"]))
    bilanz = []
    for ds in sorted(set(hinweise) | set(info.get("hinweise", {}))):
        eintrag = {"tag": ds, "text": info.get("hinweise", {}).get(ds, [])}
        betroffen = info.get("hinweis_groessen", {}).get(ds) or lauge_mos.GROESSEN
        for g, (n, mit, ohne) in hinweise.get(ds, {}).items():
            if g not in betroffen:
                continue
            eintrag[g] = {"n": n, "mae_mit": round(mit / n, 2), "mae_ohne": round(ohne / n, 2)}
        bilanz.append(eintrag)
    # Eingriffe per Polygon: je Eingriff und Tag nur die Stationen im Polygon bewerten
    eingriffe = []
    wl = {}
    pw = DATEN / "wetterlage" / "wetterlage.json"
    if pw.exists():
        try:
            wl = json.loads(pw.read_text(encoding="utf-8"))
        except ValueError:
            wl = {}
    for schluessel, e in sorted(info.get("eingriffe", {}).items(), key=lambda kv: kv[1].get("tag", "")):
        ds = e.get("tag")
        eintrag = {k: e.get(k) for k in ("id", "tag", "art", "wert", "modell", "begruendung", "groessen",
                                         "gelernt_aus", "lage_strom", "wolken")}
        eintrag["stationen"] = len(e.get("stationen", []))
        eintrag["stationen_ids"] = e.get("stationen", [])
        urteil = []
        for g in e.get("groessen", []):
            n = mit = ohne = 0
            for cid in e.get("stationen", []):
                r = ablage.get((cid, ds), {})
                o = beob.get(cid, {}).get(ds.replace("-", ""), {}).get(g)
                if o is None or not r.get(g) or not r.get(f"ohne_hinweis_{g}"):
                    continue
                n += 1
                mit += abs(o - float(r[g]))
                ohne += abs(o - float(r[f"ohne_hinweis_{g}"]))
            if n:
                eintrag[g] = {"n": n, "mae_mit": round(mit / n, 2), "mae_ohne": round(ohne / n, 2)}
                d = (ohne - mit) / n
                urteil.append("geholfen" if d > 0.05 else "geschadet" if d < -0.05 else "neutral")
        eintrag["urteil"] = ("offen" if not urteil else "geholfen" if "geholfen" in urteil and "geschadet" not in urteil
                             else "geschadet" if "geschadet" in urteil and "geholfen" not in urteil else "gemischt"
                             if len(set(urteil)) > 1 else urteil[0])
        lage = wl.get(ds) or {}
        eintrag["lage"] = {k: lage.get(k) for k in ("t850", "klar_nacht_anteil", "hochnebel_anteil", "inversion_06")
                           if k in lage}
        if isinstance(lage.get("jc"), dict):
            eintrag["lage"]["jc"] = lage["jc"].get("typ")
        eingriffe.append(eintrag)
    # Lernbeispiele: bewertete Eingriffe mit Begründung und Wetterlage (erfolgreiche zählen, schlechte verworfen)
    if eingriffe:
        (DATEN / "lauge" / "eingriffe_bilanz.json").write_text(
            json.dumps(eingriffe, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"gewichte": info.get("gewichte", {}), "gewichte_region": info.get("gewichte_region", {}), "bias": info.get("bias", {}), "stand": info.get("stand"), "eingriffe": eingriffe,
            "wetterlage": info.get("wetterlage_genutzt", {}),
            "stroemung": info.get("stroemung_genutzt", {}), "ist": info.get("ist_genutzt", {}), "stroemung_check": info.get("stroemung_check", {}),
            "hinweise": bilanz}


def mit_export(html):
    """Setzt kartenexport.js (Download der Karten als PNG/PDF im einheitlichen Design) an die Stelle <!--KARTENEXPORT-->."""
    js = BASIS / "kartenexport.js"
    if "<!--KARTENEXPORT-->" not in html or not js.exists():
        return html
    return html.replace("<!--KARTENEXPORT-->", "<script>\n" + js.read_text(encoding="utf-8") + "\n</script>", 1)


def baue_karte(zeilen, cdc, zuordnung, lauge_info=None):
    if not zeilen:
        print("Noch keine Paare, Karte wird nicht neu geschrieben.")
        return
    benutzt = sorted({z[3] for z in zeilen})
    idx = {cid: i for i, cid in enumerate(benutzt)}
    stationen = [[cid, cdc[cid]["name"], cdc[cid]["land"], round(cdc[cid]["lat"], 4),
                  round(cdc[cid]["lon"], 4), cdc[cid]["hoehe"], zuordnung.get(cid, "")] for cid in benutzt]
    werte = {}
    laeufe = {}
    for modell, tag, lauf, cid, sid, g, vh, ob in zeilen:
        werte.setdefault(modell, {}).setdefault(g, {}).setdefault(tag, []).append([idx[cid], vh, ob])
        laeufe.setdefault(modell, {})[tag] = lauf
    tage = sorted({z[1] for z in zeilen})
    daten = {
        "erstellt": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "stationen": stationen,
        "groessen": {g: {"titel": v[0], "einheit": v[1], "klasse": v[2]} for g, v in GROESSEN.items()},
        "modelle": [m for m in MODELLE if m in werte],
        "tage": tage, "laeufe": laeufe, "werte": werte,
        "lauge": lauge_info or {},
    }
    try:
        import analyse
        # Lauge-MOS (noch) nicht in den Analysetext, dessen Regeln kennen es nicht
        daten["analyse"] = analyse.analysiere({m: w for m, w in werte.items() if m in MODELLE_BASIS and not m.startswith("Lauge-MOS") and m not in ("AROME", "ALADIN", "ECMWF-Profil", "ICON-Profil")}, stationen, tage)
    except Exception as e:  # noqa
        print("Analyse fehlgeschlagen:", e)
        daten["analyse"] = {}
    vorlage = (BASIS / "karte_vorlage.html").read_text(encoding="utf-8")
    bl = (BASIS / "bl_paths.json").read_text(encoding="utf-8")
    kompakt = dict(separators=(",", ":"), ensure_ascii=False)
    # 1) karte.html für den lokalen Gebrauch: alle Daten eingebettet
    html = vorlage.replace("/*DATEN*/null", json.dumps(daten, **kompakt)).replace("/*BL*/null", bl)
    (BASIS / "karte.html").write_text(mit_export(html), encoding="utf-8")
    # 2) Webseite (_site/): Seite lädt die Daten getrennt nach, je Modell eine Datei
    site = BASIS / "_site"
    (site / "d").mkdir(parents=True, exist_ok=True)
    meta = {k: v for k, v in daten.items() if k not in ("werte", "analyse")}
    (site / "d").mkdir(parents=True, exist_ok=True)
    (site / "d" / "analyse.json").write_text(json.dumps(daten["analyse"], **kompakt), encoding="utf-8")
    obs, fc = {}, {}
    for modell, gs in werte.items():
        for g, tage_ in gs.items():
            for tag, liste in tage_.items():
                o = obs.setdefault(g, {}).setdefault(tag, {})
                f = fc.setdefault(modell, {}).setdefault(g, {}).setdefault(tag, [])
                for i, vh, ob in liste:
                    o[i] = ob
                    f += [i, round(vh, 1)]
    obs_flach = {g: {t: [x for i, ob in sorted(o.items()) for x in (i, ob)] for t, o in ts.items()} for g, ts in obs.items()}
    (site / "d" / "meta.json").write_text(json.dumps(meta, **kompakt), encoding="utf-8")
    (site / "d" / "obs.json").write_text(json.dumps(obs_flach, **kompakt), encoding="utf-8")
    for modell, inhalt in fc.items():
        (site / "d" / f"{modell}.json").write_text(json.dumps(inhalt, **kompakt), encoding="utf-8")
    # Wetterturnier-Tipp (turnier.py): neuester Stand
    # Berlin tipp_<Sa>.json, Leipzig tipp_leipzig_<Sa>.json (seit 19.12.)
    for muster, ziel in (("tipp_20*.json", "turnier.json"), ("tipp_leipzig_20*.json", "turnier_leipzig.json")):
        tipps = sorted((BASIS / "daten" / "turnier").glob(muster))
        if tipps:
            (site / "d" / ziel).write_text(tipps[-1].read_text(encoding="utf-8"), encoding="utf-8")
    (site / "index.html").write_text(vorlage.replace("/*BL*/null", bl), encoding="utf-8")
    # Unterseite Vorhersage: gleiche Vorlage, eigene Daten (Lauge-MOS-Karte in 12-h-Schritten + Tabelle)
    (site / "vorhersage.html").write_text(vorlage.replace("/*BL*/null", bl).replace("/*SEITE*/'verifikation'", "'vorhersage'")
                                          .replace("/*SCHLOSS*/null", json.dumps(schloss())), encoding="utf-8")
    if VORHERSAGE:
        stunden = VORHERSAGE.pop("stunden", None)
        (site / "d" / "vorhersage.json").write_text(json.dumps(VORHERSAGE, **kompakt), encoding="utf-8")
        if stunden:  # Stundenverlauf je Station, lädt die Seite erst beim ersten Darüberfahren
            (site / "d" / "stunden.json").write_text(json.dumps(stunden, **kompakt), encoding="utf-8")
    # Föhnindex (sammle_foehn.py) und seine Grafik für die Vorhersageseite
    foehn = DATEN / "foehn" / "aktuell.json"
    if foehn.exists():
        (site / "d" / "foehn.json").write_text(foehn.read_text(encoding="utf-8"), encoding="utf-8")
    if (BASIS / "foehn_grafik.js").exists():
        (site / "foehn_grafik.js").write_text((BASIS / "foehn_grafik.js").read_text(encoding="utf-8"), encoding="utf-8")
    # Föhnindex (sammle_foehn.py) und seine Grafik für die Vorhersageseite
    foehn = DATEN / "foehn" / "aktuell.json"
    if foehn.exists():
        (site / "d" / "foehn.json").write_text(foehn.read_text(encoding="utf-8"), encoding="utf-8")
    if (BASIS / "foehn_grafik.js").exists():
        (site / "foehn_grafik.js").write_text((BASIS / "foehn_grafik.js").read_text(encoding="utf-8"), encoding="utf-8")
    # Gewichte des Lauge-MOS je Station (Klick auf die Vorhersagekarte), lädt die Seite erst bei Bedarf
    gst = DATEN / "lauge" / "gewichte_station.json"
    if gst.exists():
        (site / "d" / "gewichte.json").write_text(gst.read_text(encoding="utf-8"), encoding="utf-8")
    # Register 1 der Synoptik-Mappe: Beobachtung (eigene Vorlage, Inhalte folgen)
    beob_vorlage = BASIS / "beobachtung_vorlage.html"
    if beob_vorlage.exists():
        (site / "beobachtung.html").write_text(beob_vorlage.read_text(encoding="utf-8").replace("/*BL*/null", bl), encoding="utf-8")
    beob = DATEN / "beob" / "aktuell.json"   # sammle_beob.py, im selben Lauf geholt
    if beob.exists():
        (site / "d" / "beob.json").write_text(beob.read_text(encoding="utf-8"), encoding="utf-8")
    # Logo für den Browser-Tab
    if (BASIS / "favicon.svg").exists():
        (site / "favicon.svg").write_text((BASIS / "favicon.svg").read_text(encoding="utf-8"), encoding="utf-8")
    (site / ".nojekyll").write_text("")
    for seite in site.glob("*.html"):  # Download-Knopf (PNG/PDF) an allen Deutschlandkarten
        seite.write_text(mit_export(seite.read_text(encoding="utf-8")), encoding="utf-8")
    groesse = sum(p.stat().st_size for p in site.rglob("*") if p.is_file())
    print(f"Webseite in _site/ ({groesse / 1e6:.1f} MB)")

if __name__ == "__main__":
    sys.exit(main())
