@echo off
setlocal
cd /d "%~dp0"

set "VENV_PY=%~dp0.venv\Scripts\python.exe"
if exist "%VENV_PY%" (
    "%VENV_PY%" "%~dp0mibuds_app.py" --debug %*
) else (
    where py >nul 2>&1
    if %errorlevel%==0 (
        py -3 "%~dp0mibuds_app.py" --debug %*
    ) else (
        python "%~dp0mibuds_app.py" --debug %*
    )
)
if errorlevel 1 pause
endlocal
