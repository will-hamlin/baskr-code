@echo off
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install-web-client.ps1" %*
exit /b %errorlevel%
