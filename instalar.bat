@echo off
setlocal EnableExtensions
title Instalar Clipsito
set "PYTHONWARNINGS=ignore::UserWarning"

set "ORIGEN=%~dp0"
if "%ORIGEN:~-1%"=="\" set "ORIGEN=%ORIGEN:~0,-1%"
if not defined CLIPSITORD_INSTALL_DIR set "CLIPSITORD_INSTALL_DIR=%LOCALAPPDATA%\Programs\Clipsito"
set "DESTINO=%CLIPSITORD_INSTALL_DIR%"

echo ==========================================
echo  Instalador de Clipsito
echo ==========================================
echo.
echo Origen:  %ORIGEN%
echo Destino: %DESTINO%
echo.

if not exist "%ORIGEN%\setup.bat" goto :sin_origen
if not exist "%ORIGEN%\desktop.py" goto :sin_origen
if not exist "%ORIGEN%\requirements.txt" goto :sin_origen

echo [1/5] Copiando archivos...
robocopy "%ORIGEN%" "%DESTINO%" /E /COPY:DAT /DST /R:1 /W:1 /NFL /NDL /NJH /NJS /XD .git .venv .cache __pycache__ datos samples /XF *.log *.bak* *.lnk >nul
if errorlevel 8 goto :fallo

echo [2/5] Instalando dependencias...
set "CLIPSITORD_SKIP_MODEL=1"
echo. | call "%DESTINO%\setup.bat"
if errorlevel 1 goto :fallo
if not exist "%DESTINO%\.venv\Scripts\pythonw.exe" goto :fallo

echo [3/5] Comprobando modelo de voz...
"%DESTINO%\.venv\Scripts\python.exe" "%DESTINO%\scripts\descargar_modelo.py"
if errorlevel 1 echo Aviso: no se pudo descargar el modelo ahora; la app lo descargara al abrirla.

echo [4/5] Creando accesos directos...
set "CLIPSITORD_INSTALL_DIR=%DESTINO%"
set "PS1=%TEMP%\clipsito_accesos.ps1"
call :escribir_ps1 > "%PS1%"
powershell -NoProfile -ExecutionPolicy Bypass -File "%PS1%"
if errorlevel 1 goto :fallo
del /f /q "%PS1%" >nul 2>&1

echo [5/5] Anadiendo desinstalador...
call :escribir_desinstalador > "%DESTINO%\desinstalar.bat"

echo.
echo ==========================================
echo  Clipsito instalado correctamente
echo ==========================================
echo.
echo Abre Clipsito desde el acceso directo del Escritorio o del menu Inicio.
echo Tus ajustes y clips se conservan: viven en %%LOCALAPPDATA%%\clipsitord\datos
echo.
pause
exit /b 0

:sin_origen
echo No se encontro la carpeta de instalacion del proyecto.
echo Ejecuta instalar.bat desde la carpeta donde estan setup.bat y desktop.py.
echo.
pause
exit /b 1

:fallo
echo.
echo La instalacion fallo. Revisa los mensajes anteriores y vuelve a intentarlo.
echo.
pause
exit /b 1

:escribir_ps1
echo $ErrorActionPreference = 'Stop'
echo $dest = $env:CLIPSITORD_INSTALL_DIR
echo $ws = New-Object -ComObject WScript.Shell
echo $desktop = [Environment]::GetFolderPath('Desktop')
echo $menu = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs'
echo $exe = Join-Path $dest 'Clipsito.exe'
echo $pyw = Join-Path $dest '.venv\Scripts\pythonw.exe'
echo $target = $exe
echo if (-not (Test-Path $exe)) { $target = $pyw }
echo $args = ''
echo if ($target -eq $pyw) { $args = '"' + (Join-Path $dest 'desktop.py') + '"' }
echo $icon = Join-Path $dest 'assets\clipsito.ico'
echo $dirs = @($desktop, $menu)
echo foreach ($dir in $dirs) {
echo     $lnk = Join-Path $dir 'Clipsito.lnk'
echo     $s = $ws.CreateShortcut($lnk)
echo     $s.TargetPath = $target
echo     $s.Arguments = $args
echo     $s.WorkingDirectory = $dest
echo     $s.Description = 'Clipsito - Editor de clips verticales'
echo     if (Test-Path $icon) { $s.IconLocation = "$icon,0" }
echo     $s.Save()
echo }
echo $uninst = Join-Path $menu 'Desinstalar Clipsito.lnk'
echo $s = $ws.CreateShortcut($uninst)
echo $s.TargetPath = Join-Path $dest 'desinstalar.bat'
echo $s.WorkingDirectory = $dest
echo $s.Description = 'Desinstalar Clipsito'
echo $s.Save()
exit /b

:escribir_desinstalador
echo @echo off
echo setlocal
echo set "DIR=%%~dp0"
echo set /p "CONF=Desinstalar Clipsito? [S/N]: "
echo if /i not "%%CONF%%"=="S" exit /b 0
echo echo Cerrando accesos directos...
echo powershell -NoProfile -ExecutionPolicy Bypass -Command "$ws=New-Object -ComObject WScript.Shell;$d=[Environment]::GetFolderPath('Desktop');$m=Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs';Remove-Item -LiteralPath (Join-Path $d 'Clipsito.lnk'),(Join-Path $m 'Clipsito.lnk'),(Join-Path $m 'Desinstalar Clipsito.lnk') -Force -ErrorAction SilentlyContinue"
echo cd /d "%%TEMP%%"
echo rmdir /s /q "%%DIR%%"
echo echo Clipsito desinstalado.
echo pause
exit /b
