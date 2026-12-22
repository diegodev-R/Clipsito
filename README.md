# Clipsito

Editor local de clips verticales (1080x1920) con deteccion automatica de momentos,
subtitulos karaoke y reencuadre siguiendo caras. Sin plan de pago y sin marca de agua.

![Interfaz de Clipsito](docs/captura.png)

## Requisitos

- Windows 10 u 11.
- Python 3.10, 3.11 o 3.12 (se recomienda 3.12).
- Conexion a internet para instalar librerias y, la primera vez, descargar el modelo Whisper.

## Instalacion

Doble clic en `instalar.bat` (no necesita permisos de administrador). Hace todo
automaticamente:

1. Copia la aplicacion a `%LOCALAPPDATA%\Programs\Clipsito`.
2. Crea el entorno virtual e instala todas las dependencias.
3. Descarga el modelo de voz Whisper small si no esta presente.
4. Crea el acceso directo **Clipsito** en el Escritorio y en el menu Inicio,
   con el icono de la app, y añade **Desinstalar Clipsito** al menu Inicio.

Al terminar, abre Clipsito directamente desde el acceso directo del Escritorio.
Tus ajustes y clips se conservan porque viven fuera de la carpeta de instalacion.

Para instalar en otra carpeta: `set CLIPSITORD_INSTALL_DIR=C:\ruta\Clipsito`

## Instalacion manual (desarrollo)

Si solo quieres preparar el proyecto en su propia carpeta:

```bat
setup.bat
```

`setup.bat` busca Python 3.12/3.11/3.10, crea `.venv`, instala `requirements.txt`
y pregunta si quieres descargar el modelo Whisper small (unos 484 MB).
Para omitir la pregunta: `set CLIPSITORD_SKIP_MODEL=1`

## Ejecutar

En la instalacion: abre el acceso directo **Clipsito** del Escritorio.
Desde el codigo fuente: `clipsitord.bat` (y `clipsitord-qt.bat`, interfaz Qt alternativa mas antigua).

El servidor se abre en `http://127.0.0.1:5077/`. Si el proceso muere, el lanzador
lo reinicia y la ventana se recarga sola al volver.

## Datos y privacidad

- Los datos de la app viven en `%LOCALAPPDATA%\clipsitord\datos` y se pueden cambiar
  con la variable `CLIPSITORD_DATA` o el flag `--datos`.
- Los cortes terminados se guardan por defecto en `Videos\clipsitord` del usuario.
- No se versionan `.venv`, `.cache`, logs, sesiones, reportes, credenciales ni modelos grandes.
- Las claves de YouTube/TikTok se introducen desde la interfaz y se guardan fuera del repositorio.
- `clipsitord.json` solo contiene valores por defecto; no guarda rutas personales ni secretos.

## Estructura

```text
instalar.bat           instalador automatico + accesos directos + desinstalador
setup.bat              prepara .venv, dependencias y modelo en esta carpeta
clipsitord.bat         lanzador recomendado (ventana + servidor)
clipsitord-qt.bat      lanzador Qt alternativo
clipsitord.json        valores por defecto sin datos personales
server.py              punto de entrada del backend Flask
desktop.py             lanzador de escritorio y vigilancia del servidor
servidor/
  config.py            rutas y ajustes de fabrica
  almacen.py           ajustes, plantillas, favoritos y almacenamiento
  modelo.py            sesiones y clips
  contexto.py          objetos compartidos
  trabajos.py          colas, render, transcripcion y descarga de modelos
  video.py             renderizador vertical (blur/crop/gaming/sports, ASS)
  movil.py             pasarela movil, emparejado y tunel opcional
  api.py               rutas HTTP
web/
  index.html           interfaz principal
  movil.html           PWA para controlar desde el movil
  cargando.html        pantalla de carga local
  static/              fuentes, idiomas, iconos y modelos pequenos
app/                   motor compartido (media, transcribe, moments, reframe, ...)
assets/                fuentes y modelos de apoyo
modelos/               modelos Whisper descargados (ignorados por Git)
scripts/               utilidades de desarrollo y descarga de modelos
docs/                  captura de pantalla
lanzador/              codigo fuente del lanzador de Windows
```

## Modelos

- Voz: `modelos\whisper-small`. Lo descarga `setup.bat` o la propia app desde Hugging Face.
  `ctranslate2` queda fijado en `4.4.0` porque versiones posteriores pueden fallar al cargar Whisper.
- Caras: `web\static\models\ultraface-320.onnx` (copia tambien en `assets\`).
- Sonidos: `assets\sonidos\yamnet.onnx` y `yamnet.data` (YAMNet, Apache 2.0).

## Controlar desde el movil

La opcion *Controlar desde el movil* levanta una pasarela en el puerto 5078.
El movil entra en `http://<IP-del-PC>:5078/m/` y se empareja con un codigo de un solo uso.
El acceso remoto fuera de casa es opcional y requiere `cloudflared` instalado por separado.
