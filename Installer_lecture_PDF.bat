@echo off
setlocal
title Jarvis - lecture des PDF (pypdf)
echo.
echo  Installation de pypdf dans l'environnement de Jarvis : Jarvis pourra lire les PDF glisses dans le chat.
echo.
set "PY=%~dp0.venv\Scripts\python.exe"
if not exist "%PY%" set "PY=%~dp0venv\Scripts\python.exe"
if not exist "%PY%" goto sansvenv
"%PY%" -m pip install pypdf==6.17.0
if errorlevel 1 goto echec
"%PY%" -c "import pypdf; print('pypdf', pypdf.__version__, ': pret')"
echo.
echo  Termine. Ferme puis relance Jarvis (Demarrer_Jarvis).
goto fin
:sansvenv
echo  Je ne trouve pas l'environnement de Jarvis (dossier .venv ou venv a cote de ce fichier). Lance d'abord Installer_Jarvis.bat.
goto fin
:echec
echo  L'installation a echoue (connexion Internet ?). Rien d'autre n'a ete modifie.
:fin
echo.
pause
