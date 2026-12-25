@echo off
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install-server.ps1" %*
exit /b %errorlevel%
