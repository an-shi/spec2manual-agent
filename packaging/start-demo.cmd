@echo off
setlocal
cd /d "%~dp0"
if exist "%~dp0Spec2Manual.exe" (
  "%~dp0Spec2Manual.exe" demo
) else (
  echo [ERROR] Spec2Manual.exe not found in this folder.
  pause
  exit /b 1
)
echo.
echo Demo finished. Open the "runs" folder to view manuals and screenshots.
pause
