@echo off
setlocal EnableExtensions
title Instalar Clipsito
cd /d "%~dp0"
set "PYTHONWARNINGS=ignore::UserWarning"

echo ==========================================
echo  Instalacion de Clipsito
echo ==========================================
echo.

set "PY="
for %%V in (3.12 3.11 3.10) do (
  if not defined PY (
    py -%%V -c "import sys" >nul 2>nul && set "PY=py -%%V"
  )
)
if not defined PY (
  where python >nul 2>nul && set "PY=python"
)
if not defined PY (
  echo No se encontro Python. Instala Python 3.12 desde python.org
  echo y vuelve a ejecutar este archivo.
  echo.
  pause
  exit /b 1
)

%PY% -c "import sys; raise SystemExit(0 if (3,10) <= sys.version_info[:2] <= (3,12) else 1)" >nul 2>nul
if errorlevel 1 (
  echo Se necesita Python 3.10, 3.11 o 3.12. Se encontro:
  %PY% --version
  echo.
  pause
  exit /b 1
)

echo Usando: %PY%
%PY% --version
echo.

if exist ".venv\Scripts\python.exe" (
  echo El entorno .venv ya existe. Se reutiliza.
) else (
  echo Creando entorno virtual .venv...
  %PY% -m venv .venv
  if errorlevel 1 goto :fallo
)

set "PYAPP=.venv\Scripts\python.exe"
echo.
echo Actualizando pip...
"%PYAPP%" -m pip install --upgrade pip wheel
if errorlevel 1 goto :fallo

echo.
echo Instalando dependencias de requirements.txt...
"%PYAPP%" -m pip install -r requirements.txt
if errorlevel 1 goto :fallo

echo.
echo Comprobando la instalacion...
"%PYAPP%" -c "import flask, av, faster_whisper, onnxruntime, yt_dlp, numpy, imageio_ffmpeg, httpx, psutil, huggingface_hub, PySide6"
if errorlevel 1 (
  echo Algunas librerias no se pudieron comprobar. Revisa los mensajes de pip.
) else (
  echo Dependencias OK.
)

if /i "%CLIPSITORD_SKIP_MODEL%"=="1" goto :sin_modelo
if exist "modelos\whisper-small\model.bin" goto :sin_modelo
if exist "modelos\whisper-small\model.safetensors" goto :sin_modelo

echo.
set "RESPUESTA="
set /p "RESPUESTA=Descargar modelo de voz Whisper small (aprox. 484 MB)? [S/N]: "
if /i not "%RESPUESTA%"=="S" goto :sin_modelo
echo.
"%PYAPP%" scripts\descargar_modelo.py
if errorlevel 1 (
  echo No se pudo descargar el modelo. Puedes descargarlo mas tarde desde la app.
)

:sin_modelo
echo.
echo ==========================================
echo  Instalacion terminada
echo ==========================================
echo.
echo Para abrir Clipsito ejecuta:  clipsitord.bat
echo.
pause
exit /b 0

:fallo
echo.
echo La instalacion fallo. Revisa el error anterior y vuelve a intentarlo.
echo.
pause
exit /b 1
