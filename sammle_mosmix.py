"""
Sammelt MOSMIX_L-Läufe des DWD (opendata.dwd.de) für Stationen in Deutschland.
Mit MOS_PRODUKT=S stattdessen MOSMIX_S (stündliche Läufe, weniger Elemente, nur als
Gesamtdatei aller Stationen); das nutzen die Lauge-Updates.

MOSMIX hat kein Archiv: Der DWD hält nur die letzten Läufe vor. Dieses Skript
muss deshalb täglich laufen. Es lädt jeden Lauf mit einer der in LAUF_STUNDEN
genannten Startzeiten, der noch nicht gespeichert ist, und legt pro Lauf eine
kompakte Datei unter daten/mosmix/ ab.

Nur Python-Standardbibliothek, keine weiteren Pakete nötig.
Aufruf:  python sammle_mosmix.py
"""
import gzip
import csv
import json
import io
import math
import re
import os
import sys
import time
import zipfile
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASIS = Path(__file__).resolve().parent
ZIEL = Path(os.environ.get("MOS_ZIEL", BASIS / "daten" / "mosmix"))
PRODUKT = os.environ.get("MOS_PRODUKT", "L").upper()
URL = f"https://opendata.dwd.de/weather/local_forecasts/mos/MOSMIX_{PRODUKT}/all_stations/kml/"
# Dateiname im DWD-Verzeichnis: MOSMIX_L_JJJJMMTTHH.kmz bzw. MOSMIX_S_JJJJMMTTHH_240.kmz
ENDUNG = "_240" if PRODUKT == "S" else ""

# Annahme: Für die Folgetagsvorhersage zählt der 09-UTC-Lauf des Vortags.
# Weitere Läufe (03, 15, 21) können hier ergänzt werden. MOSMIX_S: jede Stunde.
LAUF_STUNDEN = set(os.environ.get("MOS_LAUF_STUNDEN", "09" if PRODUKT == "L" else
                                  ",".join(f"{h:02d}" for h in range(24))).split(","))

# Nur diese Elemente werden gespeichert (alle weiteren MOSMIX-Größen verworfen)
ELEMENTE = ["TTT", "TX", "TN", "RR1c", "RRdc", "FF", "FX1", "SunD1", "N", "Neff", "Nl", "Nm", "Nh",   # Bedeckungsgrad (%) gesamt, effektiv, tief, mittel, hoch
            "VV", "wwM",   # Sichtweite (m) und Nebelwahrscheinlichkeit (%), Johnny 15.12.: Nebel von Hochnebel unterscheiden
            "DD",          # Windrichtung (Grad, woher), Johnny 17.12.: für Ortsprognosen
            "Td",          # Taupunkt 2 m (K), Johnny 17.12.: Taupunkt als nächste Lauge-Größe
            "ww"]          # signifikantes Wetter (Schlüssel), Johnny 19.12.: Niederschlagsart stündlich

# Vorhersagezeitraum, der gespeichert wird (Stunden nach Laufbeginn)
MAX_STUNDEN = 96  # bis 06 UTC am vierten Tag (Lauge-MOS bis 72 h)

# grober Rahmen um Deutschland (lon_min, lon_max, lat_min, lat_max)
BOX = (5.5, 15.5, 47.0, 55.2)

# Johnny 17.12.: Für Ortsprognosen ohne Messstation (z. B. Tübingen) ist der MOSMIX-Punkt des Ortes erste Wahl.
# Deshalb zusätzlich ALLE MOSMIX_L-Punkte im Rahmen in daten/mosmix_orte/ (nur die neuesten Läufe, die
# Verifikation nutzt weiter nur daten/mosmix/ mit den Punkten an Messstationen).
ORTE = BASIS / "daten" / "mosmix_orte"
ORTE_BEHALTEN = 3

NS_KML = "{http://www.opengis.net/kml/2.2}"
NS_DWD = "{https://opendata.dwd.de/weather/lib/pointforecast_dwd_extension_V1_0.xsd}"


def hole(url, versuche=3):
    for i in range(versuche):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "mos-verifikation/1.0"})
            with urllib.request.urlopen(req, timeout=180) as r:
                return r.read()
        except Exception as e:  # noqa
            if i == versuche - 1:
                raise
            print(f"  Fehler ({e}), neuer Versuch ...")
            time.sleep(10)


def verfuegbare_laeufe():
    html = hole(URL).decode("utf-8", "replace")
    namen = sorted(set(re.findall(rf"MOSMIX_{PRODUKT}_(\d{{10}}){ENDUNG}\.kmz", html)))
    return namen


KL_STATIONEN = ("https://opendata.dwd.de/climate_environment/CDC/observations_germany/"
                "climate/daily/kl/recent/KL_Tageswerte_Beschreibung_Stationen.txt")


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


def messstationen():
    """Koordinaten der aktiven DWD-Klimastationen (nur MOSMIX-Punkte in deren Nähe werden gespeichert)."""
    try:
        roh = hole(KL_STATIONEN)
    except Exception as e:  # noqa
        print("  Stationsliste nicht ladbar, speichere alle Punkte:", e)
        return None
    try:
        text = roh.decode("utf-8")
    except UnicodeDecodeError:
        text = roh.decode("latin-1")
    grenze = aktiv_grenze(text, 30)   # robust gegen nicht fortgeschriebene Enddaten (28.12.)
    out = []
    for zeile in text.splitlines()[2:]:
        p = zeile.split()
        if len(p) >= 9 and p[0].isdigit() and p[2] >= grenze:
            out.append((float(p[4]), float(p[5])))
    return out


def nahe(lat, lon, stationen, km=3.5):
    if stationen is None:
        return True
    k = math.cos(math.radians(lat))
    for slat, slon in stationen:
        dy = (slat - lat) * 111.2
        dx = (slon - lon) * 111.2 * k
        if dx * dx + dy * dy <= km * km:
            return True
    return False


def lese_kmz(daten, mess=None, orte=None):
    """orte: Liste, in die (sid, name, lat, lon, hoehe, werte) aller Punkte im Rahmen kommen (ohne Nähe-Filter)."""
    zf = zipfile.ZipFile(io.BytesIO(daten))
    kml_name = [n for n in zf.namelist() if n.lower().endswith(".kml")][0]
    zeiten, ausgabe, issue = None, None, None
    stationen = []
    zeilen = []
    with zf.open(kml_name) as f:
        for ev, el in ET.iterparse(f, events=("end",)):
            tag = el.tag
            if tag == NS_DWD + "IssueTime":
                issue = el.text.strip()
            elif tag == NS_DWD + "ForecastTimeSteps":
                zeiten = [t.text.strip() for t in el.findall(NS_DWD + "TimeStep")]
                el.clear()
            elif tag == NS_KML + "Placemark":
                sid = el.findtext(NS_KML + "name").strip()
                name = (el.findtext(NS_KML + "description") or "").strip()
                koord = el.find(NS_KML + "Point/" + NS_KML + "coordinates").text.strip()
                lon, lat, hoehe = (float(x) for x in koord.split(","))
                im_rahmen = BOX[0] <= lon <= BOX[1] and BOX[2] <= lat <= BOX[3]
                an_station = im_rahmen and nahe(lat, lon, mess)
                if an_station or (im_rahmen and orte is not None):
                    werte = {}
                    for fc in el.iter(NS_DWD + "Forecast"):
                        e = fc.get(NS_DWD + "elementName")
                        if e in ELEMENTE:
                            werte[e] = fc.findtext(NS_DWD + "value").split()
                    if an_station:
                        stationen.append((sid, name, lat, lon, hoehe))
                        zeilen.append((sid, werte))
                    if orte is not None and in_deutschland(lat, lon):
                        orte.append((sid, name, lat, lon, hoehe, werte))
                el.clear()
    return issue, zeiten, stationen, zeilen


def orte_vollstaendig(pfad):
    """Ortsdatei vorhanden und mit allen heutigen Elementen (sonst wird der Lauf noch einmal geholt)."""
    if not pfad.exists():
        return False
    try:
        with gzip.open(pfad, "rt", encoding="utf-8") as f:
            return f.readline().strip().split(";")[2:] == ELEMENTE
    except OSError:
        return False


_DE = None


def in_deutschland(lat, lon):
    """Punkt in Deutschland? Bundesländer-Umrisse aus bl_paths.json (Kartenprojektion der Seite).
    Johnny 17.12.: in mosmix_orte nur deutsche Punkte, ohne Nachbarländer (Repo-Größe)."""
    global _DE
    if _DE is None:
        _DE = []
        pfad = BASIS / "bl_paths.json"
        if pfad.exists():
            for bl in json.loads(pfad.read_text(encoding="utf-8")):
                for teil in re.split(r"(?=M)", bl["d"]):
                    pts = [tuple(map(float, xy.split(","))) for xy in re.findall(r"-?[\d.]+,-?[\d.]+", teil)]
                    if len(pts) > 2:
                        _DE.append(pts)
    if not _DE:
        return True
    x, y = (lon - 5.5) * math.cos(math.radians(51.2)) * 100, (55.2 - lat) * 100
    drin = False
    for ring in _DE:
        for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1]):
            if (y1 > y) != (y2 > y) and x < x1 + (y - y1) * (x2 - x1) / (y2 - y1):
                drin = not drin
    return drin


def speichere_orte(lauf, zeiten, orte):
    """Alle MOSMIX_L-Punkte im Rahmen: daten/mosmix_orte/MOSMIX_L_{lauf}.csv.gz + orte.csv, ältere Läufe weg."""
    ORTE.mkdir(parents=True, exist_ok=True)
    t0 = datetime.strptime(lauf, "%Y%m%d%H").replace(tzinfo=timezone.utc)
    grenze = t0 + timedelta(hours=MAX_STUNDEN)
    idx = [i for i, t in enumerate(zeiten) if datetime.fromisoformat(t.replace("Z", "+00:00")) <= grenze]
    pfad = ORTE / f"MOSMIX_L_{lauf}.csv.gz"
    with gzip.open(pfad, "wt", newline="", encoding="utf-8") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(["station", "zeit"] + ELEMENTE)
        for sid, _, _, _, _, werte in orte:
            for i in idx:
                w.writerow([sid, zeiten[i][:16]] + ["" if werte.get(e) is None or werte[e][i] == "-" else werte[e][i]
                                                    for e in ELEMENTE])
    with open(ORTE / "orte.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(["station", "name", "lat", "lon", "hoehe"])
        w.writerows(o[:5] for o in orte)
    for alt in sorted(ORTE.glob("MOSMIX_L_*.csv.gz"))[:-ORTE_BEHALTEN]:
        alt.unlink()
    print(f"MOSMIX_L {lauf}: alle {len(orte)} Punkte im Rahmen -> mosmix_orte/{pfad.name}")


def speichere(lauf, issue, zeiten, stationen, zeilen):
    ZIEL.mkdir(parents=True, exist_ok=True)
    t0 = datetime.strptime(lauf, "%Y%m%d%H").replace(tzinfo=timezone.utc)
    grenze = t0 + timedelta(hours=MAX_STUNDEN)
    idx = [i for i, t in enumerate(zeiten)
           if datetime.fromisoformat(t.replace("Z", "+00:00")) <= grenze]
    pfad = ZIEL / f"MOSMIX_{PRODUKT}_{lauf}.csv.gz"
    with gzip.open(pfad, "wt", newline="", encoding="utf-8") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(["station", "zeit"] + ELEMENTE)
        for sid, werte in zeilen:
            for i in idx:
                reihe = []
                for e in ELEMENTE:
                    v = werte.get(e)
                    reihe.append("" if v is None or v[i] == "-" else v[i])
                w.writerow([sid, zeiten[i][:16]] + reihe)
    # Stationsliste (wird bei jedem L-Lauf aktualisiert)
    if PRODUKT != "L":
        return pfad, len(stationen), len(idx)
    with open(ZIEL.parent / "mosmix_stationen.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(["station", "name", "lat", "lon", "hoehe"])
        w.writerows(stationen)
    return pfad, len(stationen), len(idx)


def main():
    ZIEL.mkdir(parents=True, exist_ok=True)
    laeufe = verfuegbare_laeufe()
    if not laeufe:
        print("Keine Läufe im Verzeichnis gefunden:", URL)
        return 1
    gesucht = [l for l in laeufe if l[-2:] in LAUF_STUNDEN]
    if os.environ.get("MOS_NUR_NEUESTER") == "1":
        gesucht = sorted(gesucht)[-1:]   # für die Lauge-Updates reicht der neueste Lauf
    if not gesucht:
        print("Kein passender Lauf (", sorted(LAUF_STUNDEN), ") gerade verfügbar. Vorhanden:", laeufe)
    neu = 0
    mess = None
    # Alle Orte nur beim Hauptlauf (MOSMIX_L ins normale Archiv), nicht bei Update- oder Testläufen
    mit_orte = PRODUKT == "L" and ZIEL == BASIS / "daten" / "mosmix" and os.environ.get("MOS_ORTE", "1") == "1"
    for lauf in gesucht:
        orte_fehlt = mit_orte and lauf == max(gesucht) and not orte_vollstaendig(ORTE / f"MOSMIX_L_{lauf}.csv.gz")
        if (ZIEL / f"MOSMIX_{PRODUKT}_{lauf}.csv.gz").exists() and not orte_fehlt:
            print(f"{lauf}: schon gespeichert")
            continue
        print(f"{lauf}: lade ...")
        if mess is None:
            mess = messstationen() or []
        roh = hole(URL + f"MOSMIX_{PRODUKT}_{lauf}{ENDUNG}.kmz")
        orte = [] if mit_orte and lauf == max(gesucht) else None
        issue, zeiten, stationen, zeilen = lese_kmz(roh, mess or None, orte)
        pfad, n_st, n_t = speichere(lauf, issue, zeiten, stationen, zeilen)
        if orte:
            speichere_orte(lauf, zeiten, orte)
        print(f"MOSMIX_{PRODUKT} {lauf}: {n_st} Stationen, {n_t} Termine -> {pfad.name}")
        neu += 1
    print(f"Fertig, {neu} neue Läufe gespeichert.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
