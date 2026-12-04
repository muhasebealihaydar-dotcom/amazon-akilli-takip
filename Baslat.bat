@echo off
chcp 65001 >nul
setlocal EnableDelayedExpansion
cd /d "%~dp0"

title Akilli Amazon Turkiye Firsat Botu (127.0.0.1:8765)
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8

echo ==============================================================
echo   Akilli Amazon Turkiye Firsat Botu ve Piyasa Kiyaslama Paneli
echo ==============================================================
echo.

REM 8765 portunda calisan eski bir surec varsa temizle
for /f "tokens=5" %%a in ('netstat -ano 2^>nul ^| findstr ":8765 " ^| findstr "LISTENING"') do (
    if not "%%a"=="0" (
        echo [Bilgi] 8765 portundaki eski surec kapatiliyor ^(PID: %%a^)...
        taskkill /F /PID %%a >nul 2>&1
    )
)

REM Python kontrolu
where python >nul 2>&1
if errorlevel 1 (
    echo [Hata] Sistemde Python 3 bulunamadi. Lutfen Python 3.12 kurun.
    pause
    exit /b 1
)

REM Gerekli kutuphaneler eksikse otomatik kur
python -c "import fastapi, uvicorn, bs4, lxml, curl_cffi, pydantic, dotenv, requests" >nul 2>&1
if errorlevel 1 (
    echo [Bilgi] Gerekli Python paketleri kuruluyor...
    python -m pip install -r requirements.txt
    if errorlevel 1 (
        echo [Hata] Paket kurulumu basarisiz oldu.
        pause
        exit /b 1
    )
)

echo [Bilgi] Panel 2 saniye icinde tarayicinizda acilacak: http://127.0.0.1:8765
echo [Bilgi] Botu durdurmak icin bu pencereyi kapatabilir veya Durdur.bat dosyasini calistirabilirsiniz.
echo.

start "" /b cmd /c "timeout /t 2 /nobreak >nul & start http://127.0.0.1:8765"
python app.py

echo.
echo [Bilgi] Uygulama sonlandi.
pause
