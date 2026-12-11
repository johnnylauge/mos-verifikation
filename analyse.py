"""
Regelbasierte Tagesanalyse: Welches Modell war bei welcher Größe am besten,
und welche Hinweise auf die Ursache liefern die Daten (Wetterlage, Höhe, Region)?

Erzeugt je Tag einen kurzen HTML-Text. Keine KI, nur feste Regeln auf den
Verifikationsdaten. Die "Warum"-Sätze sind Hinweise aus Mustern, keine Gewissheit.
"""
from statistics import mean

BL_KURZ = {'Baden-Württemberg': 'BW', 'Bayern': 'BY', 'Berlin': 'BE', 'Brandenburg': 'BB', 'Bremen': 'HB',
           'Hamburg': 'HH', 'Hessen': 'HE', 'Mecklenburg-Vorpommern': 'MV', 'Niedersachsen': 'NI',
           'Nordrhein-Westfalen': 'NW', 'Rheinland-Pfalz': 'RP', 'Saarland': 'SL', 'Sachsen': 'SN',
           'Sachsen-Anhalt': 'ST', 'Schleswig-Holstein': 'SH', 'Thüringen': 'TH'}
NAMEN = {"tmax": "Höchsttemperatur", "tmin": "Tiefsttemperatur", "tmit": "Tagesmittel",
         "rr": "Niederschlag", "fx": "Böen", "ff": "Mittelwind", "sd": "Sonnenscheindauer"}
EINHEIT = {"tmax": "K", "tmin": "K", "tmit": "K", "rr": "mm", "fx": "m/s", "ff": "m/s", "sd": "h"}
REIHENFOLGE = ["tmax", "tmin", "rr", "fx", "tmit", "ff", "sd"]


def z(x, n=1):
    s = f"{abs(x):.{n}f}".replace(".", ",")
    return ("+" if x > 0 else "−" if x < 0 else "±") + s


def u(x, n=1):
    return f"{x:.{n}f}".replace(".", ",")


def analysiere(werte, stationen, tage):
    """werte[modell][g][tag] = [[i, vh, ob], ...]; stationen[i] = [id,name,land,lat,lon,hoehe,..]"""
    texte = {}
    for tag in tage:
        teile = []
        # --- Wetterlage aus den Messungen (beliebiges Modell liefert die Messwerte)
        obs = {}
        for m in werte:
            for g, ts in werte[m].items():
                for i, vh, ob in ts.get(tag, []):
                    obs.setdefault(g, {})[i] = ob
        if not obs:
            continue
        lage = []
        if "tmax" in obs:
            lage.append(f"Höchstwerte im Mittel {u(mean(obs['tmax'].values()))} °C")
        if "tmin" in obs:
            frost = sum(1 for v in obs["tmin"].values() if v < 0) / len(obs["tmin"])
            lage.append(f"Tiefstwerte im Mittel {u(mean(obs['tmin'].values()))} °C" + (f", Frost an {round(frost * 100)} % der Stationen" if frost >= 0.1 else ""))
        nass = None
        if "rr" in obs:
            nass = sum(1 for v in obs["rr"].values() if v >= 1) / len(obs["rr"])
            imax = max(obs["rr"], key=obs["rr"].get)
            lage.append(f"Niederschlag ≥ 1 mm an {round(nass * 100)} % der Stationen" + (f", am meisten in {stationen[imax][1]} ({u(obs['rr'][imax])} mm)" if obs["rr"][imax] >= 5 else ""))
        sonne = mean(obs["sd"].values()) if obs.get("sd") else None
        if sonne is not None:
            lage.append(f"Sonne im Mittel {u(sonne)} h")
        wind = max(obs["fx"].values()) if obs.get("fx") else None
        if wind is not None:
            lage.append(f"stärkste Böe {u(wind)} m/s")
        teile.append("<p><b>Wetter laut Messung:</b> " + "; ".join(lage) + ".</p>")

        for g in REIHENFOLGE:
            modelle = [m for m in werte if werte[m].get(g, {}).get(tag)]
            if len(modelle) < 2:
                continue
            # gemeinsame Stationen
            sets = [{i for i, _, _ in werte[m][g][tag]} for m in modelle]
            gemeinsam = set.intersection(*sets)
            if len(gemeinsam) < 20:
                continue
            stat = {}
            fehler = {}
            for m in modelle:
                d = {i: ob - vh for i, vh, ob in werte[m][g][tag] if i in gemeinsam}
                fehler[m] = d
                stat[m] = (mean(d.values()), mean(abs(x) for x in d.values()))
            rang = sorted(modelle, key=lambda m: stat[m][1])
            best, schlecht = rang[0], rang[-1]
            e = EINHEIT[g]
            satz = (f"<p><b>{NAMEN[g]}:</b> am besten <b>{best}</b> (MAE {u(stat[best][1], 2)} {e}, Bias {z(stat[best][0], 2)}), "
                    f"am schwächsten {schlecht} (MAE {u(stat[schlecht][1], 2)} {e}, Bias {z(stat[schlecht][0], 2)}). ")
            if len(rang) > 2:
                satz += "Reihenfolge: " + " · ".join(rang) + ". "
            gruende = []
            # gemeinsamer Bias aller Modelle -> Wetterlage
            alle_bias = mean(stat[m][0] for m in modelle)
            schwelle = {"K": 0.7, "mm": 0.8, "m/s": 1.0, "h": 0.8}[e]
            if abs(alle_bias) >= schwelle:
                richtung = "höher" if alle_bias > 0 else "niedriger"
                gruende.append(f"Alle Modelle lagen in dieselbe Richtung daneben (Messung im Mittel {z(alle_bias)} {e}, also {richtung} als vorhergesagt). Das spricht für eine Wetterlage, die alle Modelle ähnlich falsch eingeschätzt haben")
                if g == "tmin" and alle_bias < 0:
                    ff = mean(obs["ff"].values()) if obs.get("ff") else None
                    gruende.append("Typisch für eine klare" + (", windschwache" if ff is not None and ff < 3 else "") + " Nacht mit starker Ausstrahlung, in der es am Boden kälter wird als die Modelle annehmen")
                if g == "tmin" and alle_bias > 0:
                    gruende.append("vermutlich mehr Wolken oder Wind in der Nacht als erwartet, was die Abkühlung gebremst hat")
                if g == "tmax" and alle_bias < 0:
                    gruende.append("möglicherweise Nebel, Hochnebel oder dichtere Bewölkung, die die Erwärmung gebremst hat" + (f" (nur {u(sonne)} h Sonne)" if sonne is not None and sonne < 2 else ""))
                if g == "tmax" and alle_bias > 0:
                    gruende.append("vermutlich mehr Sonne oder schnellere Auflösung von Nebel als vorhergesagt")
                if g == "rr" and alle_bias < 0:
                    gruende.append("Niederschlag fiel schwächer aus oder zog an vielen Stationen vorbei")
                if g == "rr" and alle_bias > 0:
                    gruende.append("Niederschlag war ergiebiger als vorhergesagt, oft bei Schauern oder Staulagen")
            # Höheneffekt
            hoch = [i for i in gemeinsam if stationen[i][5] >= 800]
            tief = [i for i in gemeinsam if stationen[i][5] < 300]
            if g in ("tmax", "tmin", "tmit") and len(hoch) >= 5 and len(tief) >= 20:
                dh = mean(mean(fehler[m][i] for i in hoch) - mean(fehler[m][i] for i in tief) for m in modelle)
                if abs(dh) >= 1.0:
                    gruende.append(f"Auffälliger Höhenunterschied: An Bergstationen (≥ 800 m) lag die Messung im Mittel {z(dh)} K "
                                   f"anders als im Flachland. Das deutet auf eine Inversion hin, also {'warme Luft oben und kalte Luft in den Tälern' if dh > 0 else 'kalte Luft in der Höhe'}, die die Modelle nicht richtig abgebildet haben")
            # Region des besten / schwächsten Modells
            bl_f = {}
            for i, x in fehler[schlecht].items():
                bl_f.setdefault(BL_KURZ.get(stationen[i][2], stationen[i][2]), []).append(abs(x))
            bl_f = {k: mean(v) for k, v in bl_f.items() if len(v) >= 5}
            if bl_f:
                k = max(bl_f, key=bl_f.get)
                if bl_f[k] >= 1.5 * stat[schlecht][1]:
                    gruende.append(f"{schlecht} hatte die größten Fehler in {k} (MAE {u(bl_f[k], 2)} {e})")
            # MOS gegen Rohmodell
            if "MOSMIX" in stat and "ICON-D2" in stat and g in ("tmax", "tmin"):
                diff = stat["ICON-D2"][1] - stat["MOSMIX"][1]
                if diff >= 0.3:
                    gruende.append(f"MOSMIX war um {u(diff, 2)} K besser als das reine ICON-D2. Die statistische Korrektur (MOS) gleicht bekannte Modellfehler aus, etwa an Stationen in Tälern oder an der Küste")
                elif diff <= -0.3:
                    gruende.append(f"Das reine ICON-D2 war um {u(-diff, 2)} K besser als MOSMIX. Bei ungewöhnlichen Wetterlagen greift die MOS-Statistik weniger gut")
            if "ECMWF-AIFS" in stat and "ECMWF-IFS" in stat:
                diff = stat["ECMWF-IFS"][1] - stat["ECMWF-AIFS"][1]
                if abs(diff) >= 0.3 * max(stat["ECMWF-IFS"][1], 0.1):
                    gruende.append(f"Das KI-Modell AIFS war {'besser' if diff > 0 else 'schwächer'} als das klassische IFS (MAE {u(stat['ECMWF-AIFS'][1], 2)} gegenüber {u(stat['ECMWF-IFS'][1], 2)} {e})")
            if g == "rr" and nass is not None and nass < 0.1:
                gruende.append("Kaum Niederschlag, deshalb sind die Unterschiede zwischen den Modellen hier wenig aussagekräftig")
            if gruende:
                satz += " ".join(x[0].upper() + x[1:].rstrip(".") + "." for x in gruende)
            satz += "</p>"
            teile.append(satz)
        teile.append('<p class="note">Automatisch erzeugt nach festen Regeln aus den Verifikationsdaten. '
                     'Die Begründungen sind Hinweise aus Mustern in den Daten, keine Wetterlagenanalyse.</p>')
        texte[tag] = "".join(teile)
    return texte
