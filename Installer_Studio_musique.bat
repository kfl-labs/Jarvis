@echo off
setlocal EnableDelayedExpansion
set "LOG=%~dp0jarvis_installation.log"
>> "%LOG%" echo [%date% %time%] Installer_Studio_musique.bat : debut
title Studio musique de Jarvis - installation (ACE-Step)
set "RACINE=%~dp0data\Musique"
set "ACE=%RACINE%\ace-step"
set "CKPT=%RACINE%\checkpoints"
set "PY=%ACE%\.venv\Scripts\python.exe"
set "DL=%ACE%\.venv\Scripts\acestep-download.exe"
set "JPY=%~dp0.venv\Scripts\python.exe"
if not exist "%JPY%" set "JPY=%~dp0venv\Scripts\python.exe"
set "PYTHONIOENCODING=utf-8"
set "HF_HUB_DISABLE_SYMLINKS_WARNING=1"
set "UV_CACHE_DIR=%RACINE%\uv_cache"
set "PIP_CACHE_DIR=%RACINE%\pip_cache"
set "HF_HOME=%RACINE%\hf_cache"
set "TEMP=%RACINE%\tmp"
set "TMP=%RACINE%\tmp"
set "ETAPE=avant la premiere etape"
set "LISTE_PRINCIPALE=acestep-v15-turbo:model.safetensors:3000000000;vae:diffusion_pytorch_model.safetensors:300000000;Qwen3-Embedding-0.6B:model.safetensors:1000000000;acestep-5Hz-lm-1.7B:model.safetensors:3000000000"
set "LISTE_06=acestep-5Hz-lm-0.6B:model.safetensors:1000000000"

echo.
echo ==================================================
echo   Studio musique - moteur ACE-Step 1.5 (licence MIT, usage commercial permis)
echo ==================================================
echo Dossier : %RACINE%
echo Tout reste dans ce dossier : rien n'est ajoute a Windows. Ce fichier ne modifie pas Jarvis.
echo Il installe : le moteur, le modele rapide (turbo) et les deux petits modeles de plan de chanson (0.6B et 1.7B).
echo Le mode "Precis" (plus lourd) s'ajoute plus tard avec Ajouter_mode_precis.bat.
echo Le poids EXACT sera calcule et affiche avant de telecharger. Estimation de depart : 15 a 25 Go. Reprise possible si coupure.
echo Rappel du projet : verifie l'originalite de ce que tu publies et signale l'usage de l'IA.
echo.
pause

if not exist "%JPY%" goto nojarvis
set "DISQUE=%RACINE:~0,3%"
if not exist "%DISQUE%" goto nodisque
if not exist "%RACINE%" mkdir "%RACINE%"
if not exist "%RACINE%\tmp" mkdir "%RACINE%\tmp"

set "LIBRE="
for /f %%g in ('powershell -NoProfile -Command "[int][math]::Floor((Get-PSDrive %RACINE:~0,1%).Free/1GB)"') do set "LIBRE=%%g"
if defined LIBRE echo Espace libre sur %DISQUE% : %LIBRE% Go
if defined LIBRE if %LIBRE% LSS 30 goto peudespace

rem ---- poids reel : somme des fichiers des depots Hugging Face (lecture seule, rien n'est telecharge)
set "ETAPE=calcul du poids"
echo.
echo Calcul du poids exact des modeles (quelques secondes)...
powershell -NoProfile -Command "try{$t=0;foreach($r in 'ACE-Step/Ace-Step1.5','ACE-Step/acestep-5Hz-lm-0.6B'){$j=Invoke-RestMethod ('https://huggingface.co/api/models/'+$r+'?blobs=true') -TimeoutSec 30;$s=0;foreach($f in $j.siblings){if($f.size){$s+=$f.size}};Write-Host ($r+' : '+[math]::Round($s/1GB,1)+' Go');$t+=$s};Write-Host ('TOTAL modeles : '+[math]::Round($t/1GB,1)+' Go (+ environ 6 Go pour le moteur Python et PyTorch)')}catch{Write-Host 'Poids exact indisponible (Hugging Face ne repond pas) : compte 15 a 25 Go.'}"
echo.
echo Appuie sur une touche pour LANCER le telechargement, ou ferme cette fenetre pour annuler.
pause

rem ---- 1. moteur : ACE-Step (zip GitHub, pas besoin de git) + uv (gestionnaire Python) installe dans l'environnement de Jarvis
set "ETAPE=installation de uv"
echo.
echo [1/4] Preparation (uv)...
>> "%LOG%" echo [%date% %time%] etape 1 : uv
"%JPY%" -m pip install uv >> "%LOG%" 2>&1
if errorlevel 1 goto echec
if not exist "%ACE%\pyproject.toml" (
  set "ETAPE=telechargement du moteur ACE-Step"
  echo [2/4] Telechargement du moteur ACE-Step : code, quelques Mo...
  >> "%LOG%" echo [%date% %time%] etape 2 : zip ACE-Step
  powershell -NoProfile -Command "try{Invoke-WebRequest 'https://github.com/ACE-Step/ACE-Step-1.5/archive/refs/heads/main.zip' -OutFile '%RACINE%\tmp\ace.zip' -TimeoutSec 600;Expand-Archive -Force '%RACINE%\tmp\ace.zip' '%RACINE%\tmp\ace_src';$d=Get-ChildItem '%RACINE%\tmp\ace_src' -Directory | Select-Object -First 1;if(Test-Path '%ACE%'){Remove-Item -Recurse -Force '%ACE%'};Move-Item $d.FullName '%ACE%';exit 0}catch{Write-Host $_.Exception.Message;exit 1}" >> "%LOG%" 2>&1
  if errorlevel 1 goto echec
) else echo [2/4] Moteur deja present : etape sautee.

set "ETAPE=installation des bibliotheques (uv sync)"
echo [3/4] Installation des bibliotheques Python et de PyTorch (long, plusieurs Go)...
>> "%LOG%" echo [%date% %time%] etape 3 : uv sync
pushd "%ACE%"
"%JPY%" -m uv sync >> "%LOG%" 2>&1
set "RC=!errorlevel!"
popd
if not "!RC!"=="0" goto echec
if not exist "%PY%" goto echec

set "ETAPE=telechargement des modeles"
echo [4/4] Telechargement des modeles (turbo, vae, texte, plan 1.7B puis plan 0.6B)...
>> "%LOG%" echo [%date% %time%] etape 4 : modeles
set "ACESTEP_CHECKPOINTS_DIR=%CKPT%"
set "CHKFIX=1"
set "CHKLIST=%LISTE_PRINCIPALE%"
call :chk
if errorlevel 1 goto dlprincipal
echo   Modeles principaux deja complets : telechargement saute.
goto dl06
:dlprincipal
pushd "%ACE%"
"%PY%" -m acestep.model_downloader --dir "%CKPT%" >> "%LOG%" 2>&1
if errorlevel 1 ( popd & goto echec )
popd
:dl06
set "CHKLIST=%LISTE_06%"
call :chk
if errorlevel 1 goto dl06b
echo   Plan 0.6B deja complet : telechargement saute.
goto dlfin
:dl06b
pushd "%ACE%"
"%PY%" -m acestep.model_downloader --dir "%CKPT%" --model acestep-5Hz-lm-0.6B >> "%LOG%" 2>&1
if errorlevel 1 ( popd & goto echec )
popd
:dlfin

rem ---- verification : on regarde ce qui est vraiment la
set "ETAPE=verification"
echo.
echo Verification...
set "OK=1"
set "CHKFIX=0"
set "CHKLIST=%LISTE_PRINCIPALE%;%LISTE_06%"
call :chk
if errorlevel 1 set "OK=0"
"%PY%" -c "import torch; print('  PyTorch', torch.__version__, '- carte NVIDIA utilisable :', torch.cuda.is_available())" 2>> "%LOG%"
"%PY%" -c "import torch,sys; sys.exit(0 if torch.cuda.is_available() else 1)" 2>> "%LOG%"
if errorlevel 1 ( echo   ATTENTION : PyTorch ne voit pas la carte NVIDIA. La musique serait tres lente ou impossible. & set "OK=0" )
if "!OK!"=="0" goto echec
>> "%LOG%" echo [%date% %time%] Installer_Studio_musique : SUCCES
echo.
echo  Termine. Ferme puis relance Jarvis (Demarrer_Jarvis), ouvre le Studio musique.
echo  Premier essai conseille : qualite "Rapide et fiable", duree 30 secondes.
goto fin

:nojarvis
echo  Je ne trouve pas l'environnement de Jarvis (.venv ou venv a cote de ce fichier). Lance d'abord Installer_Jarvis.bat.
goto fin
:nodisque
echo  Le disque %DISQUE% est introuvable. Modifie la ligne "set RACINE=" au debut de ce fichier.
goto fin
:peudespace
echo  Il faut au moins 30 Go libres sur %DISQUE% (il y en a %LIBRE%). Rien n'a ete telecharge.
goto fin
:echec
echo.
echo  L'installation s'est arretee pendant : %ETAPE%
echo  Rien n'a ete modifie dans Jarvis. Tu peux relancer ce fichier : il reprend la ou il s'est arrete.
echo  Le detail est dans : %LOG%
>> "%LOG%" echo [%date% %time%] Installer_Studio_musique : ECHEC pendant : %ETAPE%
:fin
echo.
pause

goto :eof

:chk
rem verifie chaque modele : fichier de poids present, assez gros, sans reste de telechargement (.incomplete). CHKFIX=1 : supprime le dossier incomplet (pour le retelecharger).
powershell -NoProfile -Command "$bad=0; foreach($e in ($env:CHKLIST -split ';')){$p=$e -split ':'; $d=Join-Path $env:CKPT $p[0]; $f=Join-Path $d $p[1]; if((Test-Path $f) -and ((Get-Item $f).Length -ge [int64]$p[2]) -and -not (Get-ChildItem $d -Recurse -Filter *.incomplete -ErrorAction SilentlyContinue)){Write-Host ('  OK      '+$p[0])}else{Write-Host ('  INCOMPLET ou absent : '+$p[0]);$bad=1; if(($env:CHKFIX -eq '1') -and (Test-Path $d)){Remove-Item -Recurse -Force $d; Write-Host '    (dossier incomplet supprime, il sera retelecharge)'}}}; exit $bad"
exit /b %errorlevel%
