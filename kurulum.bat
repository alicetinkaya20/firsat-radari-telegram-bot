@echo off
chcp 65001 >nul
cd /d "%~dp0"
title Firsat Radari - Kurulum

where py >nul 2>nul
if %errorlevel%==0 (set PY=py -3) else (set PY=python)

%PY% --version >nul 2>nul
if not %errorlevel%==0 (
  echo.
  echo [HATA] Python bulunamadi.
  echo https://www.python.org/downloads/ adresinden Python 3.11 veya 3.12 kur.
  echo Kurulumda "Add python.exe to PATH" kutusunu MUTLAKA isaretle.
  pause
  exit /b 1
)

echo Sanal ortam olusturuluyor...
if not exist ".venv\Scripts\python.exe" %PY% -m venv .venv
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if not %errorlevel%==0 (
  echo [HATA] Kutuphaneler kurulamadi. Internet baglantisini kontrol et.
  pause
  exit /b 1
)
echo.
echo Kurulum tamam. Simdi ayarlar.txt dosyasina BOT_TOKEN ve API_HASH degerlerini yapistir,
echo sonra baslat.bat dosyasina cift tikla.
pause
