"""Eingriff aus einem Issue-Text (JSON-Block) in eingriffe.json übernehmen. Aufruf aus .github/workflows/eingriff.yml."""
import json
import os
import re
from datetime import date
from pathlib import Path

import lauge_mos

PFAD = Path(__file__).resolve().parent / "eingriffe.json"


def main():
    text = os.environ.get("TEXT", "")
    nummer = os.environ.get("NUMMER", "")
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S) or re.search(r"(\{.*\})", text, re.S)
    if not m:
        raise SystemExit("Kein JSON-Block im Issue gefunden")
    e = json.loads(m.group(1))
    aktion = e.pop("aktion", "neu")
    alle = json.loads(PFAD.read_text(encoding="utf-8")) if PFAD.exists() else []
    if aktion in ("beenden", "annehmen", "verwerfen"):
        if aktion == "beenden":
            treffer = [x for x in alle if x.get("id") == e.get("id")]
            if not treffer:
                raise SystemExit(f"Eingriff {e.get('id')} nicht gefunden")
            for x in treffer:
                x["aufgehoben"] = date.today().isoformat()
            meldung = f"Eingriff {e['id']} beendet."
        else:
            if not e.get("vorschlag") or not e.get("tag"):
                raise SystemExit("Vorschlag oder Tag fehlt")
            alle = [x for x in alle if not (x.get("vorschlag") == e["vorschlag"] and x.get("tag") == e["tag"])]
            alle.append({"vorschlag": e["vorschlag"], "tag": e["tag"],
                         "entscheidung": "angenommen" if aktion == "annehmen" else "verworfen",
                         "issue": int(nummer) if nummer.isdigit() else None})
            meldung = f"Vorschlag {e['vorschlag']} für {e['tag']} {'angenommen' if aktion == 'annehmen' else 'verworfen'}."
        schreibe(alle)
        return ausgabe(meldung)
    erlaubt = {"von", "bis", "polygon", "groessen", "art", "wert", "modell", "begruendung", "hoehe_min", "hoehe_max", "wolken", "mittel_vorher", "mittel_nachher", "einheit", "kurve", "bereiche", "einzel", "polygone", "modelle"}
    alt_id = e.get("id") if aktion == "aendern" else None
    e = {k: v for k, v in e.items() if k in erlaubt}
    e["id"] = alt_id or f"{e.get('von', date.today().isoformat())}-{nummer}"
    e["issue"] = int(nummer) if nummer.isdigit() else None
    e["eingetragen"] = date.today().isoformat()
    # Erst prüfen, ob das Lauge-MOS den Eingriff lesen kann, dann eintragen
    probe = PFAD.with_suffix(".probe.json")
    probe.write_text(json.dumps([e], ensure_ascii=False), encoding="utf-8")
    lauge_mos.EINGRIFFE = probe
    try:
        lesbar = bool(lauge_mos.lies_eingriffe())
    finally:
        probe.unlink()
    if not lesbar:
        raise SystemExit("Eingriff ist unvollständig (Fläche, Größe, Art oder Modell fehlt)")
    if alt_id:
        if not any(x.get("id") == alt_id for x in alle):
            raise SystemExit(f"Eingriff {alt_id} nicht gefunden")
        alle = [({**e, "geaendert": date.today().isoformat()} if x.get("id") == alt_id else x) for x in alle]
    else:
        alle.append(e)
    schreibe(alle)
    was = (f"um {e['wert']:+.1f}".replace(".", ",") if e["art"] == "verschieben"
           else "Wolken " + ", ".join(f"{k} {v:.0f} %" for k, v in (e.get("wolken") or {}).items()) if e["art"] == "wolken"
           else "Temperaturkurve " + ", ".join(f"{b.get('von')}–{b.get('bis')} {float(b.get('d', 0)):+.1f} K".replace(".", ",")
                                               for b in (e.get("bereiche") or [])) if e["art"] == "kurve"
           else f"{', '.join(e.get('modelle') or [e.get('modell')])} {e['art']}")
    meldung = (f"Eingriff {e['id']} {'geändert' if alt_id else 'übernommen'}: {', '.join(e.get('groessen', []))} {was}, "
               f"{e['von']} bis {e.get('bis') or e['von']}"
               + (f", {len(e['polygone'])} Flächen" if len(e.get("polygone") or []) > 1 else "") + ".")
    ausgabe(meldung)


def schreibe(alle):
    # eine Zeile je Eingriff, gut lesbar und von Hand änderbar
    PFAD.write_text("[\n" + ",\n".join(json.dumps(x, ensure_ascii=False) for x in alle) + "\n]\n", encoding="utf-8")


def ausgabe(meldung):
    with open(os.environ.get("GITHUB_OUTPUT", os.devnull), "a", encoding="utf-8") as f:
        f.write(f"meldung={meldung}\n")
    print(meldung)


if __name__ == "__main__":
    main()
