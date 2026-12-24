@echo off
setlocal
cd /d "%~dp0"
set PYTHONUTF8=1
if not exist ".venv\Scripts\python.exe" (
  echo SkyDive is not installed yet. Run install.cmd first.
  exit /b 1
)
if exist ".venv\Scripts\pythonw.exe" (
  start "" ".venv\Scripts\pythonw.exe" -m desktop.main
) else (
  start "" ".venv\Scripts\python.exe" -m desktop.main
)
echo SkyDive desktop starting... first model load takes about 7-10 seconds.
echo Log: %CD%\logs\desktop.log
endlocal
