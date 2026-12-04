@echo off
setlocal
cd /d "%~dp0"
if exist "%~dp0.venv\Scripts\spec2manual.exe" (
  "%~dp0.venv\Scripts\spec2manual.exe" desktop
  exit /b %errorlevel%
)
echo [ERROR] .venv\Scripts\spec2manual.exe not found.
echo Run: powershell -ExecutionPolicy Bypass -File scripts\bootstrap.ps1
pause
exit /b 1
