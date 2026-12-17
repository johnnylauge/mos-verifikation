"""
Regelbasierte Tagesanalyse: Welches Modell war bei welcher Größe am besten,
und warum? Begründet wird mit den Verifikationsdaten (Bias, Höhe, Region) und
mit der Großwetterlage aus daten/wetterlage/wetterlage.json (sammle_wetterlage.py:
Bodendruckfeld, Höhenströmung, Luftmasse, Bewölkung, Satellit). Diese Hintergrund-
daten werden nicht als Zahlen gezeigt, sie steuern nur die Begründungen.

Keine KI, nur feste meteorologische Regeln. Die "Warum"-Sätze sind begründete
Hinweise, keine Gewissheit.
"""
import json
import re
from pathlib import Path
from statistics import mean

BASIS = Path(__file__).resolve().parent
LAGE_DATEI = BASIS / "daten" / "wetterlage" / "wetterlage.json"

BL_KURZ = {'Baden-Württemberg': 'BW', 'Bayern': 'BY', 'Berlin': 'BE', 'Brandenburg': 'BB', 'Bremen': 'HB',
           'Hamburg': 'HH', 'Hessen': 'HE', 'Mecklenburg-Vorpommern': 'MV', 'Niedersachsen': 'NI',
           'Nordrhein-Westfalen': 'NW', 'Rheinland-Pfalz': 'RP', 'Saarland': 'SL', 'Sachsen': 'SN',
           'Sachsen-Anhalt': 'ST', 'Schleswig-Holstein': 'SH', 'Thüringen': 'TH'}
NAMEN = {"tmax": "Höchsttemperatur", "tmin": "Tiefsttemperatur", "tmit": "Tagesmittel",
         "rr": "Niederschlag", "fx": "Böen", "ff": "Mittelwind", "sd": "Sonnenscheindauer"}
EINHEIT = {"tmax": "K", "tmin": "K", "tmit": "K", "rr": "mm", "fx": "m/s", "ff": "m/s", "sd": "h"}
REIHENFOLGE = ["tmax", "tmin", "rr", "fx", "sd", "tmit", "ff"]

# Eigenschaften der Modelle, auf die sich die Begründungen stützen
AUFLOESUNG = {"ICON-D2": 2.2, "ICON-EU": 6.5, "ECMWF-IFS": 9, "UKMO": 10, "GFS": 13, "ECMWF-AIFS": 28}
ART = {
    "MOSMIX": "statistisch an jede Station angepasste Vorhersage (MOS)",
    "ICON-D2": "hochaufgelöstes Regionalmodell (2,2 km)",
    "ICON-EU": "Regionalmodell (6,5 km)",
    "ECMWF-IFS": "globales Modell des EZMW (9 km)",
    "ECMWF-AIFS": "KI-Modell des EZMW (rund 28 km)",
    "GFS": "US-Globalmodell (13 km)",
    "UKMO": "britisches Globalmodell (10 km)",
}


def z(x, n=1):
    s = f"{abs(x):.{n}f}".replace(".", ",")
    return ("+" if x > 0 else "−" if x < 0 else "±") + s


def u(x, n=1):
    return f"{x:.{n}f}".replace(".", ",")


def lade_lage():
    try:
        return json.loads(LAGE_DATEI.read_text(encoding="utf-8"))
    except Exception:  # noqa
        return {}


# ------------------------------------------------------------------ Wetterlage
def lage_merkmale(L):
    """Fasst die Hintergrunddaten zu Merkmalen zusammen (alles optional)."""
    m = {}
    if not L:
        return m
    jc = L.get("jc", {})
    typ = jc.get("typ", "")
    m["name"] = jc.get("name")
    m["hoch"] = typ.startswith("A") or (L.get("dwd", {}).get("kuerzel", "")[2:3] == "A" and typ == "U")
    m["tief"] = typ.startswith("C")
    m["flach"] = typ == "U"
    m["stroemung"] = jc.get("F", 0)
    m["richtung"] = jc.get("richtung")
    m["zyklonal_oben"] = L.get("dwd", {}).get("zykl500", 0) > 0
    m["feucht"] = L.get("dwd", {}).get("kuerzel", "").endswith("F")
    m["kuerzel"] = L.get("dwd", {}).get("kuerzel")
    dt = L.get("t850_aenderung")
    m["warmluft"] = dt is not None and dt >= 3
    m["kaltluft"] = dt is not None and dt <= -3
    m["front"] = (L.get("t850_spanne") or 0) >= 4 or m["warmluft"] or m["kaltluft"]
    m["klar_nacht"] = (L.get("wolken_nacht") if L.get("wolken_nacht") is not None else 100) < 35 or (L.get("klar_nacht_anteil") or 0) >= 0.6
    m["trueb_nacht"] = (L.get("wolken_nacht") or 0) >= 80
    m["inversion"] = (L.get("inversion_06") if L.get("inversion_06") is not None else -9) >= 0
    m["labil"] = (L.get("cape_max") or 0) >= 300
    m["sturm"] = (L.get("boe_max_modell") or 0) >= 20 or jc.get("F", 0) >= 25
    m["nass"] = (L.get("rr_modell") or 0) >= 2
    # Nebel/Hochnebel nur bei stabiler Schichtung und ohne nennenswerten Niederschlag
    m["hochnebel"] = m["inversion"] and not m["nass"] and not m["sturm"] and (
        (L.get("hochnebel_anteil") or 0) >= 0.4 or (L.get("wolken_tief_tag") or 0) >= 70)
    m["windschwach"] = jc.get("F", 99) < 8
    kt = L.get("sat_klarheit")
    m["sat"] = kt
    if kt is not None:
        m["sat_trueb"] = kt < 0.3
        m["sat_sonnig"] = kt >= 0.55
        n, s = L.get("sat_klarheit_nord"), L.get("sat_klarheit_sued")
        if n is not None and s is not None and abs(n - s) >= 0.2:
            m["sat_gefaelle"] = "im Süden sonniger als im Norden" if s > n else "im Norden sonniger als im Süden"
    return m


def lage_absatz(L, m):
    if not m.get("name"):
        return ""
    s = f"<p><b>Großwetterlage:</b> {m['name'][0].upper() + m['name'][1:]}"
    zus = []
    if m.get("nass") and not m.get("labil"):
        zus.append("mit verbreitetem Niederschlag")
    if m.get("front"):
        if m.get("warmluft"):
            zus.append("mit Zufuhr deutlich milderer Luft")
        elif m.get("kaltluft"):
            zus.append("mit Einbruch deutlich kälterer Luft")
        else:
            zus.append("mit Luftmassenwechsel im Tagesverlauf")
    if m.get("hochnebel"):
        zus.append("verbreitet Nebel oder Hochnebel unter einer Inversion")
    elif m.get("inversion") and m.get("hoch"):
        zus.append("mit Inversion am Morgen")
    if m.get("klar_nacht"):
        zus.append("in der Nacht überwiegend klar")
    elif m.get("trueb_nacht"):
        zus.append("in der Nacht stark bewölkt")
    if m.get("labil"):
        zus.append("labil geschichtet mit Schauer- oder Gewitterneigung")
    if m.get("sturm"):
        zus.append("mit starkem Druckgradienten und stürmischem Wind")
    if m.get("sat_gefaelle"):
        zus.append("laut Satellit " + m["sat_gefaelle"])
    elif m.get("sat_trueb"):
        zus.append("laut Satellit ganztägig trüb")
    elif m.get("sat_sonnig"):
        zus.append("laut Satellit weitgehend sonnig")
    if zus:
        s += ", " + ", ".join(zus)
    return s + ".</p>"


# ------------------------------------------------------------------ Begründungen
def gruende_lage(g, stat, modelle, best, schlecht, m, sonne):
    """Warum lagen alle (oder einzelne) Modelle daneben, und warum passt das zur Lage?"""
    out = []
    alle_bias = mean(stat[x][0] for x in modelle)
    e = EINHEIT[g]
    schwelle = {"K": 0.7, "mm": 0.8, "m/s": 1.0, "h": 0.8}[e]
    gemeinsam = abs(alle_bias) >= schwelle
    if gemeinsam:
        richtung = "zu niedrig" if alle_bias > 0 else "zu hoch"
        out.append(f"Alle Modelle lagen in dieselbe Richtung daneben (Vorhersage minus Messung im Mittel {z(-alle_bias)} {e}, also {richtung})")

    if g == "tmin":
        if alle_bias < -0.5 and m.get("klar_nacht"):
            out.append("Die Nacht war klar" + (" und windschwach" if m.get("windschwach") or m.get("hoch") else "")
                       + ". Bei starker Ausstrahlung bilden sich in Mulden und Tälern Kaltluftseen, die gröbere Modelle nicht auflösen. Deshalb fiel die Temperatur tiefer als vorhergesagt")
        elif alle_bias < -0.5 and not m.get("klar_nacht") and m:
            out.append("Vorhergesagt war mehr Bewölkung, offenbar gab es aber Wolkenlücken, in denen es stärker abkühlte")
        elif alle_bias > 0.5 and m.get("trueb_nacht"):
            out.append("Eine dichte Wolkendecke hat die nächtliche Abkühlung gebremst, stärker als die Modelle erwartet haben")
        elif alle_bias > 0.5 and m.get("warmluft"):
            out.append("Mildere Luft kam schneller voran als vorhergesagt, die Nacht blieb deshalb wärmer")
        elif alle_bias > 0.5:
            out.append("Vermutlich mehr Wolken oder Wind in der Nacht als erwartet, was die Abkühlung gebremst hat")
        if best == "MOSMIX" and (m.get("klar_nacht") or m.get("inversion")):
            out.append("MOSMIX profitiert in solchen Nächten davon, dass die Statistik die Kaltluftneigung jeder einzelnen Station kennt")
        elif best == "ICON-D2" and m.get("klar_nacht"):
            out.append("ICON-D2 bildet mit 2,2 km Maschenweite Täler und Senken genauer ab, in denen sich die Kaltluft sammelt")
    if g == "tmax":
        if alle_bias < -0.5 and (m.get("hochnebel") or m.get("sat_trueb")):
            out.append("Nebel oder Hochnebel hielt sich länger als vorhergesagt" + (f" (im Mittel nur {u(sonne)} h Sonne)" if sonne is not None else "")
                       + ". Die meisten Modelle lösen solche flachen Wolkenschichten zu früh auf und rechnen deshalb zu warm")
        elif alle_bias < -0.5 and m.get("kaltluft"):
            out.append("Die kältere Luft kam früher als vorhergesagt")
        elif alle_bias < -0.5:
            out.append("Vermutlich dichtere Bewölkung oder Niederschlag, der die Erwärmung gebremst hat" + (f" (nur {u(sonne)} h Sonne)" if sonne is not None and sonne < 2 else ""))
        elif alle_bias > 0.5 and m.get("sat_sonnig"):
            out.append("Laut Satellit war es sonniger als die Modelle erwartet hatten, Nebel oder Wolken lösten sich schneller auf")
        elif alle_bias > 0.5 and m.get("warmluft"):
            out.append("Die Warmluft setzte sich schneller und kräftiger durch als vorhergesagt")
        elif alle_bias > 0.5 and (m.get("sturm") or m.get("stroemung", 0) >= 15) and not m.get("sat_sonnig"):
            out.append("Trotz dichter Wolken wurde es milder als vorhergesagt. Bei kräftiger Strömung wird die bodennahe Luft gut durchmischt, so dass die milde Meeresluft bis zum Boden durchgreift. Die Modelle haben die Abkühlung durch Niederschlag offenbar überschätzt")
        elif alle_bias > 0.5 and (m.get("sat_trueb") or (sonne is not None and sonne < 1)):
            out.append("Trotz trübem Wetter wurde es milder als vorhergesagt, vermutlich kühlte der Niederschlag die Luft weniger ab oder die mildere Luft kam früher")
        elif alle_bias > 0.5:
            out.append("Vermutlich mehr Sonne oder ein schnelleres Auflösen von Nebel als vorhergesagt")
        if best == "MOSMIX" and m.get("hochnebel"):
            out.append("MOSMIX kennt aus der Statistik die Hochnebelneigung der Stationen und war deshalb weniger zu warm")
    if g == "rr":
        if m.get("labil"):
            out.append("Bei labiler Schichtung fällt der Niederschlag schauerartig und örtlich sehr unterschiedlich. Fehler entstehen hier vor allem durch die Lage der einzelnen Schauerzellen")
            if best == "ICON-D2":
                out.append("ICON-D2 rechnet Schauer und Gewitter direkt (konvektionserlaubend) und hat deshalb in solchen Lagen oft einen Vorteil")
        elif m.get("front"):
            out.append("Der Niederschlag kam mit einer Front. Schon eine Verschiebung des Frontdurchgangs um wenige Stunden ändert die Tagessumme deutlich")
        if m.get("richtung") in ("W", "NW", "SW") and (m.get("tief") or m.get("feucht")) and not m.get("labil"):
            out.append("Bei westlicher bis nordwestlicher Anströmung regnet es sich an den Westseiten der Mittelgebirge und am Alpenrand aus (Staueffekt)"
                       + (f". {best} bildet diese Geländeeffekte " + ("über die Stationsstatistik" if best == "MOSMIX" else "mit seiner feinen Auflösung") + " gut ab"
                          if best in ("MOSMIX", "ICON-D2", "ICON-EU") else ""))
        if gemeinsam and alle_bias < 0:
            out.append("Der Niederschlag fiel insgesamt schwächer aus oder zog an vielen Stationen vorbei")
        elif gemeinsam and alle_bias > 0:
            out.append("Der Niederschlag war ergiebiger als vorhergesagt")
    if g == "fx":
        if m.get("sturm"):
            out.append("Bei starkem Druckgradienten entscheiden Zugbahn und Stärke des Tiefs über die Spitzenböen. Kleine Abweichungen haben große Folgen")
        if m.get("labil"):
            out.append("Schauer und Gewitter bringen örtlich kräftige Böen, die nur wenige Stationen treffen")
        if alle_bias > 0.8:
            out.append("Die Böen wurden insgesamt unterschätzt")
        elif alle_bias < -0.8 and (m.get("hoch") or m.get("inversion")):
            out.append("Unter der stabilen Schichtung kam der Wind aus der Höhe kaum bis zum Boden durch, die Böen blieben schwächer als vorhergesagt")
    if g == "sd":
        if m.get("hochnebel") and alle_bias < 0:
            out.append("Der Hochnebel hielt sich zäher als vorhergesagt")
        elif m.get("sat_sonnig") and alle_bias > 0:
            out.append("Die Wolken lösten sich schneller auf als vorhergesagt")
    return out


def gruende_modelle(g, stat, rang, m):
    """Warum war das beste Modell besser und das schwächste schwächer?"""
    out = []
    best, schlecht = rang[0], rang[-1]
    e = EINHEIT[g]
    bb, sb = stat[best][0], stat[schlecht][0]
    # Bias-Muster: schwächstes Modell systematisch daneben?
    if abs(sb) >= 0.7 * stat[schlecht][1] and abs(sb) >= {"K": 0.5, "mm": 0.5, "m/s": 0.8, "h": 0.5}[e]:
        wort = {"K": ("zu warm", "zu kalt"), "mm": ("zu nass", "zu trocken"),
                "m/s": ("zu stürmisch", "zu schwach"), "h": ("zu sonnig", "zu trüb")}[e]
        out.append(f"{schlecht} lag fast überall {wort[0] if sb < 0 else wort[1]}, ein systematischer Fehler und keine Streuung")
    # Auflösung
    if g in ("rr", "fx") and best in AUFLOESUNG and schlecht in AUFLOESUNG \
            and AUFLOESUNG[best] < AUFLOESUNG[schlecht] and (m.get("labil") or m.get("sturm") or m.get("front")):
        out.append(f"Das passt zur Auflösung: {best} rechnet mit {u(AUFLOESUNG[best])} km, {schlecht} mit {u(AUFLOESUNG[schlecht], 0)} km und glättet Spitzen stärker")
    if g == "fx" and "ECMWF-AIFS" in stat and stat["ECMWF-AIFS"][0] > 0.8 and "ECMWF-AIFS" in rang[-2:]:
        out.append("Das KI-Modell AIFS glättet Extremwerte wie Spitzenböen bekanntermaßen und unterschätzt sie deshalb oft")
    # MOS gegenüber Rohmodellen
    roh = [x for x in rang if x != "MOSMIX"]
    if "MOSMIX" in stat and roh and g in ("tmax", "tmin", "tmit", "sd"):
        bestes_roh = roh[0]
        diff = stat[bestes_roh][1] - stat["MOSMIX"][1]
        if diff >= 0.3:
            out.append(f"MOSMIX war um {u(diff, 2)} {e} besser als das beste reine Modell ({bestes_roh}). Die statistische Korrektur gleicht bekannte Stationseigenheiten aus, etwa Tal-, Stadt- oder Küstenlagen")
        elif diff <= -0.3:
            out.append(f"{bestes_roh} war um {u(-diff, 2)} {e} besser als MOSMIX. "
                       + ("In ungewöhnlichen Lagen wie dieser greift die MOS-Statistik weniger, weil sie auf typische Situationen trainiert ist"
                          if (m.get("front") or m.get("sturm") or m.get("labil")) else
                          "Die MOS-Statistik kann nur so gut sein wie die Modelle, auf denen sie aufsetzt, hier lag deren Grundlage offenbar daneben"))
    # KI gegenüber klassisch
    if "ECMWF-AIFS" in stat and "ECMWF-IFS" in stat:
        diff = stat["ECMWF-IFS"][1] - stat["ECMWF-AIFS"][1]
        if abs(diff) >= 0.2 * max(stat["ECMWF-IFS"][1], 0.1):
            if diff > 0:
                out.append(f"Das KI-Modell AIFS war besser als das klassische IFS (MAE {u(stat['ECMWF-AIFS'][1], 2)} gegenüber {u(stat['ECMWF-IFS'][1], 2)} {e})"
                           + (". KI-Modelle treffen großräumige Muster oft gut, etwa Lage und Timing von Fronten" if m.get("front") else ""))
            else:
                out.append(f"Das klassische IFS war besser als das KI-Modell AIFS (MAE {u(stat['ECMWF-IFS'][1], 2)} gegenüber {u(stat['ECMWF-AIFS'][1], 2)} {e})"
                           + (". Lokale Effekte wie Inversionen und Kaltluftseen bildet das gröbere KI-Modell schlechter ab" if (m.get("inversion") or m.get("klar_nacht")) and g in ("tmin", "tmax") else ""))
    # ICON-D2 gegen ICON-EU (gleiche Physik, andere Auflösung)
    if "ICON-D2" in stat and "ICON-EU" in stat:
        diff = stat["ICON-EU"][1] - stat["ICON-D2"][1]
        if diff >= 0.25 * max(stat["ICON-EU"][1], 0.1):
            out.append("ICON-D2 war klar besser als ICON-EU. Beide nutzen dieselbe Physik, der Unterschied kommt also aus der feineren Auflösung")
        elif -diff >= 0.25 * max(stat["ICON-D2"][1], 0.1):
            out.append("ICON-EU war klar besser als ICON-D2, obwohl gröber. Das spricht eher für einen anderen Startzustand oder Zufall bei lokalen Ereignissen als für einen Auflösungsvorteil")
    return out


def analysiere(werte, stationen, tage, lage=None):
    """werte[modell][g][tag] = [[i, vh, ob], ...]; stationen[i] = [id,name,land,lat,lon,hoehe,..]"""
    if lage is None:
        lage = lade_lage()
    texte = {}
    # typische Stationszahl je Tag (Median), um unvollständige Tage zu erkennen
    zahlen = sorted(max((len({i for i, _, _ in werte[mo][g].get(t, [])}) for mo in werte for g in werte[mo]), default=0) for t in tage)
    n_typisch = zahlen[len(zahlen) // 2] if zahlen else 0
    for tag in tage:
        teile = []
        obs = {}
        for mo in werte:
            for g, ts in werte[mo].items():
                for i, vh, ob in ts.get(tag, []):
                    obs.setdefault(g, {})[i] = ob
        if not obs:
            continue
        # Unvollständiger Tag? (DWD liefert die Tageswerte des Vortags nach und nach)
        n_tag = max(len(v) for v in obs.values())
        if n_tag < 0.6 * n_typisch:
            teile.append(f'<p class="note"><b>Vorläufig:</b> Für diesen Tag liegen erst Messungen von {n_tag} Stationen vor '
                         f'(sonst etwa {n_typisch}). Der DWD liefert die Tageswerte nach und nach, die Analyse wird im Lauf des Tages vervollständigt.</p>')
        m = lage_merkmale(lage.get(tag, {}))
        absatz = lage_absatz(lage.get(tag, {}), m)
        if absatz:
            teile.append(absatz)
        mess = []
        if "tmax" in obs:
            mess.append(f"Höchstwerte im Mittel {u(mean(obs['tmax'].values()))} °C")
        if "tmin" in obs:
            frost = sum(1 for v in obs["tmin"].values() if v < 0) / len(obs["tmin"])
            mess.append(f"Tiefstwerte im Mittel {u(mean(obs['tmin'].values()))} °C" + (f", Frost an {round(frost * 100)} % der Stationen" if frost >= 0.1 else ""))
        nass = None
        if "rr" in obs:
            nass = sum(1 for v in obs["rr"].values() if v >= 1) / len(obs["rr"])
            imax = max(obs["rr"], key=obs["rr"].get)
            mess.append(f"Niederschlag ≥ 1 mm an {round(nass * 100)} % der Stationen" + (f", am meisten in {stationen[imax][1]} ({u(obs['rr'][imax])} mm)" if obs["rr"][imax] >= 5 else ""))
        sonne = mean(obs["sd"].values()) if obs.get("sd") else None
        if sonne is not None:
            mess.append(f"Sonne im Mittel {u(sonne)} h")
        if obs.get("fx"):
            ifx = max(obs["fx"], key=obs["fx"].get)
            mess.append(f"stärkste Böe {u(obs['fx'][ifx])} m/s ({stationen[ifx][1]})")
        teile.append("<p><b>Wetter laut Messung:</b> " + "; ".join(mess) + ".</p>")

        for g in REIHENFOLGE:
            modelle = [mo for mo in werte if werte[mo].get(g, {}).get(tag)]
            if len(modelle) < 2:
                continue
            sets = [{i for i, _, _ in werte[mo][g][tag]} for mo in modelle]
            gemeinsam = set.intersection(*sets)
            if len(gemeinsam) < 20:
                continue
            stat, fehler = {}, {}
            for mo in modelle:
                d = {i: ob - vh for i, vh, ob in werte[mo][g][tag] if i in gemeinsam}
                fehler[mo] = d
                stat[mo] = (mean(d.values()), mean(abs(x) for x in d.values()))
            rang = sorted(modelle, key=lambda x: stat[x][1])
            best, schlecht = rang[0], rang[-1]
            e = EINHEIT[g]
            satz = (f"<p><b>{NAMEN[g]}:</b> am besten <b>{best}</b> (MAE {u(stat[best][1], 2)} {e}, Bias {z(-stat[best][0], 2)}), "
                    f"am schwächsten {schlecht} (MAE {u(stat[schlecht][1], 2)} {e}, Bias {z(-stat[schlecht][0], 2)}). ")
            if len(rang) > 2:
                satz += "Reihenfolge: " + " · ".join(rang) + ". "
            if stat[schlecht][1] - stat[best][1] < 0.1 * max(stat[best][1], 0.05):
                satz += "Die Modelle lagen sehr dicht beieinander, die Reihenfolge ist hier kaum aussagekräftig. "
            gruende = gruende_lage(g, stat, modelle, best, schlecht, m, sonne)
            # Höheneffekt (Inversion)
            hoch = [i for i in gemeinsam if stationen[i][5] >= 800]
            tief = [i for i in gemeinsam if stationen[i][5] < 300]
            if g in ("tmax", "tmin", "tmit") and len(hoch) >= 5 and len(tief) >= 20:
                dh = mean(mean(fehler[mo][i] for i in hoch) - mean(fehler[mo][i] for i in tief) for mo in modelle)
                if abs(dh) >= 1.0:
                    gruende.append(f"Auffälliger Höhenunterschied: An Bergstationen (≥ 800 m) lag die Vorhersage im Mittel {u(abs(dh))} K "
                                   f"{'zu kalt' if dh > 0 else 'zu warm'} gegenüber dem Flachland. " + (
                                       ("Das passt zur Inversion: oben milde Luft, in den Niederungen Kaltluft oder Nebel, und diese Schichtung haben die Modelle zu schwach abgebildet"
                                        if m.get("inversion") or not m else "Auf den Bergen war die Luft milder als vorhergesagt, die Modelle hatten die Temperatur in der Höhe zu niedrig")
                                       if dh > 0 else "Die Kaltluft in der Höhe war kräftiger als vorhergesagt"))
            gruende += gruende_modelle(g, stat, rang, m)
            # Region des schwächsten Modells
            bl_f = {}
            for i, x in fehler[schlecht].items():
                bl_f.setdefault(BL_KURZ.get(stationen[i][2], stationen[i][2]), []).append(abs(x))
            bl_f = {k: mean(v) for k, v in bl_f.items() if len(v) >= 5}
            if bl_f:
                k = max(bl_f, key=bl_f.get)
                if bl_f[k] >= 1.5 * stat[schlecht][1]:
                    gruende.append(f"{schlecht} hatte die größten Fehler in {k} (MAE {u(bl_f[k], 2)} {e})")
            if g == "rr" and nass is not None and nass < 0.1:
                gruende = ["Kaum Niederschlag, deshalb sind die Unterschiede zwischen den Modellen hier wenig aussagekräftig"]
            if gruende:
                satz += " ".join(x[0].upper() + x[1:].rstrip(".") + "." for x in gruende)
            satz += "</p>"
            teile.append(satz)
        teile.append('<p class="note">Bias = Vorhersage minus Messung: positiv heißt zu warm, zu nass, zu windig oder zu sonnig vorhergesagt, negativ das Gegenteil.</p>')
        teile.append('<p class="note">Automatisch erzeugt nach festen meteorologischen Regeln. Grundlage sind die '
                     'Verifikationsdaten und im Hintergrund frei verfügbare Analysen (Bodendruck- und Höhenfelder, '
                     'Bewölkung, EUMETSAT-Satellitenstrahlung über Open-Meteo). Die Begründungen sind Hinweise, keine Gewissheit.</p>')
        # Anzeigename: intern heißt das Modell MOSMIX, auf der Seite DWD-MOSMIX
        texte[tag] = re.sub(r"(?<!DWD-)MOSMIX", "DWD-MOSMIX", "".join(teile))
    return texte
