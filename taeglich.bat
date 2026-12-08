@echo off
rem Taeglicher Lauf: MOSMIX sammeln, dann Verifikation und Karte neu erzeugen
cd /d "%~dp0"
set PY=%USERPROFILE%\miniconda3\python.exe
if not exist "%PY%" set PY=python
echo ==== %date% %time% ==== >> log.txt
"%PY%" sammle_mosmix.py >> log.txt 2>&1
"%PY%" verifiziere.py >> log.txt 2>&1
