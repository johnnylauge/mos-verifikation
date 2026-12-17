"""Eingriffe aus einem Issue-Text (JSON-Block) in eingriffe.json übernehmen. Aufruf aus .github/workflows/eingriff.yml.

Der Block ist entweder ein einzelner Eingriff oder {"eingriffe": [...]} mit mehreren, die die Seite gesammelt hat.
Mehrere werden ganz oder gar nicht übernommen: ist einer fehlerhaft, bleibt eingriffe.json unverändert."""
import json
import os
import re
from datetime import date
from pathlib import Path

import lauge_mos

PFAD = Path(__file__).resolve().parent / "eingriffe.json"
ERLAUBT = {"von", "bis", "polygon", "groessen", "art", "wert", "modell", "begruendung", "hoehe_min", "hoehe_max", "wolken",
           "mittel_vorher", "mittel_nachher", "einheit", "kurve", "bereiche", "einzel", "polygone", "modelle"}


def main():
    text = os.environ.get("TEXT", "")
    nummer = os.environ.get("NUMMER", "")
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S) or re.search(r"(\{.*\})", text, re.S)
    if not m:
        raise SystemExit("Kein JSON-Block im Issue gefunden")
    daten = json.loads(m.group(1))
    liste = daten["eingriffe"] if isinstance(daten.get("eingriffe"), list) else [daten]
    if not liste:
        raise SystemExit("Keine Eingriffe im JSON-Block")
    alle = json.loads(PFAD.read_text(encoding="utf-8")) if PFAD.exists() else []
    meldungen = []
    for k, e in enumerate(liste):
        nr = f"{k + 1}. " if len(liste) > 1 else ""
        try:
            alle, meldung = verarbeite(dict(e), alle, nummer, k + 1 if len(liste) > 1 else None)
        except SystemExit as fehler:
            raise SystemExit(f"{nr}Eingriff: {fehler}")
        meldungen.append(nr + meldung)
    schreibe(alle)
    ausgabe(meldungen)


def verarbeite(e, alle, nummer, lfd):
    """Einen Eingriff auf die Liste anwenden; gibt (neue Liste, Meldung) zurück."""
    aktion = e.pop("aktion", "neu")
    heute = date.today().isoformat()
    issue = int(nummer) if nummer.isdigit() else None
    if aktion == "beenden":
        if not any(x.get("id") == e.get("id") for x in alle):
            raise SystemExit(f"Eingriff {e.get('id')} nicht gefunden")
        alle = [({**x, "aufgehoben": heute} if x.get("id") == e.get("id") else x) for x in alle]
        return alle, f"Eingriff {e['id']} beendet."
    if aktion in ("annehmen", "verwerfen"):
        if not e.get("vorschlag") or not e.get("tag"):
            raise SystemExit("Vorschlag oder Tag fehlt")
        alle = [x for x in alle if not (x.get("vorschlag") == e["vorschlag"] and x.get("tag") == e["tag"])]
        wort = "angenommen" if aktion == "annehmen" else "verworfen"
        alle = alle + [{"vorschlag": e["vorschlag"], "tag": e["tag"], "entscheidung": wort, "issue": issue}]
        return alle, f"Vorschlag {e['vorschlag']} für {e['tag']} {wort}."
    alt_id = e.get("id") if aktion == "aendern" else None
    e = {k: v for k, v in e.items() if k in ERLAUBT}
    e["id"] = alt_id or f"{e.get('von', heute)}-{nummer}" + (f"-{lfd}" if lfd else "")
    e["issue"] = issue
    e["eingetragen"] = heute
    # Erst prüfen, ob das Lauge-MOS den Eingriff lesen kann, dann eintragen
    probe = PFAD.with_suffix(".probe.json")
    probe.write_text(json.dumps([e], ensure_ascii=False), encoding="utf-8")
    alt_pfad = lauge_mos.EINGRIFFE
    lauge_mos.EINGRIFFE = probe
    try:
        lesbar = bool(lauge_mos.lies_eingriffe())
    finally:
        probe.unlink()
        lauge_mos.EINGRIFFE = alt_pfad
    if not lesbar:
        raise SystemExit("unvollständig (Fläche, Größe, Art oder Modell fehlt)")
    if alt_id:
        if not any(x.get("id") == alt_id for x in alle):
            raise SystemExit(f"Eingriff {alt_id} nicht gefunden")
        alle = [({**e, "geaendert": heute} if x.get("id") == alt_id else x) for x in alle]
    else:
        alle = alle + [e]
    was = (f"um {e['wert']:+.1f}".replace(".", ",") if e["art"] == "verschieben"
           else "Wolken " + ", ".join(f"{k} {v:.0f} %" for k, v in (e.get("wolken") or {}).items()) if e["art"] == "wolken"
           else "Temperaturkurve " + ", ".join(f"{b.get('von')}–{b.get('bis')} {float(b.get('d', 0)):+.1f} K".replace(".", ",")
                                               for b in (e.get("bereiche") or [])) if e["art"] == "kurve"
           else f"{', '.join(e.get('modelle') or [e.get('modell')])} {e['art']}")
    meldung = (f"Eingriff {e['id']} {'geändert' if alt_id else 'übernommen'}: {', '.join(e.get('groessen', []))} {was}, "
               f"{e['von']} bis {e.get('bis') or e['von']}"
               + (f", {len(e['polygone'])} Flächen" if len(e.get("polygone") or []) > 1 else "") + ".")
    return alle, meldung


def schreibe(alle):
    # eine Zeile je Eingriff, gut lesbar und von Hand änderbar
    PFAD.write_text("[\n" + ",\n".join(json.dumps(x, ensure_ascii=False) for x in alle) + "\n]\n", encoding="utf-8")


def ausgabe(meldungen):
    text = "\n".join(meldungen)
    with open(os.environ.get("GITHUB_OUTPUT", os.devnull), "a", encoding="utf-8") as f:
        f.write(f"meldung<<ENDE_MELDUNG\n{text}\nENDE_MELDUNG\n")
    print(text)


if __name__ == "__main__":
    main()
