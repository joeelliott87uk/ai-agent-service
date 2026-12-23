@echo off
rem Starts AI Agent Service on this computer: brings its packages up to date, starts the backend and the page, and
rem opens it in the browser. Run it again after any update: it stops what it started last time first.
setlocal EnableExtensions
cd /d "%~dp0"
title AI Agent Service

set "BACKEND_TITLE=AI Agent Service backend"
set "PAGE_TITLE=AI Agent Service page"
set "PYTHON=%~dp0backend\.venv\Scripts\python.exe"

echo.
echo  AI Agent Service
echo  ----------------

echo  Stopping what this file started last time, if it is still running...
taskkill /FI "WINDOWTITLE eq %BACKEND_TITLE%*" /T /F >nul 2>&1
taskkill /FI "WINDOWTITLE eq %PAGE_TITLE%*" /T /F >nul 2>&1

where python >nul 2>&1
if errorlevel 1 if not exist "%PYTHON%" (
    echo  Python is not installed, or is not on the PATH. Install it from python.org and run this again.
    goto :failed
)

where npm >nul 2>&1
if errorlevel 1 (
    echo  Node.js is not installed, or is not on the PATH. Install it from nodejs.org and run this again.
    goto :failed
)

if not exist "%PYTHON%" (
    echo  Making the Python environment, which is only needed once...
    python -m venv "%~dp0backend\.venv"
    if errorlevel 1 goto :failed
)

if not exist "%~dp0backend\.env" (
    copy "%~dp0backend\.env.example" "%~dp0backend\.env" >nul
    echo  Made backend\.env from the example. Add your API keys to it, then run this again.
    goto :failed
)

echo  Checking the Python packages...
"%PYTHON%" -m pip install --quiet --disable-pip-version-check -r "%~dp0backend\requirements.txt"
if errorlevel 1 goto :failed

echo  Checking the browser agents use to look at pages...
"%PYTHON%" -m playwright install chromium >nul
if errorlevel 1 echo  That did not install. Agents will not be able to look at pages until it does. Carrying on.

echo  Checking the page's packages...
pushd "%~dp0frontend"
call npm install --no-audit --no-fund --loglevel=error
if errorlevel 1 (
    popd
    goto :failed
)
popd

netstat -ano | findstr /R /C:":8000 .*LISTENING" >nul 2>&1
if not errorlevel 1 (
    echo.
    echo  Something else is already using port 8000, most likely the backend started from another window.
    echo  Close that window and run this again.
    goto :failed
)

echo  Starting the backend...
start "%BACKEND_TITLE%" /D "%~dp0backend" cmd /k ".venv\Scripts\python.exe -m uvicorn main:app --reload --reload-dir app --timeout-graceful-shutdown 5"

echo  Starting the page...
start "%PAGE_TITLE%" /D "%~dp0frontend" cmd /k "npm run dev -- --port 5173 --strictPort"

echo  Waiting for both to be ready...
set /a TRIES=0

:wait
set /a TRIES+=1
if %TRIES% GTR 300 (
    echo.
    echo  They did not come up in five minutes. Look in the two windows that opened for the reason.
    goto :failed
)
timeout /t 1 /nobreak >nul
curl --silent --fail --max-time 2 --output nul http://127.0.0.1:8000/health
if errorlevel 1 goto :wait
curl --silent --fail --max-time 2 --output nul http://localhost:5173/
if errorlevel 1 goto :wait

echo  Ready. Opening http://localhost:5173
start "" "http://localhost:5173"
echo.
echo  Two windows are left open: the backend and the page. Close them to stop the service.
timeout /t 5 >nul
exit /b 0

:failed
echo.
echo  Nothing more was started.
pause
exit /b 1
