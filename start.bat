@echo off
rem Starts AI Agent Service on this computer and opens it in a window of its own.
rem
rem   start.bat            If it is already running, only the window is opened. Otherwise the packages are brought up
rem                        to date, the backend and the page are started, and then the window is opened.
rem   start.bat restart    Stops what this file started last time and starts again. Use it after an update.
rem
rem The first run also puts an icon for this file on the desktop.
setlocal EnableExtensions
cd /d "%~dp0"
title AI Agent Service

set "BACKEND_TITLE=AI Agent Service backend"
set "PAGE_TITLE=AI Agent Service page"
set "PYTHON=%~dp0backend\.venv\Scripts\python.exe"
set "URL=http://localhost:5173/code"

echo.
echo  AI Agent Service
echo  ----------------

call :desktop_icon

if /I "%~1"=="restart" goto :stop_first
curl --silent --fail --max-time 2 --output nul http://127.0.0.1:8000/health
if errorlevel 1 goto :stop_first
curl --silent --fail --max-time 2 --output nul http://localhost:5173/
if errorlevel 1 goto :stop_first
echo  Already running. Opening the window.
call :open_window
timeout /t 2 >nul
exit /b 0

:stop_first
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
start "%BACKEND_TITLE%" /MIN /D "%~dp0backend" cmd /k ".venv\Scripts\python.exe -m uvicorn main:app --reload --reload-dir app --timeout-graceful-shutdown 5"

echo  Starting the page...
start "%PAGE_TITLE%" /MIN /D "%~dp0frontend" cmd /k "npm run dev -- --port 5173 --strictPort"

echo  Waiting for both to be ready. The first start after an update can take a couple of minutes...
set /a TRIES=0

:wait
set /a TRIES+=1
if %TRIES% GTR 300 (
    echo.
    echo  They did not come up in five minutes. Look in the two minimised windows for the reason.
    goto :failed
)
timeout /t 1 /nobreak >nul
curl --silent --fail --max-time 2 --output nul http://127.0.0.1:8000/health
if errorlevel 1 goto :wait
curl --silent --fail --max-time 2 --output nul http://localhost:5173/
if errorlevel 1 goto :wait

echo  Ready.
call :open_window
echo.
echo  The backend and the page run in two minimised windows. Close them to stop the service.
timeout /t 5 >nul
exit /b 0

:failed
echo.
echo  Nothing more was started.
pause
exit /b 1

rem Opens the service in a window of its own, with no address bar or tabs, in Chrome or Edge. With neither, in the usual browser.
:open_window
set "APP="
reg query "HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe" >nul 2>&1
if not errorlevel 1 set "APP=chrome"
if not defined APP reg query "HKCU\SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe" >nul 2>&1
if not defined APP if not errorlevel 1 set "APP=chrome"
if not defined APP reg query "HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\msedge.exe" >nul 2>&1
if not defined APP if not errorlevel 1 set "APP=msedge"
if defined APP goto :own_window
start "" "%URL%"
exit /b 0

:own_window
start "" %APP% --app=%URL%
exit /b 0

rem Puts an icon for this file on the desktop when there is not one there. Never worth stopping for if it cannot.
:desktop_icon
set "AAS_BAT=%~f0"
set "AAS_DIR=%~dp0"
set "AAS_ICON=%~dp0frontend\public\app.ico"
powershell -NoProfile -Command "$p = Join-Path ([Environment]::GetFolderPath('Desktop')) 'AI Agent Service.lnk'; if (-not (Test-Path $p)) { $s = (New-Object -ComObject WScript.Shell).CreateShortcut($p); $s.TargetPath = $env:AAS_BAT; $s.WorkingDirectory = $env:AAS_DIR; $s.IconLocation = $env:AAS_ICON; $s.Description = 'Starts AI Agent Service and opens it'; $s.Save(); ' Put an icon on your desktop: AI Agent Service' }" 2>nul
exit /b 0
