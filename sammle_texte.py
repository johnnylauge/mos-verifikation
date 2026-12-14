"""DWD-Wettertexte sammeln: synoptische Übersicht (Kurz- und Mittelfrist) und Vorhersage für Deutschland.

Johnny: "zieh dir auch gerne täglich die synoptische Übersicht vom DWD rein sowie die Wetterberichte,
um daraus zu lernen" – für das Verständnis der Großwetterlage.

Quelle: Deutscher Wetterdienst, opendata.dwd.de/weather/text_forecasts/txt/ (frei, ohne Archiv,
deshalb bei jedem Lauf der Action). Jede neue Ausgabe wird einmal abgelegt:
  daten/texte/JJJJ-MM/JJJJ-MM-TT_HHMM_PRODUKT.txt
Dazu daten/texte/stichworte.json: je Tag und Produkt, wie oft Begriffe zur Lage vorkommen
(Kaltfront, Hochnebel, Inversion, Trog ...). Erst zum Lesen und Vergleichen, noch kein Merkmal im Lauge-MOS.
"""
import json
import re
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

BASIS = Path(__file__).resolve().parent
ZIEL = BASIS / "daten" / "texte"
URL = "https://opendata.dwd.de/weather/text_forecasts/txt/"
# SXDL31/33: synoptische Übersicht Kurz-/Mittelfrist (Offenbach), VHDL..._DWOG: Vorhersage Deutschland
MUSTER = re.compile(r"^(SXDL3\d_DWAV|VHDL\d\d_DWOG)_LATEST$")
QUELLE = "Quelle: Deutscher Wetterdienst (opendata.dwd.de)"

STICHWORTE = {
    "hoch": r"\bhoch(s|druck\w*|keil\w*|brücke|zentrum)?\b",
    "tief": r"\btief(s|druck\w*|ausläufer\w*|zentrum)?\b",
    "kaltfront": r"kaltfront", "warmfront": r"warmfront", "okklusion": r"okklusion",
    "trog": r"\btrog|höhentrog", "kaltlufttropfen": r"kaltlufttropfen|höhentief|abgeschlossene[sn]? tief",
    "rücken": r"rücken|höhenhoch", "blockierung": r"blockier|omega",
    "warmluft": r"warmluft|mildere? luft|milde luft", "kaltluft": r"kaltluft|polarluft|arktische",
    "hochnebel": r"hochnebel", "nebel": r"\bnebel", "inversion": r"inversion",
    "glätte": r"glätte|glatteis|überfrierend", "frost": r"frost", "schnee": r"schnee",
    "gewitter": r"gewitter", "sturm": r"sturm|orkan", "regen": r"regen",
    "west": r"westlage|westlich(e|en)? (strömung|winde?)|\bwestwind", "ost": r"\bostwind|östliche[rn]? (strömung|wind)|kontinental",
    "südwest": r"südwest", "nordwest": r"nordwest",
}


def hole(url):
    req = urllib.request.Request(url, headers={"User-Agent": "mos-verifikation/1.0"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read()


def ausgabe(text):
    """Ausgabezeit aus 'ausgegeben am ..., den 14.12.2026 um 10.30 UTC' (sonst None)."""
    m = re.search(r"(\d{2})\.(\d{2})\.(\d{4}),?\s+(?:um\s+)?(\d{1,2})(?:[.:](\d{2}))?\s*UTC", text)
    if not m:
        return None
    d, mo, y, h, mi = m.groups()
    return datetime(int(y), int(mo), int(d), int(h), int(mi or 0), tzinfo=timezone.utc)


def stichworte(text):
    t = text.lower()
    return {k: n for k, p in STICHWORTE.items() if (n := len(re.findall(p, t)))}


def main(jetzt=None):
    jetzt = jetzt or datetime.now(timezone.utc)
    liste = hole(URL).decode("latin-1")
    namen = sorted({n for n in re.findall(r'href="([^"/]+)"', liste) if MUSTER.match(n)})
    pfad_sw = ZIEL / "stichworte.json"
    sw = json.loads(pfad_sw.read_text(encoding="utf-8")) if pfad_sw.exists() else {}
    neu = 0
    for name in namen:
        try:
            text = hole(URL + name).decode("latin-1").replace("\r\n", "\n")
        except Exception as e:  # noqa
            print("Text nicht geladen:", name, e)
            continue
        zeit = ausgabe(text) or jetzt
        produkt = name.replace("_LATEST", "")
        pfad = ZIEL / zeit.strftime("%Y-%m") / f"{zeit:%Y-%m-%d_%H%M}_{produkt}.txt"
        if pfad.exists():
            continue
        pfad.parent.mkdir(parents=True, exist_ok=True)
        pfad.write_text(f"{QUELLE}, {produkt}, abgerufen {jetzt:%Y-%m-%d %H:%M} UTC\n\n{text}", encoding="utf-8")
        sw.setdefault(zeit.date().isoformat(), {})[f"{zeit:%H%M}_{produkt}"] = stichworte(text)
        neu += 1
    if neu:
        pfad_sw.write_text(json.dumps(sw, ensure_ascii=False, indent=0, sort_keys=True), encoding="utf-8")
    print(f"DWD-Texte: {len(namen)} Produkte gefunden ({', '.join(namen)}), {neu} neue Ausgaben abgelegt")


if __name__ == "__main__":
    main()
