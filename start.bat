@echo off
cd /d "%~dp0"
if not exist ".venv\.done" (
  echo First start, this takes a moment ...
  if not exist ".venv\Scripts\python.exe" py -3 -m venv .venv || goto error
  ".venv\Scripts\python.exe" -m pip install -q --disable-pip-version-check -r requirements.txt || goto error
  echo ok> ".venv\.done"
)
".venv\Scripts\python.exe" desk_monitor.py %*
if errorlevel 1 goto error
exit /b 0
:error
echo.
echo Something went wrong, see above. Python 3.11 or newer is needed: https://www.python.org
pause
exit /b 1
