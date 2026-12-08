# MOS-Verifikation: DWD MOSMIX gegen Messungen

Webseite: https://johnnylauge.github.io/mos-verifikation/

- `sammle_mosmix.py` lädt den MOSMIX_L-Lauf von 09 UTC von opendata.dwd.de, nur Punkte im Umkreis
  von 3,5 km um aktive DWD-Klimastationen, 48 h Vorlauf, und speichert ihn in `daten/mosmix/`.
  MOSMIX hat kein Archiv (der DWD hält etwa 2 Tage vor), deshalb läuft das täglich per GitHub Action.
- `verifiziere.py` holt die DWD-Tageswerte (KL, recent, ca. 500 Tage Archiv), ordnet Stationen über
  Koordinaten zu (max. 3 km, 100 m Höhenunterschied), bildet Vorhersage minus Messung und schreibt
  `daten/verifikation.csv`, `karte.html` und `docs/index.html` (Webseite).
- `.github/workflows/sammeln.yml`: täglich 10:47, 13:17 und 19:17 UTC, auch manuell startbar.
- `taeglich.bat`: dasselbe lokal unter Windows.

Ein Lauf vom Tag D-1 wird mit den Messungen von Tag D verglichen. Messungen für Tag D sind meist am
Morgen von D+1 da. Nur Python-Standardbibliothek nötig.

Definitionen: Tmax = MOSMIX TX (06–18 UTC) gegen TXK; Tmin = TN (18–06 UTC) gegen TNK;
Tagesmittel = Mittel TTT gegen TMK; Niederschlag = RRdc 06–06 UTC gegen RSK;
Böe = Max. FX1 gegen FX; Wind = Mittel FF gegen FM; Sonne = Summe SunD1 gegen SDK.
