@echo off
rem Start YouTube-via-PC as the current user (no administrator rights needed).
setlocal
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0run-user.ps1"
if errorlevel 1 pause
endlocal
