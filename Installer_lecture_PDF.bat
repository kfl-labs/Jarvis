@echo off
setlocal
title Jarvis - lecture des PDF (pypdf)
echo.
echo  Installation de pypdf dans l'environnement de Jarvis : Jarvis pourra lire les PDF glisses dans le chat.
echo.
set "LOG=%~dp0jarvis_installation.log"
echo [%date% %time%] Installer_lecture_PDF >> "%LOG%"
set "PY=%~dp0.venv\Scripts\python.exe"
if not exist "%PY%" set "PY=%~dp0venv\Scripts\python.exe"
if not exist "%PY%" goto sansvenv
powershell -NoProfile -Command "& '%PY%' -m pip install pypdf==6.17.0 2>&1 | Tee-Object -FilePath '%LOG%' -Append; exit $LASTEXITCODE"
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
echo  Le detail est dans : %LOG%
echo [%date% %time%] pypdf : ECHEC >> "%LOG%"
:fin
echo.
pause
