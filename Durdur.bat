@echo off
chcp 65001 >nul
setlocal EnableDelayedExpansion

echo ==============================================================
echo   Akilli Amazon Turkiye Firsat Botu Durduruluyor...
echo ==============================================================
echo.

set FOUND=0
for /f "tokens=5" %%a in ('netstat -ano 2^>nul ^| findstr ":8765 " ^| findstr "LISTENING"') do (
    if not "%%a"=="0" (
        echo [Bilgi] Calisan bot sureci kapatiliyor ^(PID: %%a^)...
        taskkill /F /PID %%a >nul 2>&1
        set FOUND=1
    )
)

if "!FOUND!"=="0" (
    echo [Bilgi] 8765 portunda calisan bir bot sureci bulunamadi.
) else (
    echo [Tamam] Bot guvenli sekilde durduruldu.
)

echo.
timeout /t 3 >nul
