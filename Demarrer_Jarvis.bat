@echo off
rem Lance Jarvis sans fenetre de console puis ouvre http://127.0.0.1:8765 (voir start_jarvis.ps1)
powershell -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "%~dp0start_jarvis.ps1"
