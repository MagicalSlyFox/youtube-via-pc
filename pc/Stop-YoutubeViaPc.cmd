@echo off
rem Stop only user-mode youtube-via-pc processes of the current user.
setlocal
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0stop-user.ps1"
pause
endlocal
