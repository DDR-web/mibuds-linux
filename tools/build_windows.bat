@echo off
setlocal
cd /d "%~dp0.."

set "VENV_DIR=%CD%\.venv"
set "VENV_PY=%VENV_DIR%\Scripts\python.exe"

if not exist "%VENV_PY%" (
    echo [Build] Creating build virtual environment...
    where py >nul 2>&1
    if %errorlevel%==0 (
        py -3 -m venv "%VENV_DIR%"
    ) else (
        python -m venv "%VENV_DIR%"
    )
)

if not exist "%VENV_PY%" (
    echo [Build] ERROR: Python 3.10+ not found.
    exit /b 1
)

echo [Build] Installing runtime and PyInstaller dependencies...
"%VENV_PY%" -m pip install --upgrade pip
"%VENV_PY%" -m pip install -r requirements-build.txt
if errorlevel 1 exit /b 1

echo [Build] Running unit test suite...
"%VENV_PY%" -m unittest discover -s tests -v
if errorlevel 1 exit /b 1

echo [Build] Building MiBuds Windows with PyInstaller...
"%VENV_PY%" -m PyInstaller --noconfirm --clean tools\mibuds_windows.spec
if errorlevel 1 exit /b 1

echo.
echo [Build] Done! Output executable:
echo   %CD%\dist\MiBuds Windows\MiBuds Windows.exe
echo.
echo Tip: run "%VENV_PY%" tools\install_windows_shortcut.py --desktop to create Start Menu and Desktop shortcuts.
endlocal
