@echo off
setlocal
cd /d "%~dp0"

echo ==========================================
echo       Santa's Secret - Windows Server
echo ==========================================
echo.

where py >nul 2>nul
if errorlevel 1 (
    echo ERROR: Python launcher was not found.
    echo Install Python 3.10 or newer from https://www.python.org/downloads/windows/
    echo During installation, enable the option to add Python to PATH.
    pause
    exit /b 1
)

py -3 builder.py
if errorlevel 1 (
    echo.
    echo Setup failed. Please review the error above.
    pause
    exit /b 1
)

echo.
echo Starting Santa's Secret...
echo Open http://localhost:8080 in your browser.
echo Press Ctrl+C to stop the server.
echo.
"%~dp0.venv\Scripts\python.exe" "%~dp0main.py"

if errorlevel 1 (
    echo.
    echo The server stopped with an error.
    pause
)
endlocal
