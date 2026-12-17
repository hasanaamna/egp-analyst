@echo off
rem VDT EGP Analyst: starts the offline engine (this PC only, 127.0.0.1) and opens the app in its own window.
rem The engine runs without a window. To stop it, use "Stop EGP Analyst.bat". Its messages go to egp_engine.log.
cd /d "%~dp0"
rem Use the first Python that already has numpy and pandas.
set PY=
python -c "import numpy, pandas" >nul 2>nul && set PY=python
if not defined PY py -3 -c "import numpy, pandas" >nul 2>nul && set PY=py -3
if defined PY goto run
rem None has them: install into the first Python found (needs internet once).
where python >nul 2>nul && set PY=python
if not defined PY where py >nul 2>nul && set PY=py -3
if not defined PY (
  echo Python 3 is not installed. Install it from https://www.python.org/downloads/ ^(tick "Add python.exe to PATH"^), then run this again.
  pause
  exit /b 1
)
echo First start: installing numpy and pandas for the engine...
%PY% -m ensurepip --user >nul 2>nul
%PY% -m pip install --user numpy pandas
%PY% -c "import numpy, pandas" >nul 2>nul || ( echo Could not install numpy and pandas. & pause & exit /b 1 )
:run
rem Start the engine with no window. Extra options such as --no-window are passed on.
echo Starting EGP Analyst ...
powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process -WindowStyle Hidden -FilePath cmd.exe -ArgumentList '/c %PY% -u backend\egp_engine.py %* >> egp_engine.log 2>&1'" || start "EGP Analyst engine (close to stop)" /min %PY% backend\egp_engine.py %*
rem Wait until the engine answers (up to 10 seconds), otherwise say so.
powershell -NoProfile -ExecutionPolicy Bypass -Command "$p = 8765; if ($env:EGP_PORT) { $p = [int]$env:EGP_PORT }; for ($i = 0; $i -lt 40; $i++) { try { Invoke-WebRequest -UseBasicParsing -Uri ('http://127.0.0.1:' + $p + '/api/ping') -TimeoutSec 1 | Out-Null; exit 0 } catch { Start-Sleep -Milliseconds 250 } }; exit 1"
if errorlevel 1 (
  echo.
  echo The engine did not start. The reason is in egp_engine.log in this folder.
  pause
)
