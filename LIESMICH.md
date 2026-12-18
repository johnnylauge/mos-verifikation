# Verifikation: DWD MOSMIX, ICON-D2, ICON-EU, Globalmodelle und Lauge-MOS gegen Messungen

Webseite: https://johnnylauge.github.io/mos-verifikation/

- `sammle_mosmix.py` lädt den MOSMIX_L-Lauf von 09 UTC von opendata.dwd.de, nur Punkte im Umkreis
  von 3,5 km um aktive DWD-Klimastationen, 48 h Vorlauf, und speichert ihn in `daten/mosmix/`.
  MOSMIX hat kein Archiv (der DWD hält etwa 2 Tage vor), deshalb läuft das täglich per GitHub Action.
  Zusätzlich landen alle MOSMIX_L-Punkte in Deutschland (Umriss aus bl_paths.json, ohne Nachbarländer; auch Orte ohne Messstation, z. B. Tübingen)
  in `daten/mosmix_orte/` (`MOSMIX_L_{lauf}.csv.gz`, nur die 3 neuesten Läufe, Punktliste `orte.csv`). Für
  Ortsprognosen ohne Lauge-MOS ist dieser Punkt erste Wahl (Johnny 17.12.); die Verifikation nutzt ihn nicht.
- `sammle_icon.py` lädt den 06-UTC-Lauf von ICON-D2 und ICON-EU (opendata.dwd.de/weather/nwp/v1, ca. 24 h
  vorgehalten) und speichert Stundenwerte am nächsten Gitterpunkt jeder DWD-Klimastation in `daten/icon-d2/`
  bzw. `daten/icon-eu/` (benötigt numpy und eccodes). Temperatur wird mit 0,65 K/100 m höhenkorrigiert.
- Sonnenscheindauer wird gegen DUETT (DWD, Satellit + Boden, Pseudo-Stationswerte) geprüft.
- `sammle_openmeteo.py` lädt ECMWF IFS, ECMWF AIFS (KI), GFS und UKMO über die Open-Meteo Previous Runs API
  (Wert 24, 48 und 72 h vor Gültigkeit, nicht-kommerziell frei) als Tageswerte nach `daten/openmeteo/`, `openmeteo_t2/`, `openmeteo_t3/`.
  Seit 18.12.2026 (Kontingent, Johnny) übernimmt es Vorlauf 1–3 aus dem eigenen festen Eingang des Lauge-MOS
  (`daten/lauge/eingang/<Abruftag>.csv.gz` + `stunden_<Abruftag>.json.gz`, 00-UTC-Läufe, abgerufen ab 08 UTC,
  Vorlauf = Tag − Abruftag, so wie das Lauge-MOS sie live nutzt; echte Tx/Tn der Modelle, die sie liefern, kommen
  im festen Abruf mit). Previous Runs nur noch für Tage, deren Abruf fehlt oder für weniger als 90 % der Stationen
  alle vier Modelle hat, und für das Nachladen. Spart ~3.000 Einheiten am Tag (voll ab 21.12.). Abgleich 12.–16.12.
  Eingang gegen Previous Runs (528 Stationen): mittlere Abweichung Tmax/Tmin meist unter 0,2 K, MAE 0,2–0,5 K
  (andere Laufzeit), beim Niederschlag 0,3–1,4 mm.
  `luecken_aus_eingang` ergänzt bei jedem Lauf ohne Abruf den laufenden Tag (und Lücken der letzten 4 Tage) aus
  dem Eingang, auch AROME/ALADIN (`<Abruftag>_arome/_aladin.csv.gz`). So stehen alle Modelle schon in der frühen
  Verifikation um 06/18 UTC (Johnny 17.12.), nicht erst nach dem Abruf am Folgetag.
  Vorlauf 2 und 3 werden in Etappen von 26 Tagen pro Tag bis 90 Tage zurück nachgeholt (Tageslimit). Rückwirkend: Action
  manuell mit `backfill_tage` starten.
- `verifiziere.py` holt die DWD-Tageswerte (KL, recent, ca. 500 Tage Archiv), ordnet Stationen über
  Koordinaten zu (max. 3 km, 100 m Höhenunterschied), bildet Messung minus Vorhersage (negativ = kälter/weniger als vorhergesagt) und schreibt
  `daten/verifikation.csv`, `karte.html` und `docs/index.html` (Webseite).
- `lauge_mos.py` (Lauge-MOS, eigenes Multi-Modell-MOS, wird von `verifiziere.py` aufgerufen): korrigiert jedes Modell
  um seinen Bias der letzten Wochen (je Station, zum bundesweiten Wert geschrumpft), gewichtet mit 1/MSE und
  korrigiert danach mit Gradient Boosting je nach Lage. Die Großwetterlage (`daten/wetterlage/`) wird nur genutzt,
  wenn sie in den letzten 30 Tagen geholfen hat. Gelernt wird nur aus Messungen bis D-2, kein Blick in die Zukunft.
  Vorlauf 1, 2 und 3 Tage getrennt (`daten/lauge/`, `tag2/`, `tag3/`), dazu Niederschlagswahrscheinlichkeit und
  eine Vorhersagetabelle (Berlin-Dahlem, Freiburg, Frankfurt, Köln/Bonn, Kiel) mit Wettersymbol unten auf der Seite.
  Für die nächsten 3 Tage werden einmal täglich die aktuellen Läufe von IFS/AIFS/GFS/UKMO über Open-Meteo geholt
  (ca. 1000 Einheiten). Benötigt numpy und scikit-learn.
- `hinweise.txt`: eigene Vorgaben für Lauge-MOS (z. B. `2026-12-12: tmin ICON-D2 stärker`). Lauge-MOS rechnet
  mit und ohne Hinweis, die Webseite zeigt, ob der Hinweis geholfen hat. Ein Commit auf diese Datei startet die Action.
- `.github/workflows/sammeln.yml`: täglich 10:47, 13:17 und 19:17 UTC, auch manuell startbar.
- `taeglich.bat`: dasselbe lokal unter Windows.

Ein Lauf vom Tag D-1 wird mit den Messungen von Tag D verglichen. Messungen für Tag D sind meist am
Morgen von D+1 da. Sammeln und Verifikation brauchen nur die Python-Standardbibliothek, ICON zusätzlich numpy/eccodes, Lauge-MOS numpy/scikit-learn.

Definitionen: Tmax = MOSMIX TX (06–18 UTC) gegen TXK; Tmin = TN (18–06 UTC) gegen TNK;
Tagesmittel = Mittel TTT gegen TMK; Niederschlag = RRdc 00–00 UTC gegen die Summe der DWD-Stundenwerte (`sammle_rr24.py`, bis 20.12.2026 06–06 UTC gegen RSK);
Böe = Max. FX1 gegen FX; Wind = Mittel FF gegen FM; Sonne = Summe SunD1 gegen SDK.

## Wetterturnier Berlin (turnier.py)

Tipp für das Berliner Wetterturnier (wetterturnier.de), alle 12 Parameter für Samstag und Sonntag.
Gerechnet wird für Berlin-Dahlem und Potsdam getrennt; der Tipp ist die Mitte (ein Wert zwischen
beiden Messungen zählt voll). Quellen: DWD-MOSMIX (Einzelstationsdateien, jeder Lauf wird in
daten/turnier/mosmix/ gesammelt), Open-Meteo (ICON-D2, ICON-EU, ECMWF-IFS/AIFS, GFS, UKMO, Météo-France,
KNMI) und die Tageswerte des Lauge-MOS. Je Modell und Station Bias-Korrektur und 1/MSE-Gewichte
aus den letzten 90 Tagen gegen die DWD-Stunden- und 10-Minuten-Messungen.
Gerechnet wird nur freitags: ab 12 UTC der erste Tipp, ab 14 UTC ein Update (Abgabe 15 UTC).
An den übrigen Tagen werden nur die MOSMIX-Läufe als Lernmaterial gesammelt. Ergebnis: daten/turnier/tipp_<Samstag>.json und auf der Seite ganz unten.
Probelauf an anderen Tagen: TURNIER_TEST=1 python turnier.py

## Seiten

- `index.html`, **Verifikation**: Karte und Tabellen mit Vorhersage minus Messung (seit 17.12.2026 auf Johnnys Wunsch: rot = Vorhersage zu warm/zu hoch, blau = zu kalt/zu niedrig; die Dateien unter `d/` speichern weiter Vorhersage und Messung, das Vorzeichen dreht erst die Seite). Beide Seiten zeigen neben dem Titel „Letztes Update“ (Verifikation: `erstellt` aus meta.json, Vorhersage: `stand` aus vorhersage.json).
- `vorhersage.html`, **Vorhersage**:
  - Lauge-MOS-Karte für die nächsten 72 Stunden in 12-Stunden-Schritten. Tagsüber (06–18 UTC) zeigt sie Tmax, Niederschlag, Wahrscheinlichkeit, Sonne, Böe und Wind, nachts (18–06 UTC) Tmin und Niederschlag.
  - Darunter stehen die Vorhersagetabelle für 5 Orte und der Wetterturnier-Tipp.
  - Den Tagesniederschlag (00–00 UTC, bis 20.12.2026 06–06 UTC) teilt `lauge_mos.prognose_karte` nach den 6-h-Anteilen im neuesten DWD-MOSMIX-Lauf auf Tag (06–18 UTC) und Nacht (18–06 UTC: 18–24 UTC vom Vortag, 00–06 UTC vom Tag) auf. Die Eingriffskarte zeigt die Tagessumme (`rr24` im Schritt).
  - Daten: `_site/d/vorhersage.json`.

## Johnnys Wetterregeln (Bodenwind, Front, Inversion)

`sammle_stroemung.py` holt einmal am Tag von ECMWF IFS (Open-Meteo) auf einem groben Gitter über Deutschland den 10-m-Wind und Luftdruck (Tagesmittel) sowie tiefe Wolken (06–15 UTC) für Vorlauf 1 bis 3 Tage (`daten/stroemung/stroemung.json`, beim ersten Lauf 90 Tage rückwirkend). Lauge-MOS rechnet damit eine dritte Variante der Lernstufe und nimmt sie nur, wenn sie in den letzten 30 Tagen um mindestens 1 % besser war. Die Merkmale folgen Johnnys Erfahrung:

- Kälte bei Wind aus Ost bis Südsüdost: kälter als manche Modelle; milder erst mit Südwest bis West.
- Auflebender Südwestwind, Druckfall (Frontvorderseite): oft wärmer als die Modelle.
- Inversion mit zähem Nebel oder Hochnebel (schwacher Wind, kleine Tagesspanne, tiefe Wolken), besonders in Niederungen (Station tiefer als ihre Umgebung im Umkreis von 30 km): ICON-D2, ICON-EU und UKMO liegen bei der Temperatur meist besser.

Der Lauf schreibt dazu Prüfzahlen ins Log und in `info.json` (`stroemung_check`, `inversion_check`).

## Updates um 00, 06, 12 und 18 UTC

Die verifizierte Lauge-Prognose bleibt bei festen Eingängen (DWD-MOSMIX 09 UTC, ICON 06 UTC, Open-Meteo einmal am Tag), damit der Vergleich mit den anderen Modellen fair bleibt. Zusätzlich rechnet Lauge-MOS viermal am Tag (Termine 00, 06, 12, 18 UTC; der 06-UTC-Termin ab 08 UTC) eine aktualisierte Prognose mit dem neuesten DWD-Lauf aus MOSMIX_S (stündlich gerechnet, etwa 45 Minuten nach der vollen Stunde auf opendata; weniger Elemente als MOSMIX_L, nur als Gesamtdatei aller Stationen, `MOS_PRODUKT=S` in `sammle_mosmix.py`) und den neuesten Läufen von ECMWF IFS, AIFS, GFS und UKMO. Sie erscheint auf der Vorhersageseite (Karte, Tabelle) und liegt in `daten/lauge/aktuell/tag1–3.csv.gz`. ICON bleibt aus Kontingentgründen beim 06-UTC-Lauf. Open-Meteo: etwa 1050 Einheiten je Update; der 06-UTC-Abruf ersetzt den bisherigen täglichen Abruf.

## Regional

Hinweise in `hinweise.txt` lassen sich mit Bundesland-Kürzeln begrenzen (`2026-12-21: tmin ICON-D2 stärker in BB MV`); die Hinweis-Bilanz vergleicht dann nur die betroffenen Stationen. Die Prüfung von Johnnys Wetterregeln steht in `info.json` zusätzlich je Region (`stroemung_check_region`, `inversion_check_region`): Nord (ab 52,5° N), Süd (unter 49,8° N), dazwischen Ost (ab 11° O) und West, außerdem Niederung (unter 200 m) und Bergland (ab 500 m).

## Bremse für die Temperatur

Bei Tmax, Tmin und Tagesmittel darf die Lernstufe höchstens 0,75 K + 0,75 × Modellstreuung vom bias-korrigierten Modellmittel abweichen. Sind sich die Modelle einig, bleibt Lauge-MOS also nah an ihnen. Rückwärtstest 1.10.–11.12.: Tmin-MAE 1,359 → 1,349 K, Fehler über 3 K von 8,3 % auf 7,9 %. Abschalten mit `LAUGE_BREMSE=aus`.

## Unsicherheit (Modellstreuung)

Lauge-MOS speichert je Station die gewichtete Streuung der bias-korrigierten Modelle um ihr Mittel (`streu_tmax`, `streu_tmin`). Die Vorhersagekarte zeigt sie als Größe „Unsicherheit: Streuung der Modelle“ in K: Wo die Zahl hoch ist, liegen die Modelle auseinander und ein genauerer Blick auf Lage und Modellleistung lohnt sich. Eine zusätzliche Kurzbilanz der letzten Tage (`LAUGE_KURZ=1`) ist eingebaut, aber aus, weil sie im Test Oktober bis Dezember nicht geholfen hat.

## Lauge-MOS stündlich (Temperatur)

Lokalmodelle stündlich (Johnny 17.12.2026): `sammle_arome.py` speichert bei jedem AROME/ALADIN-Abruf die Stundenwerte mit, ohne Mehrkosten. Ablage: `daten/stunden/lokal/L1/` (Temperatur), `lokal_rr`, `lokal_ff`, `lokal_fx`, `lokal_sd` (je `station;stunde;AROME;ALADIN`, Vorlauf 1). Die Stundentemperaturen der letzten 42 Tage lädt `lauge_stunden.nachladen_lokal` in 14-Tage-Etappen nach (~530 Einheiten je Etappe, höchstens eine am Tag). Ins Stundenmodell gehen AROME und ALADIN erst mit `LAUGE_STUNDEN_LOKAL=1` ein, nach einem Rücktest.

`lauge_stunden.py` lernt die Temperatur stündlich: Eingänge sind DWD-MOSMIX (TTT, 09-UTC-Lauf) und ECMWF IFS, AIFS, GFS, UKMO (Open-Meteo Previous Runs, Stundenwerte in `daten/stunden/om/L1–3/`, beim normalen Tagesabruf mitgespeichert und 90 Tage in Etappen nachgeladen), Ziel sind die stündlichen DWD-Messungen (CDC hourly air_temperature, im Actions-Cache). Stufe 1 korrigiert den Bias je Modell, Station und 3-h-Tageszeit. Stufe 2 lernt den Restfehler auf drei Grundlagen (Mittel mit Gewichten 1/MSE, „scharf“ mit 1/MSE³, MOSMIX selbst); die im Prüfzeitraum beste liefert die Prognose. Gelernt wird mit Tagesgang, Streuung, Modellabweichungen, Station und den Lauge-Tageswerten. Für den Zieltag nimmt es statt des 09-UTC-Laufs vom Vortag den neuesten MOSMIX_S-Lauf. Gerechnet wird bei jedem Update (00/06/12/18 UTC); die Prognose erscheint im Stundenverlauf der Vorhersagekarte, Prüfzahlen in `daten/lauge/stunden/info.json`, dort auch der Fehler-Tagesgang je Modell und UTC-Stunde (`mae_h`, `bias_h` = Messung minus Vorhersage). Die Verifikationsseite zeigt ihn im Abschnitt Lauge-MOS als Diagramm.

Alle Open-Meteo-Abrufe buchen ihre Einheiten vorher in `daten/openmeteo_einheiten.json` (Tagesbudget 9500) und lassen sich aus, wenn es nicht reicht; weniger wichtige Abrufe halten Platz für die Updates und den täglichen Abruf frei.

## Eingriffe per Fläche (Lauge-MOS⁺)
Auf der Vorhersageseite unter „Eingreifen“: Fläche auf der Karte zeichnen, Größe, Tage und
optional die Höhenlage (ab/bis m) wählen, dann den Mittelwert der Fläche per Regler hoch- oder
runterziehen oder ein Modell stärker/schwächer/nur/ohne nehmen, Begründung eintragen.
„Anpassung übernehmen“ legt die Anpassung in eine Sammlung (bleibt im Browser gespeichert), die Seite
fragt dann „Weitere Anpassung?“. Erst bei „Nein“ öffnet sie ein einziges vorausgefülltes Issue
(„Eingriff: …“ bzw. „Eingriffe: n Anpassungen“ mit `{"eingriffe": [...]}`). Auch Beenden, Annehmen und
Verwerfen aus dem Register landen in der Sammlung. Ist der Text für die Adresse zu lang, liegt er in der
Zwischenablage. Der Workflow `eingriff.yml` übernimmt nur Issues des Repo-Eigentümers, trägt alle
Eingriffe ganz oder gar nicht in `eingriffe.json` ein (`eingriff_uebernehmen.py`, IDs `{von}-{issue}-{k}`),
startet einmal die Neuberechnung und schließt das Issue.
Das Lauge-MOS rechnet mit und ohne Eingriffe/Hinweise: In der Verifikation heißt das reine MOS
„Lauge-MOS“, das mit Johnnys Eingriffen und Hinweisen „Lauge-MOS⁺“. `daten/lauge/eingriffe_bilanz.json`
bewertet jeden Eingriff je Tag (geholfen/geschadet/neutral). Lernen: Ein Eingriff, der geholfen hat,
wird halb so stark auf dieselben Stationen übertragen, wenn die ECMWF-Strömung im Gebiet ähnlich ist
(Windrichtung ±45°, Wind ±3 m/s, tiefe Wolken ±25 %), frühestens zwei Tage nach dem Vorbild
(kein Blick in die Zukunft). Schaden die Übertragungen öfter als sie helfen, wird das Vorbild verworfen.

## Bewölkung nach Stockwerken
Merkmal der Lernstufe (keine Zielgröße): Bedeckungsgrad gesamt, tief und mittelhoch/hoch,
Nacht 19–06 und Tag 07–18 UTC. Quellen: DWD-MOSMIX (N, Nl, Nm, Nh), ICON-D2/EU (CLCT, CLCL, CLCM,
CLCH, dreistündlich) und ECMWF-IFS, GFS, UKMO über Open-Meteo auf dem 56-Punkte-Gitter
(`sammle_wolken.py`, `daten/wolken/wolken.json`). Die Lernstufe sieht Modellmittel, ICON und MOSMIX
getrennt. Hintergrund (Johnny): ICON trifft tiefe Wolken bei Inversion oft gut, mittelhohe/hohe
Wolken werden gern überschätzt. MOSMIX- und ICON-Wolken gibt es erst ab Dezember 2026.

## Wolken setzen (Eingriff)
Art „Wolken setzen“ in der Eingriffskarte: tiefe oder mittelhohe/hohe Wolken (%) für Nacht oder Tag.
Die Wolkenmerkmale der Lernstufe werden im Gebiet überschrieben (Temperatur folgt dem gelernten
Zusammenhang), die Sonne direkt: reines Lauge-MOS mal (100 − neue Tagesbedeckung)/(100 − alte), höchstens ×3.
Wolken-Eingriffe werden bewertet, aber nicht automatisch auf andere Tage übertragen.

## AROME (sammle_arome.py)
Météo-France AROME France über Open-Meteo, nur Vorlauf 1 (Johnnys Wunsch: ein Lauf am Tag).
Previous Runs nach daten/openmeteo/meteofrance_arome_france/, beim ersten Mal 90 Tage in Etappen;
Vorhersage für morgen einmal am Tag ab 08 UTC nach daten/lauge/eingang/JJJJ-MM-TT_arome.csv.gz.
~530 Einheiten am Tag. Nicht in den Updates (Kontingent) und nicht im Analysetext.

## Register und Passwort (Eingriffskarte)
Register (aufklappbar): laufende Eingriffe (ändern, beenden) und Vorschläge (annehmen, verwerfen); Abgelaufenes fällt raus.
Gelernte Übertragungen wirken nur nach Johnnys OK (`LAUGE_VORSCHLAG=ok`, Alternative `sofort`). Entscheidungen
stehen in eingriffe.json als `{"vorschlag", "tag", "entscheidung"}`, beendete Eingriffe tragen `"aufgehoben"`.
Passwort: GitHub-Secret `EINGRIFF_PASSWORT`; auf der Seite steht nur ein PBKDF2-Hash (300 000 Runden),
geprüft im Browser. Ohne Secret ist das Werkzeug offen. Wirksam werden Eingriffe ohnehin nur über Issues des Eigentümers.

## Tagesbilanz
verifiziere.py schreibt daten/lauge/tagesbilanz.json: je Tag (14 Tage), Größe und Region MAE/Bias aller Modelle
(Vorlauf 1) und die 12 größten Lauge-Fehler mit MOSMIX zum Vergleich.

## Ausgangslage (sammle_ist.py)
Johnny: „Die Ausgangslage muss gut erfasst werden. Sonst ist es suchen im Dunkeln.“
- Je Station und Tag: höchster Stundenwert 06–17 UTC, tiefster 00–08 UTC, Temperatur um 17 UTC. Quelle DWD, für den laufenden Tag die 10-Minuten-Werte „now“, für die Vortage die Stundenwerte „recent“. Ablage `daten/ist/JJJJ-MM.json` und `daten/ist/heute.json`.
- Schneehöhe vom Tag vor dem Ausgabetag aus den Tageswerten (KL, `SHK_TAG`).
- Lauge-MOS-Variante „ist“: Merkmale = Messung minus eigene Vorhersage für den Ausgabetag (Tx, Tn), Messung minus Vorhersage für den Zieltag, 17-UTC-Wert minus vorhergesagter Tiefstwert (nur Vorlauf 1), Schneehöhe. Sie konkurriert wie Wetterlage und Strömung: genutzt nur mit 1 % Vorsprung in den letzten 30 Tagen. Für vergangene Tage wird sie einmal nachgetragen, ohne die gespeicherten Endwerte zu ändern.
- Kein Blick in die Zukunft: Werte gibt es erst, wenn 17 bzw. 08 UTC gemessen ist; die feste Prognose für Tag D entsteht am Abend von D-1.

## DWD-Wettertexte (sammle_texte.py)
Johnny: synoptische Übersicht und Wetterberichte des DWD täglich mitnehmen, fürs Verständnis der Großwetterlage.
- Quelle opendata.dwd.de/weather/text_forecasts/txt/: SXDL31/SXDL33 (synoptische Übersicht Kurz-/Mittelfrist), VHDL…_DWOG (Vorhersage Deutschland). Kein Archiv beim DWD, deshalb bei jedem Lauf; jede Ausgabe einmal unter `daten/texte/JJJJ-MM/`, mit Quellenangabe.
- `daten/texte/stichworte.json`: je Ausgabe, wie oft Begriffe zur Lage vorkommen (Kaltfront, Trog, Hochnebel, Inversion, Glätte …). Erst für Wochenbilanz und Lagevergleich, noch kein Merkmal im Lauge-MOS.

## Temperaturkurve (Eingriff „kurve“)
Johnny: bei der Temperatur nicht zwischen Tx und Tn unterscheiden, sondern die Kurve (Mittel der ausgewählten Stationen) über die ganze Zeitachse für ausgewählte Stunden hoch- oder runterziehen.
- Seite: Größe „Temperatur (Stundenkurve)“. Diagramm aus `d/stunden.json` (Lauge-MOS-Stundenverlauf), waagerecht ziehen markiert Stunden, im Bereich senkrecht ziehen verschiebt sie; Ränder laufen über 3 Stunden (Kosinus) aus. Mehrere Bereiche möglich.
- Übergabe: `{"art": "kurve", "kurve": {"start": "JJJJ-MM-TTTHH" (UTC), "delta": [K je Stunde]}, "bereiche": [...]}`.
- Rechnung (`kurven_verschiebung`): je Station und Tag (00–23 UTC) mit der Stundenkurve des neuesten MOSMIX-Laufs vor dem Tag: Tx = Maximum der verschobenen Kurve minus altes Maximum, Tn ebenso mit dem Minimum, Tagesmittel = mittlere Verschiebung. Ohne Stundenkurve: Tx nach 11–15 UTC, Tn nach 03–07 UTC.
- Eingriffskarte zeigt an den Stationen Werte statt Punkte (Temperatur in den Farben der Vorhersagekarte; bei der Kurve zur gezeigten Stunde, geänderte Werte unterstrichen).

- Der laufende Tag (bis 00 UTC morgen) ist im Diagramm grau: dort gezogene Änderungen zeigt nur die Vorhersagekarte (Lauge-MOS⁺ für den heutigen Tagschritt, `anzeige_eingriffe`), die Wertung nutzt die am Vorabend festgeschriebene Prognose.

### Böe, Wind und Wahrscheinlichkeit je 12 h

Auf der Vorhersagekarte stehen Böe, mittlerer Wind und Niederschlagswahrscheinlichkeit wie der Niederschlag je 12 h (Tag 06–18 UTC, Nacht 18–06 UTC). Böe und Wind kommen aus dem an den Lauge-Tageswert angepassten Stundenverlauf (stärkste bzw. mittlere Stunde im Fenster). Die 24-h-Wahrscheinlichkeit des Tages wird nach dem Regenverlauf so auf Tag und Nacht aufgeteilt, dass beide zusammen wieder den 24-h-Wert ergeben. Die Sonnenscheindauer bleibt die Summe des ganzen Tages. Verifiziert und in der Eingriffskarte verändert werden weiter die Tageswerte (`tag24`).

### ALADIN (tschechischer Wetterdienst)

`sammle_aladin.py` holt das ALADIN des CHMI (Gebiet Mitteleuropa, 2,3 km, 4 Läufe am Tag, 72 h) über Open-Meteo, genau wie AROME mit Vorlauf 1: Previous Runs nach `daten/openmeteo/chmi_aladin_central_europe_2km/`, der Lauf für morgen nach `daten/lauge/eingang/JJJJ-MM-TT_aladin.csv.gz`. Das Gitter deckt ganz Deutschland ab (Sylt bis Bodensee nachgerechnet). Das österreichische ALADIN rechnet GeoSphere nicht mehr; sein Nachfolger C-LAEF reicht nur bis 51,5 °N.

### Eingriffe mit mehreren Flächen und Modellen

Auf der Eingriffskarte können mehrere Flächen gezeichnet und mehrere Modelle gewählt werden. Im Eingriff stehen dann `polygone` (alle Flächen) und `modelle` (alle Modelle); `polygon` und `modell` bleiben die ersten, damit ältere Einträge gleich gelesen werden. Bei „nur“ zählen alle gewählten Modelle, untereinander nach ihrer Güte gewichtet.

### Wolken-Bias (Test, noch aus)

Johnny (14.12., Frankfurt): unter geschlossener tiefer Wolkendecke strahlt es nachts kaum aus. `LAUGE_WOLKENBIAS=1` lernt den Bias je Modell getrennt für trübe und klare Nächte (Tage) und mischt ihn nach der vorhergesagten Bewölkung. Test 1.10.–10.12. (Stufe 1, Vorlauf 1): Tmin 1,484 → 1,496, Tmax 0,920 → 0,921, Tagesmittel 0,641 → 0,629. Tiefe Wolken gibt es rückwirkend erst seit Dezember, davor nur die Gesamtbedeckung, die fast jede Nacht „trüb“ nennt. Befund: In trüben Nächten liegt Tmin im Mittel 0,35 K zu kalt (klare Nächte −0,04 K). Neuer Test, sobald zwei bis drei Wochen tiefe Wolken vorliegen.

### Läufe auf der Vorhersagekarte (15.12.)
Das Update (00/06/12/18 UTC) schreibt `daten/lauge/aktuell/laeufe.json` (MOSMIX-Lauf, ICON-Lauf, Zeit des
Open-Meteo-Abrufs). Stundenverlauf und 12-h-Aufteilung nehmen genau diesen MOSMIX-Lauf; die Update-Läufe in
`daten/mosmix_aktuell/` liegen im Actions-Cache (vorher fehlten sie zwischen den Updates, dann wurde der
L-09-Lauf vom Vortag genommen). Die Seite nennt die Läufe unter der Karte und im Mouseover.
Die feste (verifizierte) Prognose für Tag D nutzt weiter MOSMIX_L 09 UTC von D-1, wie die MOSMIX-Verifikation.

### Gipfelgruppe (15.12.)
Johnny: auf freien Gipfeln bestimmt nachts die Luftmasse die Temperatur, Lauge kühlte dort zu stark aus
(Nov.–10.12.: Tmin +0,5 K, Tmax +0,8 K Messung minus Lauge). 15 Gipfel-/Kammstationen (`GIPFEL` in
lauge_mos.py, ohne Tal- und Muldenlagen) schrumpfen Bias und MSE zum Gipfelwert statt zum bundesweiten.
Stufe-1-Test 1.10.–10.12., nur Gipfel: Tmin 1,723 -> 1,679, Tmax 1,345 -> 1,329, Tmit 1,034 -> 1,101,
Wind 1,641 -> 1,519, Böe 2,703 -> 2,351 m/s; übrige Stationen unverändert. Abschalten: LAUGE_GIPFEL=0.

### Tmax/Tmin im Fenster 06–18 / 18–06 UTC (15.12.)
Johnny entschied, dass das Lauge-MOS Tmax und Tmin auf die Fenster lernt, die auch MOSMIX, Karte und Turnier
meinen (Messung: sammle_txtn.py, tx12/tn12; wo sie fehlt, der Tageswert). Stufe-1-Test 15.10.–10.12.
gegen die Fenster: Tn 1,396 -> 1,122 K (Bias +0,89 -> +0,11), Tx 0,918 -> 0,898 K. Abschalten: LAUGE_FENSTER=0.
Schon feste Tage bleiben, wie sie sind; die Umstellung wirkt ab den nächsten gerechneten Tagen.

### Sicht und Nebel aus MOSMIX (15.12.)
Für Ortsprognosen (Nebel oder Hochnebel) speichert sammle_mosmix.py zusätzlich `VV` (Sichtweite in m) und `wwM`
(Nebelwahrscheinlichkeit in %) je Stunde, in daten/mosmix/MOSMIX_L_*.csv.gz und den Update-Läufen (MOSMIX_S).
Seit 17.12.2026 auch `DD` (Windrichtung in Grad, woher), für die Windrichtung in Ortsprognosen.
Seit 17.12.2026 auch `Td` (Taupunkt in K), damit das Archiv für eine spätere Lauge-Größe Taupunkt wächst.
Lauge-MOS gibt die Windrichtung (noch ohne Lernen) in `d/stunden.json` aus: `dd` je Stunde und `dd6` je 6-h-Block (00–06, 06–12, 12–18, 18–24 UTC, `[Grad, Einigkeit 0–1]`, Start `dd6_start`), jeweils als Vektormittel aus MOSMIX `DD` und `wind_direction_10m` von IFS, AIFS, GFS und UKMO (`lauge_mos.om_richtung`, einmal am Tag beim ersten Update mit Open-Meteo, ~530 Einheiten, `daten/lauge/aktuell/eingang/richtung_*.json.gz`). Die Vorhersageseite zeigt sie im Stationsfenster über dem Wind- und Böenverlauf.
Faustregel: Nebel = VV < 1000 m bzw. wwM hoch; Hochnebel = tiefe Wolken (Nl) fast geschlossen bei VV > 1000 m.
Ältere Läufe haben die Spalten nicht.

## Niederschlag 00–00 UTC (ab 21.12.2026)

Johnny (17.12.): Tagesmittel, Niederschlagssumme, Sonnenstunden und Spitzenböe gelten für 00–00 UTC, Tmax für 06–18 und Tmin für 18–06 UTC. Für den Niederschlag heißt das:

- `verifiziere.RR_STICHTAG` (21.12.2026) und `rr_stunden(tag)`: davor 06–06 UTC wie bisher, ab dann 00–00 UTC. Der Stichtag liegt hinter den schon gespeicherten Tageswerten mit 72 h Vorlauf, damit Vorhersage und Messung nie verschiedene Fenster haben. MOSMIX, ICON (TOT_PREC jetzt auch an Schritt 18/42), Open-Meteo, AROME und ALADIN nehmen alle dieses Fenster.
- `sammle_rr24.py` bildet die Messung aus CDC `hourly/precipitation/recent` (R1, Stunde endet zum Zeitstempel), 24 von 24 Stunden nötig, Ablage `daten/rr24/JJJJ-MM.csv.gz` (rr24 und zur Kontrolle rr06). Läuft aus `verifiziere.py` einmal am Tag ab 09 UTC; das Log zeigt die Abweichung der Stundensumme 06–06 gegen RSK.
- Ab dem Stichtag ersetzt rr24 die RSK in den Messungen; Stationen ohne Stundenwerte fallen beim Niederschlag heraus. Das Lauge-MOS lernt damit ab dem Stichtag auch auf 00–00 UTC.
- `turnier.py` bleibt bei seiner eigenen Logik.

## Frühe Verifikation nach 06 und 18 UTC (Johnny, 17.12.)

- Der Wecker startet zusätzlich um 06:45 UTC, der Abendtermin liegt jetzt bei 18:45 UTC.
- `vorlaeufig.py` bildet aus den Zwischenspeichern des Registers Beobachtung (10-min-Werte `now` und Stundenmeldungen) für abgeschlossene Fenster: nach 06 UTC Tn 18–06 (tn12), Niederschlag 00–00 UTC des Vortags (ab dem Stichtag) und Spitzenböe des Vortags, nach 18 UTC Tx 06–18 (tx12). Die Werte füllen nur Lücken; die endgültigen Quellen (KL, 10-min `recent`, Stundenwerte `recent`) ersetzen sie beim nächsten Lauf. Sonne bleibt bei DUETT, Tagesmittel bei KL.
- Die Seite springt auf den jüngsten Tag mit Werten, wenn der neueste Tag die gewählte Größe noch nicht hat.

## Echte Tx/Tn der Open-Meteo-Modelle (Johnny, 17.12.)

Tx/Tn aus Stundenwerten schwächen die Extreme ab, im Duell ein Nachteil für ECMWF, AIFS, GFS, UKMO, AROME und ALADIN.
`sammle_openmeteo.extrem_modelle` prüft alle 14 Tage mit 2 Stationen (~4 Einheiten), welche Modelle in den Previous Runs
`temperature_2m_max/min` liefern (`daten/openmeteo/extreme.json`, Log „Extreme-Probe“). Erste Probe 17.12.2026: ja bei AIFS, GFS, UKMO, AROME, ALADIN; nein bei ECMWF-IFS (dort bleibt es bei Stundenwerten). Für diese holt `lade` die beiden
Felder in einer eigenen kleinen Anfrage (bei einem Modell ~530 Einheiten am Tag), AROME/ALADIN nehmen sie ohne Mehrkosten mit.
`tageswerte` bildet daraus `tx_x` (Termine 09/12/15/18 UTC, mit den Stundenwerten) und `tn_x` (21/00/03/06 UTC).
Die Verifikation der Rohmodelle nimmt sie statt tmax/tmin; das Lauge-MOS rechnet weiter mit tmax/tmin aus Stundenwerten,
weil auch seine aktuellen Eingänge so gebildet sind. Gilt nur für neu geladene Tage.

## AROME und ALADIN gemeinsam (17.12., Kontingent)

`sammle_arome.py` holt beide Modelle in einer Anfrage (2 Modelle × 5 Größen = 10 = eine Einheit je Station), für gestern und für morgen; spart ~1050 Einheiten am Tag. `sammle_aladin.py` tut nichts mehr. Nur das Nachladen alter Tage (Etappen) läuft je Modell, höchstens eine Etappe je Lauf, bis beide 90 Tage haben. Echte Tx/Tn nehmen die beiden nur mit, wenn das ohne Mehrkosten geht (≤ 10 Größen × Modelle).

## Updates 00 und 12 UTC ohne Open-Meteo (17.12., Kontingent)

`lauge_mos.OM_AUSLASSEN` (Umgebung `LAUGE_OM_AUSLASSEN`, Standard `00,12`): Diese Updates holen keine neuen Open-Meteo-Läufe, sondern übernehmen die Datei des vorigen Updates (höchstens 13 h alt) unter dem neuen Termin. MOSMIX_S und Messungen sind trotzdem frisch. Der Eingang `daten/lauge/aktuell/eingang` liegt dafür im Actions-Cache (`lauge-eingang-*`), was auch den Läufen zwischen den Updates zugutekommt. Gibt es keine passende Datei, wird wie bisher abgerufen. Spart ~2100 Einheiten am Tag.

## Profile der freien Atmosphäre für die Gipfel (17.12., „Soundings“)

`sammle_profil.py` holt für die 15 Gipfelstationen (`lauge_mos.GIPFEL`) Temperatur und geopotentielle Höhe auf Druckflächen (ECMWF-IFS: 1000/925/850/700/600 hPa, ICON-EU: 1000/975/950/925/900/850/800/700/600 hPa) und interpoliert die Temperatur linear in der Höhe genau auf die Stationshöhe. Daraus entstehen zwei Pseudo-Modelle „ECMWF-Profil“ und „ICON-Profil“ mit Tmax/Tmin/Tagesmittel (Vorlauf 1–3 aus den Previous Runs, einmalig 90 Tage zurück; morgen bis +3 Tage als Eingang `daten/lauge/eingang/*_profil.csv.gz`). Kosten ~180 Einheiten am Tag, einmalig ~950.
Die Verifikation zeigt sie als eigene Modelle (nur Gipfel), die Tagesanalyse bekommt sie nicht. Ins Lauge-MOS kommen sie erst mit `LAUGE_PROFIL=1`, wenn der Rücktest an den Gipfeln einen Gewinn zeigt.

## Beobachtungsseite stündlich (17.12.)

Die Beobachtung kam bisher nur mit dem großen Lauf (`sammeln.yml`) auf die Seite, und dessen stündlicher Cron kommt oft stundenlang zu spät. Jetzt startet der Wecker zusätzlich stündlich um hh:20 UTC `beobachtung.yml`: `sammle_beob.py` (nur DWD, kein Open-Meteo), dann die zuletzt hochgeladene Seite (Artefakt `github-pages`) holen, darin nur `d/beob.json` austauschen und veröffentlichen. Beide Veröffentlichungen teilen sich die Gruppe `pages-deploy`. Das Tagesarchiv `daten/beob/tage` wird mit gespeichert.

### Laufender Tag in der Anzeige (18.12.2026)
Johnny: Tabelle und Karte sollen auch für heute aktuell sein, nur die Verifikation bleibt bei der festen Prognose
von gestern. Das Vorlauf-1-Update rechnet deshalb den laufenden Tag mit (neuester MOSMIX-Lauf und Open-Meteo-Abruf
mit Vorlauf 0, fehlende Größen aus dem festen Eingang) und schreibt ihn nach `daten/lauge/aktuell/heute.csv.gz`, nie
in die Ablage. Eine Größe wird nur übernommen, solange ihr Fenster beim Update noch nicht begonnen hat (00-UTC-Update:
alle außer Tmin; 06-UTC-Update: Tmax, bis 20.12. auch Niederschlag 06–06), danach gilt der letzte Stand davor.
`lade_prognose` legt das über die feste Prognose. Die Städtetabelle zeigt je Tag den MOS-Stand (Rechenzeit).

