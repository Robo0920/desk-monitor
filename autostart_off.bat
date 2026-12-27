@echo off
del "%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\Desk-Monitor.lnk" 2>nul
echo Autostart is off. A running monitor stops at the next restart.
pause
