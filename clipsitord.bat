@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\pythonw.exe" (
  echo Falta el entorno .venv. Ejecuta una vez:  setup.bat
  pause
  exit /b 1
)

:: clipsitord de escritorio: interfaz original + backend propio editable
:: (se muestra en una ventana propia, sin barra de direcciones)
start "" ".venv\Scripts\pythonw.exe" "desktop.py"
