@echo off
title Installation de Jarvis
cd /d "%~dp0"
echo.
echo ==================================================
echo   Installation de Jarvis (base + navigateur + raccourci)
echo ==================================================
echo Cela peut durer plusieurs minutes (telechargements). Ne ferme pas cette fenetre.
echo Au debut, quelques questions oui/non sur les studios optionnels (voix, audio, photo, retouche) : reponse par defaut = non.
echo.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1" -Auto %*
set CODE=%ERRORLEVEL%
echo.
if "%CODE%"=="0" (echo TERMINE : lance Jarvis avec le raccourci Jarvis du Bureau.) else (echo ERREUR : l'installation s'est arretee. Copie le texte affiche ci-dessus pour le montrer a quelqu'un qui peut aider.)
echo.
pause
exit /b %CODE%
