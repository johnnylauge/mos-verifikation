"""
ALADIN des tschechischen Wetterdienstes (CHMI, Gebiet Mitteleuropa, 2,3 km, 4 Läufe am Tag, 72 h) über Open-Meteo.
Johnny (14.12.): das österreichische ALADIN gibt es nicht mehr (Nachfolger C-LAEF reicht nur bis 51,5 °N),
deshalb das tschechische, das ganz Deutschland abdeckt (Lambert-Gitter 1053 x 837, von 38,6 °N / 1,3 °O aus).

Läuft genau wie sammle_arome.py (Vorlauf 1, Previous Runs + einmal am Tag der Lauf für morgen):
- daten/openmeteo/chmi_aladin_central_europe_2km/JJJJ-MM.csv.gz
- daten/lauge/eingang/JJJJ-MM-TT_aladin.csv.gz
Kosten: ~530 Einheiten am Tag wie AROME.
"""
import sys

import sammle_arome as basis

basis.KURZ = "chmi_aladin_central_europe_2km"
basis.NAME = "ALADIN"
basis.ENDUNG = "aladin"
basis.STAND = basis.om.ZIEL / basis.KURZ / "stand.json"

if __name__ == "__main__":
    # seit 17.12. holt sammle_arome.py AROME und ALADIN zusammen (spart ~1050 Open-Meteo-Einheiten am Tag)
    print("ALADIN kommt mit sammle_arome.py (gemeinsamer Abruf mit AROME).")
    sys.exit(0)
