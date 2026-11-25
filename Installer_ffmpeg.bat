@echo off
setlocal
title Jarvis - installation de ffmpeg (Atelier de coupe)
echo.
echo  Installation de ffmpeg avec winget (necessaire a l'Atelier de coupe).
echo  Une fenetre peut demander l'autorisation : accepte, puis attends la fin.
echo.
where winget >nul 2>nul
if errorlevel 1 goto sanswinget
winget install -e --id Gyan.FFmpeg --accept-package-agreements --accept-source-agreements
echo.
echo  Termine. Ferme puis relance Jarvis (Demarrer_Jarvis) pour qu'il retrouve ffmpeg.
goto fin
:sanswinget
echo  winget est introuvable sur ce PC. Installe ffmpeg a la main : https://www.gyan.dev/ffmpeg/builds/
echo  (version "release essentials"), puis place ffmpeg.exe dans un dossier du PATH.
:fin
echo.
pause
