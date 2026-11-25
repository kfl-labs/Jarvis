@echo off
setlocal enabledelayedexpansion
cd /d "%~dp0"
title Jarvis - mode diagnostic
echo.
echo  Jarvis en mode diagnostic : les messages d erreur s affichent dans cette fenetre.
echo  Laisse-la ouverte, ouvre http://127.0.0.1:8765 dans ton navigateur, et ferme-la pour arreter Jarvis.
echo.
if not exist ".venv\Scripts\python.exe" goto absent
for /d %%D in (".venv\Lib\site-packages\nvidia\*") do set "PATH=%%~fD\bin;!PATH!"
".venv\Scripts\python.exe" jarvis_chat.py
echo.
echo  Jarvis s est arrete. Copie le texte ci-dessus si tu cherches la cause.
goto fin
:absent
echo  Environnement Python introuvable : lance d abord Installer_Jarvis.bat.
:fin
pause
