@echo off
setlocal EnableDelayedExpansion
set "LOG=%~dp0jarvis_installation.log"
>> "%LOG%" echo [%date% %time%] Ajouter_mode_precis.bat : debut
title Studio musique - ajout du mode Precis
set "RACINE=%~dp0data\Musique"
set "ACE=%RACINE%\ace-step"
set "CKPT=%RACINE%\checkpoints"
set "PY=%ACE%\.venv\Scripts\python.exe"
set "PYTHONIOENCODING=utf-8"
set "HF_HOME=%RACINE%\hf_cache"
set "TEMP=%RACINE%\tmp"
set "TMP=%RACINE%\tmp"
set "ETAPE=avant la premiere etape"
echo.
echo ==================================================
echo   Studio musique - mode "Precis" (modele SFT, licence MIT)
echo ==================================================
echo A faire seulement quand "Rapide et fiable" et "Equilibre" marchent bien chez toi.
echo Ce mode est plus lent. Le poids exact est affiche juste apres.
echo.
if not exist "%PY%" goto sansmoteur
echo Calcul du poids exact...
powershell -NoProfile -Command "try{$j=Invoke-RestMethod 'https://huggingface.co/api/models/ACE-Step/acestep-v15-sft?blobs=true' -TimeoutSec 30;$s=0;foreach($f in $j.siblings){if($f.size){$s+=$f.size}};Write-Host ('Telechargement : '+[math]::Round($s/1GB,1)+' Go')}catch{Write-Host 'Poids exact indisponible : compte environ 5 Go.'}"
echo.
echo Appuie sur une touche pour LANCER, ou ferme cette fenetre pour annuler.
pause
set "ETAPE=telechargement du modele precis"
set "ACESTEP_CHECKPOINTS_DIR=%CKPT%"
pushd "%ACE%"
"%PY%" -m acestep.model_downloader --dir "%CKPT%" --model acestep-v15-sft --skip-main >> "%LOG%" 2>&1
set "RC=!errorlevel!"
popd
if not "!RC!"=="0" goto echec
if not exist "%CKPT%\acestep-v15-sft\" goto echec
>> "%LOG%" echo [%date% %time%] Ajouter_mode_precis : SUCCES
echo.
echo  Termine. Ferme puis relance Jarvis : le mode Precis est disponible dans le menu Qualite.
goto fin
:sansmoteur
echo  Le moteur de musique n'est pas installe : lance d'abord Installer_Studio_musique.bat.
goto fin
:echec
echo.
echo  Echec pendant : %ETAPE%. Le detail est dans : %LOG%
>> "%LOG%" echo [%date% %time%] Ajouter_mode_precis : ECHEC pendant : %ETAPE%
:fin
echo.
pause
