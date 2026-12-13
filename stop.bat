@echo off
setlocal
echo [stop] Looking for a listener on port 7860...
set FOUND=0
for /f "tokens=5" %%a in ('netstat -ano ^| findstr ":7860" ^| findstr "LISTENING"') do (
  taskkill /PID %%a /F >nul 2>nul
  set FOUND=1
)
if "%FOUND%"=="0" (
  echo [stop] Nothing is listening on 7860.
) else (
  echo [stop] Stopped.
)
pause
