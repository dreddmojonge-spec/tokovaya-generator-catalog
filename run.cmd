@echo off
setlocal
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" goto install
where py.exe >nul 2>&1
if errorlevel 1 goto bundled
py -3 -m venv .venv
if errorlevel 1 goto failed
goto install

:bundled
set "CATALOG_PYTHON=%USERPROFILE%\.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe"
if exist "%CATALOG_PYTHON%" goto make_env
set "CATALOG_PYTHON=python"
:make_env
"%CATALOG_PYTHON%" -m venv .venv
if errorlevel 1 goto failed

:install
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -q -r requirements.txt
if errorlevel 1 goto failed
echo Open http://127.0.0.1:8731/ in your browser. Press Ctrl+C to stop.
".venv\Scripts\python.exe" -m app
if not errorlevel 1 exit /b 0

:failed
echo Check the error above. This project uses Python 3.12 or newer.
pause
exit /b 1
