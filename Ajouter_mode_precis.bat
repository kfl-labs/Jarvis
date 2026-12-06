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
set "CHKLIST=acestep-v15-sft:model.safetensors:1500000000"
set "CHKFIX=0"
call :chk
if errorlevel 1 goto telecharger
echo  Le mode Precis est deja complet : rien a telecharger.
goto fin
:telecharger
set "CHKFIX=1"
call :chk
pushd "%ACE%"
"%PY%" -m acestep.model_downloader --dir "%CKPT%" --model acestep-v15-sft --skip-main >> "%LOG%" 2>&1
set "RC=!errorlevel!"
popd
if not "!RC!"=="0" goto echec
set "ETAPE=verification"
set "CHKFIX=0"
call :chk
if errorlevel 1 goto echec
>> "%LOG%" echo [%date% %time%] Ajouter_mode_precis : SUCCES (fichier de poids complet verifie)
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

goto :eof

:chk
rem verifie chaque modele : fichier de poids present, assez gros, sans reste de telechargement (.incomplete). CHKFIX=1 : supprime le dossier incomplet (pour le retelecharger).
powershell -NoProfile -Command "$bad=0; foreach($e in ($env:CHKLIST -split ';')){$p=$e -split ':'; $d=Join-Path $env:CKPT $p[0]; $f=Join-Path $d $p[1]; if((Test-Path $f) -and ((Get-Item $f).Length -ge [int64]$p[2]) -and -not (Get-ChildItem $d -Recurse -Filter *.incomplete -ErrorAction SilentlyContinue)){Write-Host ('  OK      '+$p[0])}else{Write-Host ('  INCOMPLET ou absent : '+$p[0]);$bad=1; if(($env:CHKFIX -eq '1') -and (Test-Path $d)){Remove-Item -Recurse -Force $d; Write-Host '    (dossier incomplet supprime, il sera retelecharge)'}}}; exit $bad"
exit /b %errorlevel%
