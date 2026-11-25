@echo off
title Desinstallation de Jarvis
echo.
echo ==================================================
echo   Desinstallation de Jarvis
echo ==================================================
echo La liste de ce qui est installe s'affiche d'abord ; rien n'est supprime sans ta confirmation.
echo Pour voir seulement la liste : Desinstaller_Jarvis.bat -Simulation
echo Pour tout supprimer (retour a zero) : Desinstaller_Jarvis.bat -Tout
echo.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0uninstall.ps1" %*
set CODE=%ERRORLEVEL%
cd /d "%TEMP%"
echo.
pause
exit /b %CODE%
