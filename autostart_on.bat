@echo off
cd /d "%~dp0"
if not exist ".venv\.done" (
  echo Please run start.bat once first.
  pause
  exit /b 1
)
powershell -NoProfile -Command "$d=(Get-Location).Path; $l=(New-Object -ComObject WScript.Shell).CreateShortcut([Environment]::GetFolderPath('Startup')+'\Desk-Monitor.lnk'); $l.TargetPath=$d+'\.venv\Scripts\pythonw.exe'; $l.Arguments='desk_monitor.py'; $l.WorkingDirectory=$d; $l.Save()"
start "" ".venv\Scripts\pythonw.exe" desk_monitor.py
echo Desk Monitor now runs in the background and starts with Windows.
pause
