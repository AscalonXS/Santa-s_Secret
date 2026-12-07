@echo off
setlocal
cd /d "%~dp0"
title Santa's Secret - Server and HTTPS Tunnel

echo ================================================
echo   SANTA'S SECRET - WINDOWS SERVER + NGROK
echo ================================================
echo.
where py >nul 2>nul
if errorlevel 1 (
    echo ERROR: Python 3.10 or newer was not found.
    echo Install it from https://www.python.org/downloads/windows/
    echo Enable "Add Python to PATH" during installation.
    pause
    exit /b 1
)
py -3 builder.py --run
if errorlevel 1 (
    echo.
    echo Santa's Secret could not start. Review the error above.
    pause
)
endlocal
