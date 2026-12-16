@echo off
setlocal EnableDelayedExpansion
cd /d "%~dp0"

set "VENV_DIR=%~dp0.venv"
set "VENV_PY=%VENV_DIR%\Scripts\python.exe"
set "VENV_PYW=%VENV_DIR%\Scripts\pythonw.exe"

if not exist "%VENV_PY%" (
    echo [MiBuds Windows] First-time setup: creating Python virtual environment...
    where py >nul 2>&1
    if %errorlevel%==0 (
        py -3 -m venv "%VENV_DIR%"
    ) else (
        python -m venv "%VENV_DIR%"
    )
    if not exist "%VENV_PY%" (
        echo [MiBuds Windows] ERROR: Python 3.10+ not found in PATH.
        echo Please install official Python 3.10+ for Windows from https://www.python.org/downloads/
        pause
        exit /b 1
    )
    echo [MiBuds Windows] Installing desktop UI dependency (pywebview)...
    "%VENV_PY%" -m pip install --upgrade pip >nul 2>&1
    "%VENV_PY%" -m pip install -r "%~dp0requirements.txt"
    if errorlevel 1 (
        echo [MiBuds Windows] Note: pywebview install failed; launching with Microsoft Edge app mode fallback.
    )
)

if exist "%VENV_PYW%" (
    start "" "%VENV_PYW%" "%~dp0mibuds_app.pyw" %*
) else (
    "%VENV_PY%" "%~dp0mibuds_app.py" %*
)
endlocal
