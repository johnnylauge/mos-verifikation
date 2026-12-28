"""Aktive DWD-Klimastationen aus KL_Tageswerte_Beschreibung_Stationen.txt, robust gegen eine kaputte Liste.

28.12.2026: Über die Feiertage lieferte der DWD in daily/kl/recent eine Stationsliste mit nur rund 90 statt
~560 aktiven Stationen. Alle Sammler und die Verifikation nahmen dann nur noch diese Stationen.

Vorgehen: Zeilen der Liste, deren bis_datum höchstens `tage` alt ist (bei nicht fortgeschriebenen Enddaten
heute minus 60 Tage, siehe aktiv_grenze). Fehlen dabei mehr als 20 % der zuletzt gesehenen aktiven Stationen
(daten/stationen/aktiv.txt), werden die fehlenden aus der Liste im Ordner historical ergänzt (gleiche Spalten).
Ist die Liste vollständig, wird aktiv.txt fortgeschrieben.
"""
import urllib.request
from datetime import date, timedelta
from pathlib import Path

BASIS = Path(__file__).resolve().parent
REF = BASIS / "daten" / "stationen" / "aktiv.txt"
KL = "https://opendata.dwd.de/climate_environment/CDC/observations_germany/climate/daily/kl/"
DATEI = "KL_Tageswerte_Beschreibung_Stationen.txt"


def _text(roh):
    try:
        return roh.decode("utf-8")
    except UnicodeDecodeError:
        return roh.decode("latin-1")


def _zeilen(text):
    return [p for z in text.splitlines()[2:] if len(p := z.split()) >= 9 and p[0].isdigit()]


def aktiv_grenze(zeilen, tage):
    """JJJJMMTT: heute minus `tage`; fallen damit mehr als 20 % der in 60 Tagen aktiven heraus, heute minus 60."""
    eng = (date.today() - timedelta(days=tage)).strftime("%Y%m%d")
    weit = (date.today() - timedelta(days=max(60, tage))).strftime("%Y%m%d")
    n_eng, n_weit = sum(p[2] >= eng for p in zeilen), sum(p[2] >= weit for p in zeilen)
    if n_weit and n_eng < 0.8 * n_weit:
        print(f"Stationsliste: nur {n_eng} von {n_weit} Stationen mit Enddatum ab {eng}, nehme ab {weit}")
        return weit
    return eng


def _hole(url):
    req = urllib.request.Request(url, headers={"User-Agent": "mos-verifikation/1.0"})
    with urllib.request.urlopen(req, timeout=120) as r:
        return r.read()


def aktive(roh_recent, tage=10, hole=None):
    """Liste der Zeilen (gesplittet: id, von, bis, höhe, lat, lon, name …, land, abgabe) aktiver Stationen."""
    zeilen = _zeilen(_text(roh_recent))
    grenze = aktiv_grenze(zeilen, tage)
    out = {p[0].zfill(5): p for p in zeilen if p[2] >= grenze}
    ref = set(REF.read_text().split()) if REF.exists() else set()
    if ref and len(out) < 0.8 * len(ref):
        fehlt = ref - set(out)
        try:
            hist = _zeilen(_text((hole or _hole)(KL + "historical/" + DATEI)))
            neu = {p[0].zfill(5): p for p in hist if p[0].zfill(5) in fehlt}
            out.update(neu)
            print(f"Stationsliste unvollständig ({len(out) - len(neu)} statt ~{len(ref)} aktiv): "
                  f"{len(neu)} Stationen aus der historical-Liste ergänzt")
        except Exception as e:  # noqa
            print(f"Stationsliste unvollständig ({len(out)} statt ~{len(ref)}), historical nicht ladbar: {e}")
    elif len(out) >= 300:
        try:
            REF.parent.mkdir(parents=True, exist_ok=True)
            neu = "\n".join(sorted(out)) + "\n"
            if not REF.exists() or REF.read_text() != neu:
                REF.write_text(neu)
        except OSError:
            pass
    return list(out.values())
