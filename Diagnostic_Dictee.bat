@echo off
setlocal enabledelayedexpansion
cd /d "%~dp0"
title Jarvis - diagnostic de la dictee
echo.
echo  Diagnostic de la dictee (le premier lancement peut telecharger le modele, environ 1,5 Go).
echo  Ferme Jarvis avant, puis attends la fin : cela peut prendre plusieurs minutes.
echo.
if not exist ".venv\Scripts\python.exe" goto absent
for /d %%D in (".venv\Lib\site-packages\nvidia\*") do set "PATH=%%~fD\bin;!PATH!"
".venv\Scripts\python.exe" diagnostic_dictee.py
goto fin
:absent
echo  Environnement Python introuvable : lance d abord Installer_Jarvis.bat.
:fin
echo.
echo  Fin du diagnostic : copie tout le texte de cette fenetre (clic droit, Selectionner tout, Entree).
pause
