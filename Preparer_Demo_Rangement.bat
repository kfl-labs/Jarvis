@echo off
chcp 65001 >nul
title Jarvis - preparer le dossier de demonstration
echo.
echo Cree sur ton Bureau un dossier "Demo rangement" avec des faux fichiers (rien de personnel).
echo Rien n'est supprime ni ecrase : relance ce script pour recreer les fichiers manquants.
echo.
powershell -NoProfile -ExecutionPolicy Bypass -Command "$d = Join-Path ([Environment]::GetFolderPath('Desktop')) 'Demo rangement'; New-Item -ItemType Directory -Force -Path $d | Out-Null; $names = 'facture_electricite_octobre.pdf','facture_internet.pdf','releve_compte.pdf','cv_modele.docx','notes_reunion.txt','budget_2026.xlsx','photo_vacances_01.jpg','photo_vacances_02.jpg','photo_vacances_03.png','capture_ecran.png','musique_ambiance.mp3','podcast_episode12.mp3','tuto_montage.mp4','installateur_logiciel.exe','archive_projet.zip','sauvegarde_ancienne.rar','script_test.py','divers.xyz'; foreach ($n in $names) { $p = Join-Path $d $n; if (-not (Test-Path $p)) { Set-Content -Path $p -Value ('Fichier de demonstration : ' + $n) -Encoding UTF8 } }; Write-Host ('Dossier pret : ' + $d); Start-Process explorer.exe $d"
echo.
echo Pour la video, dis a Jarvis : "Range le dossier demo par type."
pause
