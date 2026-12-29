@echo off
setlocal EnableExtensions EnableDelayedExpansion
chcp 65001 >nul
cd /d "%~dp0"

echo ==================================================
echo   PRISM - One-Click Setup ^& Launch (Windows)
echo ==================================================
echo.

if not exist "app.py" (
    echo [ERROR] app.py not found in: "%~dp0"
    echo         Put run.bat inside the project folder next to app.py and requirements.txt.
    echo.
    pause
    exit /b 1
)

if not exist "requirements.txt" (
    echo [ERROR] requirements.txt not found in: "%~dp0"
    echo.
    pause
    exit /b 1
)

set "PY_CMD="
set "PY_ARGS="

call :find_python
if defined PY_CMD goto :have_python

echo [1/4] Python 3.10-3.13 not found. Installing Python 3.12...
where winget >nul 2>&1
if "%errorlevel%"=="0" (
    echo       Trying winget ^(Python 3.12, user scope^)...
    winget install -e --id Python.Python.3.12 --scope user --silent --accept-package-agreements --accept-source-agreements
    call :find_python
)

if not defined PY_CMD (
    echo       Downloading official Python 3.12.8 installer from python.org...
    set "PY_ARCH=amd64"
    if /I "%PROCESSOR_ARCHITECTURE%"=="ARM64" set "PY_ARCH=arm64"
    set "PY_URL=https://www.python.org/ftp/python/3.12.8/python-3.12.8-!PY_ARCH!.exe"
    set "PY_INST=%TEMP%\python-3.12.8-!PY_ARCH!.exe"

    powershell -NoProfile -ExecutionPolicy Bypass -Command "[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12; Invoke-WebRequest -Uri '!PY_URL!' -OutFile '!PY_INST!' -UseBasicParsing"
    if not exist "!PY_INST!" (
        echo [ERROR] Failed to download Python installer. Check internet connection.
        pause
        exit /b 1
    )
    echo       Running silent Python install ^(no admin rights required^)...
    start /wait "" "!PY_INST!" /quiet InstallAllUsers=0 PrependPath=1 Include_pip=1 Include_test=0
    del /f /q "!PY_INST!" >nul 2>&1
    call :find_python
)

if not defined PY_CMD (
    echo [ERROR] Python 3.10-3.13 could not be located after install.
    echo         Please install Python 3.11 or 3.12 from https://www.python.org/downloads/
    pause
    exit /b 1
)

:have_python
echo [1/4] Using Python: "%PY_CMD%" %PY_ARGS%
"%PY_CMD%" %PY_ARGS% --version

if not exist ".venv\Scripts\python.exe" (
    echo [2/4] Creating virtual environment .venv...
    "%PY_CMD%" %PY_ARGS% -m venv .venv
    if errorlevel 1 (
        echo [ERROR] Failed to create .venv.
        pause
        exit /b 1
    )
) else (
    echo [2/4] Virtual environment .venv already exists.
)

set "VENV_PY=.venv\Scripts\python.exe"

if not exist ".venv\.deps_installed" (
    echo [3/4] Installing dependencies from requirements.txt...
    "%VENV_PY%" -m pip install --upgrade pip
    "%VENV_PY%" -m pip install -r requirements.txt
    if errorlevel 1 (
        echo [ERROR] Failed to install dependencies.
        pause
        exit /b 1
    )
    echo ok> ".venv\.deps_installed"
) else (
    echo [3/4] Dependencies already installed ^(delete .venv\.deps_installed to reinstall^).
)

echo [4/4] Starting PRISM at http://localhost:8501 ...
echo       Keep this window open. Press Ctrl+C to stop.
echo.
"%VENV_PY%" -m streamlit run app.py
if errorlevel 1 (
    echo.
    echo [ERROR] Application exited with an error.
    pause
    exit /b 1
)
pause
exit /b 0

:find_python
for %%V in (3.12 3.11 3.13 3.10) do (
    py -%%V -c "import sys; raise SystemExit(0 if (3, 10) <= sys.version_info[:2] <= (3, 13) else 1)" >nul 2>&1
    if "!errorlevel!"=="0" (
        set "PY_CMD=py"
        set "PY_ARGS=-%%V"
        exit /b 0
    )
)
call :check_exe "%LocalAppData%\Programs\Python\Python312\python.exe" && exit /b 0
call :check_exe "%LocalAppData%\Programs\Python\Python311\python.exe" && exit /b 0
call :check_exe "%LocalAppData%\Programs\Python\Python313\python.exe" && exit /b 0
call :check_exe "%LocalAppData%\Programs\Python\Python310\python.exe" && exit /b 0
call :check_exe "%ProgramFiles%\Python312\python.exe" && exit /b 0
call :check_exe "%ProgramFiles%\Python311\python.exe" && exit /b 0
where python >nul 2>&1
if "%errorlevel%"=="0" (
    python -c "import sys; raise SystemExit(0 if (3, 10) <= sys.version_info[:2] <= (3, 13) else 1)" >nul 2>&1
    if "!errorlevel!"=="0" (
        set "PY_CMD=python"
        set "PY_ARGS="
        exit /b 0
    )
)
exit /b 1

:check_exe
if not exist "%~1" exit /b 1
"%~1" -c "import sys; raise SystemExit(0 if (3, 10) <= sys.version_info[:2] <= (3, 13) else 1)" >nul 2>&1
if "%errorlevel%"=="0" (
    set "PY_CMD=%~1"
    set "PY_ARGS="
    exit /b 0
)
exit /b 1
