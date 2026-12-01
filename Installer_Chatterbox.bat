@echo off
setlocal
title Jarvis - moteur Chatterbox (studio vocal, usage commercial possible)
cd /d "%~dp0"
echo.
echo ==================================================
echo   Studio vocal - second moteur : Chatterbox (licence MIT, usage commercial possible)
echo ==================================================
echo Telechargement : environ 8 a 12 Go (PyTorch, bibliotheques, modele). Reprise possible si coupure.
echo Le moteur s'installe dans le dossier de donnees de Jarvis (environnement a part) : XTTS n'est pas modifie.
echo.
pause
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1" -Chatterbox %*
set CODE=%ERRORLEVEL%
echo.
if "%CODE%"=="0" (echo TERMINE : dans le Studio vocal, choisis Chatterbox sur la ligne du haut.) else (echo ERREUR : l'installation s'est arretee. Copie le texte affiche ci-dessus pour le montrer.)
echo.
pause
exit /b %CODE%
