@echo off
cd /d "%~dp0"
set "PY="
if exist ".venv\Scripts\python.exe" set "PY=.venv\Scripts\python.exe"
if not defined PY if exist "venv\Scripts\python.exe" set "PY=venv\Scripts\python.exe"
if not defined PY set "PY=py -3"
%PY% jarvis_sphere.py --demo
echo.
echo Fin de l essai. Si rien ne s est affiche, regarde le fichier jarvis_sphere.log dans ce dossier.
pause
