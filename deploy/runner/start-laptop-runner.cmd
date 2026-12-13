@echo off
rem Apply the execution policy exception only to this PowerShell process.
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0start-laptop-runner.ps1"
exit /b %errorlevel%
