@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\pythonw.exe" (
  echo Falta el entorno .venv. Ejecuta una vez:  setup.bat
  pause
  exit /b 1
)

:: clipsitord con la interfaz Qt reimplementada (fallback / version anterior)
start "" ".venv\Scripts\pythonw.exe" "run.pyw"
