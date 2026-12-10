@echo off
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0ghcp.ps1" %*
exit /b %ERRORLEVEL%
