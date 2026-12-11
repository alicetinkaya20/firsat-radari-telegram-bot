@echo off
chcp 65001 >nul
set PYTHONUTF8=1
cd /d "%~dp0"
title Firsat Radari

if not exist ".venv\Scripts\python.exe" (
  echo Once kurulum.bat dosyasini calistir.
  pause
  exit /b 1
)

:loop
echo [%date% %time%] Firsat Radari baslatiliyor...
".venv\Scripts\python.exe" main.py
echo [%date% %time%] Bot durdu, 10 saniye sonra yeniden baslatilacak. Tamamen kapatmak icin bu pencereyi kapat.
timeout /t 10 >nul
goto loop
