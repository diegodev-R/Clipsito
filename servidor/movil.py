"""Clipsito Mobile: pasarela para controlar la app desde el móvil.

Este módulo reproduce la función «Controlar desde el móvil» de Clipsito
1.10.0, pero con código propio y editable:

* abre un servidor HTTP aparte (por defecto en el puerto 5078) para la red
  local, con la app móvil instalable (PWA) en ``/m/``;
* empareja cada móvil con un código de un solo uso de 5 minutos y una cookie
  ``nxm`` ligada a un hash SHA-256 guardado en ``dispositivos.json``;
* deja pasar solo una lista blanca de rutas de la API (ver, controlar y
  publicar) hacia el servidor principal de Clipsito;
* opcionalmente levanta un túnel de Cloudflare (``cloudflared``) para usarlo
  desde fuera de casa.

El servidor principal sigue siendo el de siempre (``servidor.api``); la
pasarela solo reenvía peticiones a ``127.0.0.1:<puerto principal>``.
"""
from __future__ import annotations

import hashlib
import http.client
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path

from . import config

# --------------------------------------------------------------------------- #
# Constantes del protocolo móvil (idénticas a Clipsito 1.10.0)
# --------------------------------------------------------------------------- #
COOKIE = "nxm"
MAX_BODY = 65536
PAIR_TTL = 300
PERMS = ("ver", "controlar", "publicar")
ALPHA = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
DEFAULT_NAME = "Móvil"

PORT = int(os.environ.get("CLIPSITORD_MOBILE_PORT") or os.environ.get("NOXEN_MOBILE_PORT") or 5078)
HOST = os.environ.get("CLIPSITORD_MOBILE_HOST") or os.environ.get("NOXEN_MOBILE_HOST") or "0.0.0.0"

# Rutas que un móvil emparejado puede usar. ``None`` en el permiso significa
# que la ruta se sirve en la propia pasarela (no se reenvía).
ALLOW = (
    ("GET", r"/api/sessions", "ver"),
    ("GET", r"/api/sessions/[A-Za-z0-9_-]{1,64}", "ver"),
    ("GET", r"/api/health", "ver"),
    ("GET", r"/api/storage", "ver"),
    ("GET", r"/api/update", "ver"),
    ("GET", r"/media/[A-Za-z0-9_-]{1,64}/[^/]+", "ver"),
    ("POST", r"/api/sessions", "controlar"),
    ("POST", r"/api/sessions/[A-Za-z0-9_-]{1,64}/(?:stop|resume|clip)", "controlar"),
    ("POST", r"/api/sessions/[A-Za-z0-9_-]{1,64}/clips/[A-Za-z0-9_-]{1,64}/(?:retry|reexport)", "controlar"),
    ("POST", r"/api/sessions/[A-Za-z0-9_-]{1,64}/clips/[A-Za-z0-9_-]{1,64}/(?:tiktok|youtube)", "publicar"),
)
_ALLOW_RE = tuple((metodo, re.compile(patron + r"\Z"), permiso) for metodo, patron, permiso in ALLOW)

# Archivos estáticos de la app móvil servidos por la pasarela.
STATIC = {
    "/m/i18n.js": ("static/i18n.js", "text/javascript; charset=utf-8"),
    "/m/icon.png": ("static/icon.png", "image/png"),
    "/m/qrcode.min.js": ("static/qrcode.min.js", "text/javascript; charset=utf-8"),
    "/m/sw.js": ("static/m/sw.js", "text/javascript; charset=utf-8"),
    "/m/manifest.webmanifest": ("static/m/manifest.webmanifest", "application/manifest+json"),
}

_LOCK = threading.RLock()
_SRV = None
_SRV_ERROR = ""
_PAIR: dict[str, float] = {}
_PAIR_LOCK = threading.Lock()
_MAIN_PORT = 5077
_RENDERER = None

_REMOTE = {
    "proc": None,
    "on": False,
    "state": "off",  # off | connecting | connected | error
    "error": "",
    "url": "",
    "stop": False,
}

_MSG_NO_PERM = "Este móvil no tiene permiso para eso. Dáselo en la app del ordenador."
_MSG_BAD_PAIR = "Código incorrecto o caducado. Genera otro en la app del ordenador."
_MSG_OFF = "Activa primero el acceso desde el móvil."
_MSG_NOT_ALLOWED = "Eso no se puede hacer desde el móvil."
_MSG_LICENSE = "El acceso desde fuera de casa es para la versión con licencia."
_MSG_CLOUDFLARED = "Falta cloudflared en esta instalación. Descárgalo y vuelve a intentarlo."


# --------------------------------------------------------------------------- #
# Ajustes y almacén de dispositivos
# --------------------------------------------------------------------------- #
def _ruta_dispositivos() -> Path:
    return config.DATOS / "dispositivos.json"


def _cargar() -> dict:
    raw = config.leer_json(_ruta_dispositivos(), {})
    if not isinstance(raw, dict):
        raw = {}
    devices = [d for d in raw.get("devices", []) if isinstance(d, dict)]
    log = [e for e in raw.get("log", []) if isinstance(e, dict)]
    return {"devices": devices, "log": log}


def _guardar(datos: dict) -> None:
    config.escribir_json(_ruta_dispositivos(), datos)


def _movil_ajustes() -> dict:
    from .contexto import ctx

    if ctx.almacen is None:
        return {}
    valor = ctx.almacen.ajustes.get("mobile")
    return dict(valor) if isinstance(valor, dict) else {}


def _guardar_movil_ajustes(**cambios) -> None:
    from .contexto import ctx

    if ctx.almacen is None:
        return
    actual = _movil_ajustes()
    for clave, valor in cambios.items():
        if isinstance(valor, dict):
            base = dict(actual.get(clave) or {}) if isinstance(actual.get(clave), dict) else {}
            base.update(valor)
            actual[clave] = base
        else:
            actual[clave] = valor
    ctx.almacen.set(mobile=actual)


def _encendido() -> bool:
    return bool(_movil_ajustes().get("on"))


def _remoto_pedido() -> bool:
    remoto = _movil_ajustes().get("remote")
    return bool(isinstance(remoto, dict) and remoto.get("on"))


def _hash(token: str) -> str:
    return hashlib.sha256(str(token).encode("utf-8")).hexdigest()


def _publico(dev: dict) -> dict:
    return {
        "id": dev.get("id", ""),
        "name": dev.get("name", DEFAULT_NAME),
        "perms": list(dev.get("perms") or []),
        "created": dev.get("created", 0),
        "seen": dev.get("seen", 0),
        "ip": dev.get("ip", ""),
    }


def _anotar(dev: dict, que: str) -> None:
    with _LOCK:
        datos = _cargar()
        entrada = {
            "t": time.time(),
            "dev": str(dev.get("name") or DEFAULT_NAME),
            "what": str(que),
        }
        datos["log"] = (datos.get("log") or [])[-39:] + [entrada]
        _guardar(datos)


def dispositivos() -> list[dict]:
    with _LOCK:
        return [_publico(d) for d in _cargar()["devices"]]


def registrar_log(que: str, dev: str | None = None) -> None:
    """Añade una entrada al registro visible en la app de escritorio."""
    _anotar({"name": dev or "Móvil"}, que)


# --------------------------------------------------------------------------- #
# Red local y estado
# --------------------------------------------------------------------------- #
def ips_lan() -> list[str]:
    """Direcciones IPv4 de este equipo en la red local, sin loopback."""
    vistos: list[str] = []

    def _add(ip: str) -> None:
        ip = str(ip or "").strip()
        if not ip or ip.startswith("127.") or ip == "0.0.0.0":
            return
        if ip not in vistos:
            vistos.append(ip)

    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("8.8.8.8", 80))
            _add(s.getsockname()[0])
        finally:
            s.close()
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            _add(info[4][0])
    except OSError:
        pass
    return vistos


def _urls() -> list[str]:
    return [f"http://{ip}:{PORT}/m/" for ip in ips_lan()]


def cloudflared_bin() -> str:
    """Ruta de ``cloudflared`` si está instalado junto a la app o en el PATH."""
    candidatos = []
    env = os.environ.get("CLOUDFLARED") or os.environ.get("CLOUDFLARED_BIN")
    if env:
        candidatos.append(Path(env))
    candidatos += [
        config.BASE / "cloudflared.exe",
        config.BASE / "assets" / "cloudflared.exe",
        config.ASSETS / "cloudflared.exe",
    ]
    for ruta in candidatos:
        try:
            if ruta.is_file():
                return str(ruta)
        except OSError:
            continue
    encontrado = shutil.which("cloudflared") or shutil.which("cloudflared.exe")
    return encontrado or ""


def _remoto_estado() -> dict:
    with _LOCK:
        return {
            "on": bool(_REMOTE["on"]),
            "state": str(_REMOTE["state"]),
            "error": str(_REMOTE["error"]),
            "url": str(_REMOTE["url"]),
            # En esta versión libre el acceso remoto está disponible siempre
            # que se pueda usar cloudflared; el interruptor explica el fallo.
            "available": True,
            "licensed": True,
        }


def estado() -> dict:
    with _LOCK:
        corriendo = _SRV is not None
        error = _SRV_ERROR
    return {
        "on": _encendido(),
        "running": corriendo,
        "error": error,
        "port": PORT,
        "urls": _urls(),
        "devices": dispositivos(),
        "log": _cargar()["log"][-20:],
        "perms": list(PERMS),
        "remote": _remoto_estado(),
    }


# --------------------------------------------------------------------------- #
# Arranque y parada de la pasarela
# --------------------------------------------------------------------------- #
def configurar(puerto_principal: int, renderer=None) -> None:
    """Fija el puerto del servidor principal y el renderizador de ``/m/``."""
    global _MAIN_PORT, _RENDERER
    _MAIN_PORT = int(puerto_principal or 5077)
    if renderer is not None:
        _RENDERER = renderer


def iniciar() -> str:
    """Abre la pasarela. Devuelve ``""`` si todo fue bien o el error."""
    global _SRV, _SRV_ERROR
    with _LOCK:
        if _SRV is not None:
            return ""
        try:
            from werkzeug.serving import make_server

            srv = make_server(HOST, PORT, gateway, threaded=True)
            srv.daemon_threads = True
            hilo = threading.Thread(target=srv.serve_forever, daemon=True, name="movil-pasarela")
            hilo.start()
            _SRV = srv
            _SRV_ERROR = ""
            print(f"Móvil: pasarela abierta en el puerto {PORT}", flush=True)
            return ""
        except Exception as exc:  # noqa: BLE001
            _SRV_ERROR = str(exc)
            return str(exc)


def parar() -> None:
    """Cierra la pasarela y el túnel remoto."""
    global _SRV, _SRV_ERROR
    with _LOCK:
        srv = _SRV
        _SRV = None
        _SRV_ERROR = ""
    if srv is not None:
        try:
            srv.shutdown()
        except Exception:
            pass
        try:
            srv.server_close()
        except Exception:
            pass
        print("Móvil: pasarela cerrada", flush=True)
    _parar_remoto()


def activar(on: bool) -> dict:
    """Enciende o apaga el acceso móvil y guarda la preferencia."""
    if on:
        err = iniciar()
        _guardar_movil_ajustes(on=True)
        if err:
            raise RuntimeError(err)
    else:
        parar()
        _guardar_movil_ajustes(on=False)
    return estado()


def autostart() -> None:
    """Arranca la pasarela si el usuario la dejó encendida."""
    if _encendido():
        iniciar()
        if _remoto_pedido() and cloudflared_bin():
            try:
                activar_remoto(True)
            except Exception:
                pass


# --------------------------------------------------------------------------- #
# Emparejamiento
# --------------------------------------------------------------------------- #
def nuevo_codigo() -> dict:
    """Crea un código de un solo uso y los enlaces para el QR."""
    if not _encendido():
        raise RuntimeError(_MSG_OFF)
    if _SRV is None:
        err = iniciar()
        if err:
            raise RuntimeError(err)
    codigo = "".join(secrets.choice(ALPHA) for _ in range(8))
    with _PAIR_LOCK:
        ahora = time.time()
        for clave in [c for c, vence in _PAIR.items() if vence <= ahora]:
            _PAIR.pop(clave, None)
        _PAIR[codigo] = ahora + PAIR_TTL
    urls = _urls() or [f"http://127.0.0.1:{PORT}/m/"]
    return {
        "code": codigo,
        "links": [f"{url.split('/m/')[0]}/m/#c={codigo}" for url in urls],
        "ttl": PAIR_TTL,
    }


def _codigo_valido(codigo: str) -> bool:
    with _PAIR_LOCK:
        vence = _PAIR.get(codigo)
        if vence is None:
            return False
        if vence <= time.time():
            _PAIR.pop(codigo, None)
            return False
        _PAIR.pop(codigo, None)
        return True


def _nombre(valor) -> str:
    nombre = str(valor or "").strip()
    return nombre[:40] or DEFAULT_NAME


def _crear_dispositivo(nombre: str, ip: str) -> tuple[dict, str]:
    token = secrets.token_urlsafe(32)
    ahora = time.time()
    dev = {
        "id": secrets.token_hex(6),
        "name": _nombre(nombre),
        "hash": _hash(token),
        "perms": ["ver", "controlar"],
        "created": ahora,
        "seen": ahora,
        "ip": str(ip or ""),
    }
    with _LOCK:
        datos = _cargar()
        datos["devices"] = list(datos.get("devices") or []) + [dev]
        datos["log"] = (datos.get("log") or [])[-39:] + [
            {"t": ahora, "dev": dev["name"], "what": "emparejado"}
        ]
        _guardar(datos)
    print(f"Móvil «{dev['name']}»: emparejado", flush=True)
    return dev, token


def _dispositivo_por_token(token: str) -> dict | None:
    if not token:
        return None
    buscado = _hash(token)
    with _LOCK:
        for dev in _cargar()["devices"]:
            if str(dev.get("hash") or "") == buscado:
                return dict(dev)
    return None


def _tocar(dev: dict | None) -> None:
    """Actualiza la última vez visto (como mucho una vez por minuto)."""
    if not dev:
        return
    ahora = time.time()
    if ahora - float(dev.get("seen") or 0) < 60:
        return
    with _LOCK:
        datos = _cargar()
        for item in datos["devices"]:
            if str(item.get("id")) == str(dev.get("id")):
                item["seen"] = ahora
                break
        else:
            return
        _guardar(datos)


def borrar_dispositivo(did: str) -> bool:
    with _LOCK:
        datos = _cargar()
        antes = len(datos["devices"])
        datos["devices"] = [d for d in datos["devices"] if str(d.get("id")) != str(did)]
        if len(datos["devices"]) == antes:
            return False
        _guardar(datos)
    return True


def cambiar_permisos(did: str, perms) -> dict:
    solicitados = [str(p) for p in (perms or []) if isinstance(p, str)] if isinstance(perms, list) else []
    nuevos = [p for p in PERMS if p in solicitados]
    if nuevos and "ver" not in nuevos:
        nuevos.insert(0, "ver")
    with _LOCK:
        datos = _cargar()
        for dev in datos["devices"]:
            if str(dev.get("id")) == str(did):
                dev["perms"] = nuevos
                _guardar(datos)
                return estado()
        raise KeyError(did)


# --------------------------------------------------------------------------- #
# Túnel de Cloudflare (opcional)
# --------------------------------------------------------------------------- #
def _parar_remoto() -> None:
    with _LOCK:
        proc = _REMOTE.get("proc")
        _REMOTE.update({"proc": None, "on": False, "state": "off", "error": "", "url": "", "stop": True})
    if proc is not None:
        try:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
        except Exception:
            pass


def activar_remoto(on: bool) -> dict:
    if not on:
        _parar_remoto()
        _guardar_movil_ajustes(remote={"on": False})
        return estado()
    if _SRV is None:
        raise RuntimeError(_MSG_OFF)
    binario = cloudflared_bin()
    if not binario:
        raise RuntimeError(_MSG_CLOUDFLARED)
    _parar_remoto()
    with _LOCK:
        _REMOTE.update({"on": True, "state": "connecting", "error": "", "url": "", "stop": False})
    _guardar_movil_ajustes(remote={"on": True})
    hilo = threading.Thread(target=_tunel, args=(binario,), daemon=True, name="movil-tunel")
    hilo.start()
    return estado()


def _tunel(binario: str) -> None:
    comando = [
        binario,
        "tunnel",
        "--url",
        f"http://127.0.0.1:{PORT}",
        "--no-autoupdate",
    ]
    creacion = 0
    if os.name == "nt":
        creacion = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.Popen(
            comando,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=creacion,
        )
    except Exception as exc:  # noqa: BLE001
        with _LOCK:
            _REMOTE.update({"on": False, "state": "error", "error": str(exc), "url": ""})
        return
    with _LOCK:
        _REMOTE["proc"] = proc
    patron = re.compile(r"https://[A-Za-z0-9-]+\.trycloudflare\.com")
    ultimo = ""
    try:
        assert proc.stderr is not None
        for linea in proc.stderr:
            texto = (linea or "").strip()
            if not texto:
                continue
            ultimo = texto
            encontrado = patron.search(texto)
            if encontrado:
                with _LOCK:
                    _REMOTE.update({"on": True, "state": "connected", "url": encontrado.group(0), "error": ""})
                print(f"Acceso desde fuera de casa: {encontrado.group(0)}", flush=True)
        proc.wait()
    except Exception as exc:  # noqa: BLE001
        ultimo = str(exc)
    finally:
        with _LOCK:
            parada_pedida = bool(_REMOTE.get("stop"))
            _REMOTE["proc"] = None
            if parada_pedida:
                _REMOTE.update({"on": False, "state": "off", "error": "", "url": ""})
            else:
                _REMOTE.update(
                    {
                        "on": False,
                        "state": "error",
                        "error": ultimo or "El túnel se ha cerrado.",
                        "url": "",
                    }
                )
        if not parada_pedida:
            _guardar_movil_ajustes(remote={"on": False})


# --------------------------------------------------------------------------- #
# Pasarela WSGI
# --------------------------------------------------------------------------- #
def _cabeceras_seguras(extra=None) -> list[tuple[str, str]]:
    cabeceras = [
        ("Cache-Control", "no-store"),
        ("X-Content-Type-Options", "nosniff"),
        ("Referrer-Policy", "no-referrer"),
    ]
    cabeceras += list(extra or [])
    return cabeceras


def _responder(start_response, estado_http: str, cuerpo: bytes, ctype: str, extra=None):
    cabeceras = _cabeceras_seguras([("Content-Type", ctype), ("Content-Length", str(len(cuerpo)))])
    cabeceras += list(extra or [])
    try:
        start_response(estado_http, cabeceras)
    except Exception:
        pass
    return [cuerpo]


def _json(start_response, estado_http: str, datos: dict, extra=None):
    cuerpo = json.dumps(datos, ensure_ascii=False).encode("utf-8")
    return _responder(start_response, estado_http, cuerpo, "application/json", extra)


def _leer_cuerpo(environ) -> bytes:
    try:
        largo = int(environ.get("CONTENT_LENGTH") or 0)
    except (TypeError, ValueError):
        largo = 0
    if largo <= 0:
        return b""
    entrada = environ.get("wsgi.input")
    if entrada is None:
        return b""
    return entrada.read(largo)


def _leer_json(environ) -> dict:
    cuerpo = _leer_cuerpo(environ)
    if not cuerpo:
        return {}
    try:
        datos = json.loads(cuerpo.decode("utf-8", "replace"))
        return datos if isinstance(datos, dict) else {}
    except (ValueError, TypeError):
        return {}


def _cookies(environ) -> dict[str, str]:
    salida: dict[str, str] = {}
    for trozo in str(environ.get("HTTP_COOKIE") or "").split(";"):
        if "=" not in trozo:
            continue
        clave, valor = trozo.split("=", 1)
        salida[clave.strip()] = valor.strip()
    return salida


def _ip(environ) -> str:
    # Cloudflare añade CF-Connecting-IP cuando el tráfico llega por el túnel.
    cf = str(environ.get("HTTP_CF_CONNECTING_IP") or "").strip()
    if cf:
        return cf
    reenviada = str(environ.get("HTTP_X_FORWARDED_FOR") or "").split(",")[0].strip()
    return reenviada or str(environ.get("REMOTE_ADDR") or "")


def _dispositivo(environ) -> dict | None:
    return _dispositivo_por_token(_cookies(environ).get(COOKIE, ""))


def _archivo(start_response, relativa: str, ctype: str):
    ruta = config.WEB / relativa
    try:
        datos = ruta.read_bytes()
    except OSError:
        return _json(start_response, "404 Not Found", {"error": "no existe"})
    return _responder(start_response, "200 OK", datos, ctype)


def _pagina(start_response):
    html = ""
    if _RENDERER is not None:
        try:
            html = str(_RENDERER() or "")
        except Exception:
            html = ""
    if not html:
        return _json(start_response, "500 Internal Server Error", {"error": "No se pudo cargar la app móvil."})
    return _responder(start_response, "200 OK", html.encode("utf-8"), "text/html; charset=utf-8")


def gateway(environ, start_response):
    """Punto de entrada WSGI de la pasarela móvil."""
    metodo = str(environ.get("REQUEST_METHOD") or "GET").upper()
    ruta = str(environ.get("PATH_INFO") or "/")
    consulta = str(environ.get("QUERY_STRING") or "")
    try:
        if ruta in ("/m", "/m/"):
            if metodo not in ("GET", "HEAD"):
                return _json(start_response, "405 Method Not Allowed", {"error": "método no permitido"})
            return _pagina(start_response)

        if ruta in STATIC:
            if metodo not in ("GET", "HEAD"):
                return _json(start_response, "405 Method Not Allowed", {"error": "método no permitido"})
            relativa, ctype = STATIC[ruta]
            return _archivo(start_response, relativa, ctype)

        if ruta == "/m/api/pair":
            if metodo != "POST":
                return _json(start_response, "405 Method Not Allowed", {"error": "método no permitido"})
            return _emparejar(environ, start_response)

        if ruta == "/m/api/me":
            return _yo(environ, start_response)

        if ruta == "/m/api/logout":
            if metodo != "POST":
                return _json(start_response, "405 Method Not Allowed", {"error": "método no permitido"})
            return _salir(environ, start_response)

        if ruta.startswith("/m/x/"):
            return _reenviar(environ, start_response, ruta[4:], consulta)

        return _json(start_response, "404 Not Found", {"error": "no existe"})
    except Exception as exc:  # noqa: BLE001
        try:
            print(f"Móvil: error en {ruta}: {exc}", flush=True)
        except Exception:
            pass
        return _json(start_response, "500 Internal Server Error", {"error": str(exc) or "error"})


def _emparejar(environ, start_response):
    if not _encendido():
        return _json(start_response, "409 Conflict", {"error": _MSG_OFF})
    try:
        largo = int(environ.get("CONTENT_LENGTH") or 0)
    except (TypeError, ValueError):
        largo = 0
    if largo > MAX_BODY:
        return _json(start_response, "400 Bad Request", {"error": "demasiado grande"})
    datos = _leer_json(environ)
    codigo = str(datos.get("code") or "").strip().upper()
    if not _codigo_valido(codigo):
        return _json(start_response, "403 Forbidden", {"error": _MSG_BAD_PAIR})
    dev, token = _crear_dispositivo(datos.get("name"), _ip(environ))
    cookie = f"{COOKIE}={token}; Path=/m; Max-Age=31536000; HttpOnly; SameSite=Strict"
    return _json(
        start_response,
        "200 OK",
        {"ok": True, "device": _publico(dev)},
        extra=[("Set-Cookie", cookie)],
    )


def _yo(environ, start_response):
    dev = _dispositivo(environ)
    if dev is None:
        return _json(start_response, "401 Unauthorized", {"error": "sin emparejar"})
    _tocar(dev)
    tt = False
    try:
        from .contexto import ctx

        if ctx.almacen is not None:
            tiktok = ctx.almacen.ajustes.get("tiktok") or {}
            tt = bool(tiktok.get("token"))
    except Exception:
        tt = False
    return _json(
        start_response,
        "200 OK",
        {
            "device": _publico(dev),
            "version": config.VERSION,
            "yt": False,
            "tt": tt,
        },
    )


def _salir(environ, start_response):
    dev = _dispositivo(environ)
    if dev is not None:
        borrar_dispositivo(str(dev.get("id")))
        _anotar(dev, "se desvinculó")
    cookie = f"{COOKIE}=; Path=/m; Max-Age=0; HttpOnly; SameSite=Strict"
    return _json(start_response, "200 OK", {"ok": True}, extra=[("Set-Cookie", cookie)])


def _reenviar(environ, start_response, ruta: str, consulta: str):
    dev = _dispositivo(environ)
    if dev is None:
        return _json(start_response, "401 Unauthorized", {"error": "sin emparejar"})

    metodo = str(environ.get("REQUEST_METHOD") or "GET").upper()
    regla = None
    for posible, expresion, permiso in _ALLOW_RE:
        if posible == metodo and expresion.fullmatch(ruta):
            regla = permiso
            break
    if regla is None:
        return _json(start_response, "403 Forbidden", {"error": _MSG_NOT_ALLOWED})
    if regla not in (dev.get("perms") or []):
        return _json(start_response, "403 Forbidden", {"error": _MSG_NO_PERM})
    if metodo != "GET" and str(environ.get("HTTP_X_CLIPSITO_M") or "") != "1":
        return _json(start_response, "403 Forbidden", {"error": "no permitido"})

    cuerpo = b""
    if metodo in ("POST", "PUT", "PATCH", "DELETE"):
        try:
            largo = int(environ.get("CONTENT_LENGTH") or 0)
        except (TypeError, ValueError):
            largo = 0
        if largo > MAX_BODY:
            return _json(start_response, "400 Bad Request", {"error": "demasiado grande"})
        cuerpo = _leer_cuerpo(environ)

    _tocar(dev)
    destino = ruta + (f"?{consulta}" if consulta else "")
    cabeceras = {
        "Host": f"127.0.0.1:{_MAIN_PORT}",
        "X-Clipsito": "1",
        "X-Forwarded-For": _ip(environ),
        "Accept": str(environ.get("HTTP_ACCEPT") or "*/*"),
    }
    if metodo in ("POST", "PUT", "PATCH") and cuerpo:
        cabeceras["Content-Type"] = str(environ.get("CONTENT_TYPE") or "application/json")
        cabeceras["Content-Length"] = str(len(cuerpo))
    for nombre in ("HTTP_RANGE", "HTTP_IF_RANGE", "HTTP_IF_MODIFIED_SINCE", "HTTP_IF_NONE_MATCH"):
        if environ.get(nombre):
            cabeceras[nombre[5:].replace("_", "-").title()] = str(environ[nombre])

    conexion = http.client.HTTPConnection("127.0.0.1", _MAIN_PORT, timeout=60)
    try:
        conexion.request(metodo, destino, body=cuerpo or None, headers=cabeceras)
        respuesta = conexion.getresponse()
    except Exception as exc:  # noqa: BLE001
        conexion.close()
        return _json(
            start_response,
            "502 Bad Gateway",
            {"error": f"No hay conexión con Clipsito: {exc}"},
        )

    permitidas = {
        "content-type",
        "content-length",
        "content-disposition",
        "content-range",
        "accept-ranges",
        "last-modified",
        "etag",
        "cache-control",
    }
    salida: list[tuple[str, str]] = [("Cache-Control", "no-store"), ("X-Content-Type-Options", "nosniff")]
    for clave, valor in respuesta.getheaders():
        if clave.lower() in permitidas and clave.lower() != "cache-control":
            salida.append((clave, valor))
    if not any(c.lower() == "content-type" for c, _ in salida):
        salida.append(("Content-Type", "application/octet-stream"))
    estado_http = f"{respuesta.status} {respuesta.reason}"

    if metodo == "HEAD":
        try:
            start_response(estado_http, salida)
        except Exception:
            pass
        conexion.close()
        return [b""]

    try:
        start_response(estado_http, salida)
    except Exception:
        conexion.close()
        return [b""]

    def generar():
        try:
            while True:
                trozo = respuesta.read(65536)
                if not trozo:
                    break
                yield trozo
        finally:
            conexion.close()

    return generar()
