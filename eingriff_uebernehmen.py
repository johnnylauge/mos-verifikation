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
    erlaubt = {"von", "bis", "polygon", "groessen", "art", "wert", "modell", "begruendung", "hoehe_min", "hoehe_max", "wolken", "mittel_vorher", "mittel_nachher", "einheit"}
    e = {k: v for k, v in e.items() if k in erlaubt}
    e["id"] = f"{e.get('von', date.today().isoformat())}-{nummer}"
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
    alle = json.loads(PFAD.read_text(encoding="utf-8")) if PFAD.exists() else []
    alle.append(e)
    # eine Zeile je Eingriff, gut lesbar und von Hand änderbar
    PFAD.write_text("[\n" + ",\n".join(json.dumps(x, ensure_ascii=False) for x in alle) + "\n]\n", encoding="utf-8")
    was = (f"um {e['wert']:+.1f}".replace(".", ",") if e["art"] == "verschieben"
           else "Wolken " + ", ".join(f"{k} {v:.0f} %" for k, v in (e.get("wolken") or {}).items()) if e["art"] == "wolken"
           else f"{e.get('modell')} {e['art']}")
    meldung = f"Eingriff {e['id']} übernommen: {', '.join(e.get('groessen', []))} {was}, {e['von']} bis {e.get('bis') or e['von']}."
    with open(os.environ.get("GITHUB_OUTPUT", os.devnull), "a", encoding="utf-8") as f:
        f.write(f"meldung={meldung}\n")
    print(meldung)


if __name__ == "__main__":
    main()
