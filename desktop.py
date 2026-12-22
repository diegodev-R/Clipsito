"""Clipsito de escritorio: la app completa en una ventana propia.

Arranca el backend propio (``server.py``, paquete ``servidor``), que sirve la
interfaz y la API, y la muestra en una ventana de escritorio sin barra de
direcciones:

1. Ventana nativa WebView2 (pywebview) si esta disponible.
2. Ventana ``--app`` de un navegador Chromium (Brave, Chrome, Edge, Vivaldi).
3. Navegador por defecto, como ultimo recurso.

El servidor y todos sus hijos (ffmpeg, yt-dlp) viven dentro de un Job Object con
``KILL_ON_JOB_CLOSE``: si el lanzador muere, no quedan procesos huerfanos.
"""
from __future__ import annotations

import argparse
import ctypes
import ctypes.wintypes as wt
import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

NOMBRE = "clipsitord"
TITULO = "Clipsito"


# --------------------------------------------------------------------------- #
# Rutas
# --------------------------------------------------------------------------- #
def _local_appdata() -> Path:
    base = os.environ.get("LOCALAPPDATA")
    return Path(base) if base else Path.home() / "AppData" / "Local"


@dataclass
class Config:
    base_dir: Path
    python: Path
    data_dir: Path
    state_dir: Path
    port: int = 5077
    ventana: str = "auto"  # auto | webview | navegador | predeterminado
    debug: bool = False
    sin_ventana: bool = False

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/?app=1"

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/"


# --------------------------------------------------------------------------- #
# Registro
# --------------------------------------------------------------------------- #
def _imprimir(texto: str) -> None:
    """print seguro: pythonw no tiene stdout."""
    if sys.stdout is not None:
        try:
            print(texto, flush=True)
        except Exception:
            pass


def _rotar(ruta: Path, copias: int = 4) -> None:
    """server.log -> .1 -> .2 -> .3 -> .4 (igual que el lanzador original)."""
    if not ruta.exists() or ruta.stat().st_size == 0:
        return
    try:
        ultimo = ruta.with_name(f"{ruta.name}.{copias}")
        if ultimo.exists():
            ultimo.unlink()
        for i in range(copias - 1, 0, -1):
            origen = ruta.with_name(f"{ruta.name}.{i}")
            if origen.exists():
                os.replace(origen, ruta.with_name(f"{ruta.name}.{i + 1}"))
        os.replace(ruta, ruta.with_name(f"{ruta.name}.1"))
    except OSError:
        pass


class Registro:
    def __init__(self, ruta: Path) -> None:
        self.ruta = ruta

    def escribir(self, mensaje: str) -> None:
        linea = time.strftime("[%d/%m/%Y %H:%M:%S] ") + mensaje
        _imprimir(linea)
        try:
            self.ruta.parent.mkdir(parents=True, exist_ok=True)
            if self.ruta.exists() and self.ruta.stat().st_size > 1_000_000:
                _rotar(self.ruta, 2)
            with self.ruta.open("a", encoding="utf-8") as fm:
                fm.write(linea + "\n")
        except OSError:
            pass

    def cola(self, lineas: int = 25) -> str:
        try:
            texto = self.ruta.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""
        return "\n".join(texto.splitlines()[-lineas:])


# --------------------------------------------------------------------------- #
# Avisos nativos
# --------------------------------------------------------------------------- #
def aviso(texto: str, *, error: bool = False, titulo: str = TITULO) -> None:
    icono = 0x00000010 if error else 0x00000040
    try:
        ctypes.windll.user32.MessageBoxW(None, texto, titulo, icono | 0x00040000)
    except Exception:
        _imprimir(f"{titulo}: {texto}")


# --------------------------------------------------------------------------- #
# Protecciones del lanzador
# --------------------------------------------------------------------------- #
_MUTEX: list = []


def _tomar_instancia() -> bool:
    """Evita dos lanzadores a la vez (doble clic, accesos repetidos).

    El bloqueo se libera solo cuando el proceso termina, así que nunca se
    queda «pillado» tras un cierre inesperado.
    """
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateMutexW.restype = wt.HANDLE
        k32.CreateMutexW.argtypes = [wt.LPVOID, wt.BOOL, wt.LPCWSTR]
        handle = k32.CreateMutexW(None, False, "Local\\clipsitord-launcher")
        if not handle:
            return True
        if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
            return False
        _MUTEX.append(handle)
        return True
    except Exception:
        return True


def _instalar_hooks(log: Registro) -> None:
    """Con pythonw no hay consola: sin esto, un fallo deja la app «cerrada» sin
    rastro. Cualquier excepción queda escrita en launcher.log."""
    def _fallo(tipo, valor, tb) -> None:
        try:
            import traceback
            detalle = "".join(traceback.format_exception(tipo, valor, tb))
            log.escribir("FALLO NO CONTROLADO:\n" + detalle[-4000:])
        except Exception:
            pass

    sys.excepthook = _fallo
    try:
        import threading
        def _fallo_hilo(args) -> None:
            _fallo(args.exc_type, args.exc_value, args.exc_traceback)
        threading.excepthook = _fallo_hilo
    except Exception:
        pass


# --------------------------------------------------------------------------- #
# Job Object (matar hijos al cerrar)
# --------------------------------------------------------------------------- #
class _IoCounters(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_ulonglong),
        ("WriteOperationCount", ctypes.c_ulonglong),
        ("OtherOperationCount", ctypes.c_ulonglong),
        ("ReadTransferCount", ctypes.c_ulonglong),
        ("WriteTransferCount", ctypes.c_ulonglong),
        ("OtherTransferCount", ctypes.c_ulonglong),
    ]


class _BasicLimits(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", ctypes.c_uint32),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", ctypes.c_uint32),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", ctypes.c_uint32),
        ("SchedulingClass", ctypes.c_uint32),
    ]


class _ExtendedLimits(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _BasicLimits),
        ("IoInfo", _IoCounters),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


class Job:
    """Job Object con KILL_ON_JOB_CLOSE; el lanzador se incluye a si mismo."""

    KILL_ON_JOB_CLOSE = 0x00002000
    EXTENDED_LIMIT_INFORMATION = 9

    def __init__(self, log: Registro | None = None) -> None:
        self.handle = None
        self._log = log
        try:
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.CreateJobObjectW.restype = wt.HANDLE
            job = k32.CreateJobObjectW(None, None)
            if not job:
                raise ctypes.WinError(ctypes.get_last_error())
            info = _ExtendedLimits()
            info.BasicLimitInformation.LimitFlags = self.KILL_ON_JOB_CLOSE
            ok = k32.SetInformationJobObject(
                wt.HANDLE(job),
                self.EXTENDED_LIMIT_INFORMATION,
                ctypes.byref(info),
                ctypes.sizeof(info),
            )
            if not ok:
                raise ctypes.WinError(ctypes.get_last_error())
            self.handle = job
            self._k32 = k32
        except Exception as exc:  # pragma: no cover - depende del sistema
            if log:
                log.escribir(f"Job Object no disponible: {exc}")

    def asignar_propio(self) -> None:
        if not self.handle:
            return
        try:
            k32 = self._k32
            k32.GetCurrentProcess.restype = wt.HANDLE
            actual = k32.GetCurrentProcess()
            if not k32.AssignProcessToJobObject(wt.HANDLE(self.handle), wt.HANDLE(actual)):
                raise ctypes.WinError(ctypes.get_last_error())
            if self._log:
                self._log.escribir("Job Object activo: los hijos moriran con el lanzador")
        except Exception as exc:  # pragma: no cover
            if self._log:
                self._log.escribir(f"No se pudo asignar el proceso al Job: {exc}")


# --------------------------------------------------------------------------- #
# HTTP
# --------------------------------------------------------------------------- #
def _http(url: str, *, metodo: str = "GET", cabeceras: dict | None = None,
          espera: float = 3.0, cuerpo: bytes | None = None) -> tuple[int, bytes]:
    peticion = urllib.request.Request(url, method=metodo, headers=cabeceras or {}, data=cuerpo)
    with urllib.request.urlopen(peticion, timeout=espera) as respuesta:
        return respuesta.status, respuesta.read()


def es_servidor_clipsito(port: int) -> bool:
    try:
        _, cuerpo = _http(f"http://127.0.0.1:{port}/", espera=2.5)
    except (urllib.error.URLError, OSError, ValueError):
        return False
    except Exception:
        return False
    return b"<title>Clipsito</title>" in cuerpo


def puerto_en_uso(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.4)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def puerto_libre(desde: int, hasta: int = 5199) -> int:
    for port in range(max(1024, desde), hasta + 1):
        if not puerto_en_uso(port):
            return port
    raise RuntimeError("No hay puertos libres para el servidor")


def esperar_servidor(port: int, proceso: subprocess.Popen | None, limite: float = 120.0) -> bool:
    inicio = time.time()
    while time.time() - inicio < limite:
        if proceso is not None and proceso.poll() is not None:
            return False
        try:
            estado, _ = _http(f"http://127.0.0.1:{port}/api/sessions", espera=2.0)
            if estado == 200:
                return True
        except Exception:
            pass
        time.sleep(0.35)
    return False


def apagar_servidor(port: int) -> bool:
    try:
        estado, _ = _http(
            f"http://127.0.0.1:{port}/api/shutdown",
            metodo="POST",
            cabeceras={"X-Clipsito": "1"},
            cuerpo=b"",
            espera=5.0,
        )
        return estado == 200
    except Exception:
        return False


# --------------------------------------------------------------------------- #
# Servidor propio
# --------------------------------------------------------------------------- #
def arrancar_servidor(cfg: Config, log: Registro) -> tuple[subprocess.Popen | None, object]:
    log_servidor = cfg.state_dir / "server.log"
    cfg.state_dir.mkdir(parents=True, exist_ok=True)
    _rotar(log_servidor, 4)
    cfg.data_dir.mkdir(parents=True, exist_ok=True)

    entorno = os.environ.copy()
    entorno.update(
        {
            "CLIPSITORD_DATA": str(cfg.data_dir),
            "CLIPSITORD_PORT": str(cfg.port),
            "PORT": str(cfg.port),
            "PYTHONUTF8": "1",
            "PYTHONIOENCODING": "utf-8",
            "PYTHONUNBUFFERED": "1",
            "PYTHONNOUSERSITE": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONWARNINGS": "ignore::UserWarning",
        }
    )
    banderas = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    salida = log_servidor.open("ab", buffering=0)
    log.escribir(f"Arrancando servidor: {cfg.python} server.py (cwd={cfg.base_dir})")
    proceso = subprocess.Popen(
        [
            str(cfg.python),
            str(cfg.base_dir / "server.py"),
            "--puerto",
            str(cfg.port),
            "--datos",
            str(cfg.data_dir),
        ],
        cwd=str(cfg.base_dir),
        env=entorno,
        stdin=subprocess.DEVNULL,
        stdout=salida,
        stderr=subprocess.STDOUT,
        creationflags=banderas,
        close_fds=True,
    )
    log.escribir(f"Servidor PID {proceso.pid} en http://127.0.0.1:{cfg.port}")
    return proceso, salida


# --------------------------------------------------------------------------- #
# Ventana
# --------------------------------------------------------------------------- #
def pagina_de_carga(cfg: Config) -> str:
    """Pantalla de carga propia, apuntando al puerto real."""
    original = cfg.base_dir / "web" / "cargando.html"
    try:
        html = original.read_text(encoding="utf-8", errors="replace")
        html = html.replace("5077", str(cfg.port))
    except OSError:
        html = (
            '<!doctype html><html><head><meta charset="utf-8"><title>Clipsito</title></head>'
            '<body style="margin:0;background:#0d0e11;color:#eceef2;font:15px Segoe UI,sans-serif;'
            'display:flex;align-items:center;justify-content:center;height:100vh;flex-direction:column;gap:18px">'
            '<div style="font-weight:800;font-size:28px">Clip<span style="color:#ff3b47">sito</span></div>'
            '<div style="color:#8b91a0">Arrancando.</div>'
            f'<script>var t=0;function p(){{var i=new Image();i.onload=function(){{'
            f"location.replace('http://127.0.0.1:{cfg.port}/?app=1')}};i.onerror=function(){{t++;"
            "if(t==15){document.body.lastChild.textContent='La primera vez puede tardar hasta un minuto.'}"
            f"setTimeout(p,700)}};i.src='http://127.0.0.1:{cfg.port}/static/icon.png?'+Date.now()}}p()</script>"
            "</body></html>"
        )
    destino = cfg.state_dir / "cargando.html"
    cfg.state_dir.mkdir(parents=True, exist_ok=True)
    destino.write_text(html, encoding="utf-8")
    return destino.as_uri()


def abrir_webview(cfg: Config, url: str, log: Registro) -> bool:
    try:
        import webview  # type: ignore
    except Exception as exc:
        log.escribir(f"pywebview no disponible ({exc}); se usa un navegador")
        return False

    try:
        webview.create_window(
            TITULO,
            url,
            width=1360,
            height=880,
            min_size=(1000, 640),
            background_color="#0d0e11",
            text_select=True,
        )
        webview.start(
            gui="edgechromium",
            storage_path=str(cfg.state_dir / "webview"),
            private_mode=False,
            debug=cfg.debug,
        )
        return True
    except Exception as exc:
        log.escribir(f"Fallo al abrir la ventana WebView2: {exc}")
        return False


def buscar_navegador() -> Path | None:
    propio = os.environ.get("CLIPSITORD_BROWSER")
    if propio and Path(propio).is_file():
        return Path(propio)

    pf = Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
    pf86 = Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"))
    local = _local_appdata()
    candidatos = [
        pf / "BraveSoftware" / "Brave-Browser" / "Application" / "brave.exe",
        pf86 / "BraveSoftware" / "Brave-Browser" / "Application" / "brave.exe",
        local / "BraveSoftware" / "Brave-Browser" / "Application" / "brave.exe",
        pf / "Google" / "Chrome" / "Application" / "chrome.exe",
        pf86 / "Google" / "Chrome" / "Application" / "chrome.exe",
        local / "Google" / "Chrome" / "Application" / "chrome.exe",
        pf86 / "Microsoft" / "Edge" / "Application" / "msedge.exe",
        pf / "Microsoft" / "Edge" / "Application" / "msedge.exe",
        local / "Microsoft" / "Edge" / "Application" / "msedge.exe",
        pf / "Vivaldi" / "Application" / "vivaldi.exe",
        local / "Vivaldi" / "Application" / "vivaldi.exe",
    ]
    for cand in candidatos:
        if cand.is_file():
            return cand
    return None


def _proceso_vivo(pid: int) -> bool:
    """Comprueba si sigue vivo un proceso de Windows con ese PID."""
    if not pid or pid <= 0:
        return False
    try:
        kernel = ctypes.windll.kernel32
        proc = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not proc:
            return False
        try:
            codigo = wt.DWORD()
            kernel.GetExitCodeProcess(proc, ctypes.byref(codigo))
            return codigo.value == 259  # STILL_ACTIVE
        finally:
            kernel.CloseHandle(proc)
    except Exception:
        return False


def _limpiar_perfiles(cfg: Config, actual: Path) -> None:
    """Borra perfiles de ventana de lanzamientos que ya no existen."""
    import shutil

    try:
        for item in cfg.state_dir.glob("ventana_*"):
            if not item.is_dir() or item == actual:
                continue
            try:
                pid = int(item.name.rsplit("_", 1)[-1])
            except ValueError:
                continue
            if not _proceso_vivo(pid):
                shutil.rmtree(item, ignore_errors=True)
    except Exception:
        pass


def abrir_navegador_app(cfg: Config, url: str, log: Registro) -> bool:
    exe = buscar_navegador()
    if exe is None:
        return False
    # Un perfil distinto por lanzamiento. Si se reutilizaba «ventana» y quedaba
    # una ventana anterior, brave.exe le entregaba la URL a esa instancia y
    # salía al instante: parecía que la ventana se había cerrado y Clipsito
    # apagaba el servidor. Con perfil propio, Popen espera a la ventana real.
    perfil = cfg.state_dir / f"ventana_{os.getpid()}"
    perfil.mkdir(parents=True, exist_ok=True)
    _limpiar_perfiles(cfg, perfil)
    argumentos = [
        str(exe),
        f"--app={url}",
        f"--user-data-dir={perfil}",
        "--window-size=1360,880",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-features=Translate,msEdgeSidebarV2",
        "--autoplay-policy=no-user-gesture-required",
    ]
    log.escribir(f"Ventana de aplicacion con {exe.name}")
    try:
        proceso = subprocess.Popen(argumentos, close_fds=True)
    except OSError as exc:
        log.escribir(f"No se pudo abrir {exe}: {exc}")
        return False
    proceso.wait()
    return True


def abrir_navegador_predeterminado(cfg: Config, url: str, log: Registro) -> None:
    log.escribir("Abriendo el navegador predeterminado (sin ventana propia)")
    try:
        os.startfile(url)  # type: ignore[attr-defined]
    except OSError as exc:
        log.escribir(f"No se pudo abrir el navegador: {exc}")
        aviso(f"No se encontro una ventana disponible.\nAbre esta direccion:\n{url}", error=True)


def abrir_ventana(cfg: Config, url: str, log: Registro) -> None:
    modo = cfg.ventana
    if modo in ("auto", "webview"):
        if abrir_webview(cfg, url, log):
            return
        if modo == "webview":
            aviso("No se pudo abrir la ventana WebView2.\nSe intentara con un navegador.", error=True)
    if modo in ("auto", "webview", "navegador"):
        if abrir_navegador_app(cfg, url, log):
            return
        if modo == "navegador":
            aviso("No se encontro Brave, Chrome ni Edge.\nSe abrira el navegador predeterminado.", error=True)
    abrir_navegador_predeterminado(cfg, url, log)


# --------------------------------------------------------------------------- #
# Argumentos y configuracion
# --------------------------------------------------------------------------- #
def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="clipsitord",
        description="Clipsito: la app completa (interfaz y backend propios) en una ventana de escritorio.",
    )
    p.add_argument("--ventana", choices=["auto", "webview", "navegador", "predeterminado"],
                   default="auto", help="tipo de ventana (por defecto auto)")
    p.add_argument("--puerto", type=int, help="puerto del servidor (por defecto 5077)")
    p.add_argument("--datos", help="carpeta de datos (por defecto %%LOCALAPPDATA%%\\clipsitord\\datos)")
    p.add_argument("--sin-ventana", action="store_true",
                   help="arranca el servidor sin abrir ventana (diagnostico)")
    p.add_argument("--debug", action="store_true", help="activa las herramientas de WebView2")
    return p


def resolver(args: argparse.Namespace) -> Config:
    local = _local_appdata()
    base_dir = Path(__file__).resolve().parent
    venv_python = base_dir / ".venv" / "Scripts" / "python.exe"
    python = venv_python if venv_python.is_file() else Path(sys.executable)
    datos = (
        args.datos
        or os.environ.get("CLIPSITORD_DATA")
        or str(local / NOMBRE / "datos")
    )
    puerto = args.puerto or int(os.environ.get("CLIPSITORD_PORT") or 5077)
    return Config(
        base_dir=base_dir,
        python=python,
        data_dir=Path(datos),
        state_dir=local / NOMBRE,
        port=puerto,
        ventana=args.ventana,
        debug=args.debug,
        sin_ventana=args.sin_ventana,
    )


def comprobar_instalacion(cfg: Config) -> str | None:
    if not (cfg.base_dir / "server.py").is_file():
        return f"No se encontro el servidor propio de Clipsito:\n{cfg.base_dir}"
    if not (cfg.base_dir / "servidor" / "api.py").is_file():
        return f"No se encontro el backend editable (servidor\\):\n{cfg.base_dir}"
    if not (cfg.base_dir / "web" / "index.html").is_file():
        return f"No se encontro la interfaz (web\\index.html):\n{cfg.base_dir}"
    if not cfg.python.is_file():
        return f"No se encontro Python con las dependencias:\n{cfg.python}"
    return None


# --------------------------------------------------------------------------- #
# Principal
# --------------------------------------------------------------------------- #
def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    cfg = resolver(args)
    cfg.state_dir.mkdir(parents=True, exist_ok=True)
    log = Registro(cfg.state_dir / "launcher.log")
    _instalar_hooks(log)
    log.escribir(f"--- {NOMBRE} ---")
    log.escribir(f"Datos: {cfg.data_dir}")

    if not _tomar_instancia():
        log.escribir("Ya hay otra ventana de Clipsito abierta: no se abre otra")
        return 0

    try:
        return _ejecutar(cfg, log)
    except SystemExit:
        raise
    except Exception:  # noqa: BLE001
        import traceback
        log.escribir("FALLO NO CONTROLADO:\n" + traceback.format_exc()[-4000:])
        return 1


def _ejecutar(cfg: Config, log: Registro) -> int:
    problema = comprobar_instalacion(cfg)
    if problema:
        log.escribir(problema.replace("\n", " "))
        aviso(problema, error=True)
        return 2

    # Por defecto el servidor NO muere con el lanzador: si la ventana se cierra
    # de golpe (o el lanzador falla) una grabación en curso sigue viva y se
    # recupera al abrir la app otra vez. Antes el Job Object mataba también el
    # servidor y la grabación, dejando los cortes a medias.
    job = Job(log)
    if os.environ.get("CLIPSITORD_KILL_ON_CLOSE") == "1":
        job.asignar_propio()
    else:
        log.escribir("Si el lanzador se cierra de golpe, el servidor y la grabación siguen")

    propio = True
    proceso = None
    salida = None

    if puerto_en_uso(cfg.port):
        if es_servidor_clipsito(cfg.port):
            propio = False
            log.escribir(f"Ya hay un Clipsito en el puerto {cfg.port}: se reutiliza")
        else:
            libre = puerto_libre(cfg.port + 1)
            log.escribir(f"Puerto {cfg.port} ocupado por otro programa; se usa {libre}")
            cfg.port = libre

    if propio:
        try:
            proceso, salida = arrancar_servidor(cfg, log)
        except OSError as exc:
            log.escribir(f"No se pudo arrancar el servidor: {exc}")
            aviso(f"No se pudo arrancar el servidor de Clipsito.\n\n{exc}", error=True)
            return 3

        if not esperar_servidor(cfg.port, proceso):
            log.escribir("El servidor no respondio a tiempo")
            cola = log.cola(18)
            aviso(
                "El servidor de Clipsito no respondio.\n\n"
                f"Registro: {cfg.state_dir / 'server.log'}\n\n{cola}",
                error=True,
            )
            return 4
        log.escribir("Servidor listo")

    url = pagina_de_carga(cfg) if propio else cfg.url
    estado = {"proceso": proceso, "salida": salida}
    parar_vigilancia = threading.Event()

    if propio and not cfg.sin_ventana:
        def vigilar_servidor() -> None:
            reinicios = 0
            while not parar_vigilancia.wait(1.0):
                actual = estado["proceso"]
                if actual is None or actual.poll() is None:
                    continue
                if reinicios >= 3:
                    log.escribir("El servidor se ha detenido varias veces; se deja de reiniciar")
                    return
                reinicios += 1
                log.escribir(
                    f"El servidor se detuvo inesperadamente (codigo {actual.returncode}); "
                    "se reinicia"
                )
                if estado["salida"] is not None:
                    try:
                        estado["salida"].close()
                    except OSError:
                        pass
                try:
                    nuevo, salida_nueva = arrancar_servidor(cfg, log)
                except OSError as exc:
                    log.escribir(f"No se pudo reiniciar el servidor: {exc}")
                    return
                if not esperar_servidor(cfg.port, nuevo, limite=30):
                    log.escribir("El servidor reiniciado no respondio")
                    return
                estado["proceso"] = nuevo
                estado["salida"] = salida_nueva
                log.escribir("Servidor reiniciado; la ventana se recargara sola")

        threading.Thread(target=vigilar_servidor, daemon=True, name="vigilar-servidor").start()

    if cfg.sin_ventana:
        log.escribir(f"Modo sin ventana: {cfg.url} (Ctrl+C para salir)")
        try:
            while True:
                actual = estado["proceso"]
                if actual is not None and actual.poll() is not None:
                    log.escribir("El servidor se detuvo")
                    break
                time.sleep(1.0)
        except KeyboardInterrupt:
            pass
    else:
        abrir_ventana(cfg, url, log)
        parar_vigilancia.set()
        log.escribir("Ventana cerrada")

    if propio:
        parar_vigilancia.set()
        log.escribir("Apagando servidor")
        apagar_servidor(cfg.port)
        proceso = estado["proceso"]
        if proceso is not None:
            try:
                proceso.wait(timeout=10)
            except subprocess.TimeoutExpired:
                log.escribir("El servidor no salio a tiempo; se termina")
                proceso.terminate()
                try:
                    proceso.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proceso.kill()
    salida = estado["salida"]
    if salida is not None:
        try:
            salida.close()
        except OSError:
            pass
    log.escribir("Fin")
    return 0


if __name__ == "__main__":
    sys.exit(main())
