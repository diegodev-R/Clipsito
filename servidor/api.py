"""API HTTP de Clipsito: las rutas que usa la interfaz.

Todo el estado vive en disco (``state.json`` por sesión, ``ajustes.json``,
``plantillas.json``...). Las tareas pesadas se delegan a ``servidor.trabajos``
para que la ventana siga respondiendo mientras ffmpeg o Whisper trabajan.
"""
from __future__ import annotations

import copy
import functools
import json
import mimetypes
import os
import re
import shutil
import subprocess
import threading
import time
import traceback
import urllib.error
import urllib.request
import uuid
import zipfile
from pathlib import Path

from flask import (
    Flask,
    Response,
    abort,
    jsonify,
    render_template,
    request,
    send_file,
)
from werkzeug.exceptions import HTTPException

from app import media
from app import sessions as sessions_mod

from . import config, movil, video
from .contexto import ctx
from .modelo import canal, login_canal, plataforma, video_id

# --------------------------------------------------------------------------- #
# Utilidades
# --------------------------------------------------------------------------- #
def _fusionar(base: dict, extra: dict) -> dict:
    for key, value in (extra or {}).items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            _fusionar(base[key], value)
        else:
            base[key] = value
    return base


def _cuerpo() -> dict:
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


def _texto(value, default: str = "") -> str:
    return str(value if value is not None else default).strip()


def _bool(value, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "si", "sí", "on", "yes")
    return bool(value)


def _entero(value, default: int = 0) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _api(fn):
    """Convierte cualquier excepción en ``{"error": "..."}`` (como el original)."""

    @functools.wraps(fn)
    def envoltura(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except HTTPException:
            raise
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            return jsonify({"error": str(exc) or exc.__class__.__name__}), 400

    return envoltura


def _sesion(sid: str):
    sesion = ctx.gestor.obtener(str(sid))
    if sesion is None:
        abort(404)
    return sesion


def _clip(sesion, cid: str):
    clip = sesion.buscar_clip(str(cid))
    if clip is None:
        abort(404)
    return clip


def _revelar(path: Path) -> None:
    path = Path(path)
    if os.name == "nt" and path.exists():
        subprocess.Popen(["explorer", f"/select,{path}"], close_fds=True)
        return
    ctx.trabajos.abrir_carpeta(path.parent if path.suffix else path)


def _nombre_libre(carpeta: Path, nombre: str, sufijo: str) -> Path:
    base = re.sub(r"[^A-Za-z0-9_.-]+", "-", nombre).strip("-.") or "archivo"
    destino = carpeta / f"{base}{sufijo}"
    if not destino.exists():
        return destino
    return carpeta / f"{base}-{uuid.uuid4().hex[:6]}{sufijo}"


# --------------------------------------------------------------------------- #
# Favoritos (canales que se graban solos cuando entran en directo)
# --------------------------------------------------------------------------- #
_fav_lock = threading.Lock()
_fav_info: dict[str, dict] = {}
_fav_iniciados: dict[str, float] = {}
_fav_hilo = None


def _fav_grabando(fav: dict) -> str:
    for resumen in ctx.gestor.listar():
        if not resumen.get("running"):
            continue
        if resumen.get("fav_id") == fav.get("id") or (
            resumen.get("url") and resumen.get("url") == fav.get("url")
        ):
            return str(resumen.get("id") or "")
    return ""


def _fav_publico(fav: dict) -> dict:
    info = _fav_info.get(str(fav.get("id"))) or {}
    grabando = _fav_grabando(fav)
    return {
        "id": str(fav.get("id") or ""),
        "url": fav.get("url") or "",
        "name": fav.get("name") or info.get("name") or fav.get("ident") or "",
        "ident": fav.get("ident") or login_canal(fav.get("url") or "") or fav.get("name") or "",
        "platform": fav.get("platform") or plataforma(fav.get("url") or ""),
        "auto": bool(fav.get("auto", True)),
        "title": info.get("title") or fav.get("title") or "",
        "category": info.get("category") or fav.get("category") or "",
        "live": bool(info.get("live")),
        "recording": grabando,
        "note": "En directo" if info.get("live") and not grabando else "",
        "err": info.get("error") or "",
        "checked": bool(info),
    }


def _comprobar_fav(fav: dict) -> dict:
    url = str(fav.get("url") or "")
    info = {"live": False, "name": fav.get("name") or "", "title": fav.get("title") or ""}
    if url:
        try:
            live = sessions_mod.live_info(url)
            info.update(
                {
                    "live": bool(live.get("live")),
                    "title": live.get("title") or info["title"],
                    "name": live.get("uploader") or info["name"],
                    "category": live.get("category") or "",
                }
            )
        except Exception as exc:  # noqa: BLE001
            info["error"] = "No se pudo comprobar el canal (" + str(exc)[:120] + ")"
    with _fav_lock:
        _fav_info[str(fav.get("id"))] = info
    return info


def _vigilar_favoritos() -> None:
    while True:
        try:
            for fav in list(ctx.almacen.favoritos):
                if not isinstance(fav, dict) or not fav.get("url"):
                    continue
                info = _comprobar_fav(fav)
                if not info.get("live") or not fav.get("auto", True):
                    continue
                if _fav_grabando(fav):
                    continue
                ahora = time.time()
                if ahora - float(_fav_iniciados.get(str(fav.get("id")), 0)) < 900:
                    continue
                _fav_iniciados[str(fav.get("id"))] = ahora
                sesion = ctx.gestor.crear(url=str(fav["url"]))
                sesion.datos["fav_id"] = str(fav.get("id"))
                sesion.datos["fav"] = fav.get("name") or ""
                if info.get("title"):
                    sesion.datos["title"] = info["title"]
                sesion.guardar()
                ctx.trabajos.preparar_enlace(sesion)
        except Exception:  # noqa: BLE001
            traceback.print_exc()
        time.sleep(45)


# --------------------------------------------------------------------------- #
# Licencia (versión libre: sin pagos y sin marca de agua)
# --------------------------------------------------------------------------- #
def _licencia() -> dict:
    return {
        "state": "pro",
        "plan": "Versión libre",
        "name": "",
        "email": "",
        "key_hint": "",
        "kind": "libre",
        "days_left": 9999,
        "trial_days": 7,
        "watermark": False,
        "can_create": True,
        "paid": False,
        "had_license": True,
        "buy_url": "",
        "error": "",
    }


# --------------------------------------------------------------------------- #
# Notificaciones, actualización y avisos
# --------------------------------------------------------------------------- #
def _notify_estado() -> dict:
    conf = ctx.almacen.ajustes.get("notify") or {}
    servidor = str(conf.get("server") or "ntfy.sh").strip() or "ntfy.sh"
    tema = str(conf.get("topic") or "").strip()
    return {
        "on": bool(conf.get("on")),
        "clips": bool(conf.get("clips", True)),
        "topic": tema,
        "server": servidor,
        "web": f"https://{servidor}/{tema}" if tema else "",
        "android": f"ntfy://{servidor}/{tema}" if tema else "",
    }


def _enviar_aviso(titulo: str, mensaje: str) -> None:
    conf = ctx.almacen.ajustes.get("notify") or {}
    servidor = str(conf.get("server") or "ntfy.sh").strip() or "ntfy.sh"
    tema = str(conf.get("topic") or "").strip()
    if not tema:
        raise RuntimeError("Primero crea un tema de avisos.")
    peticion = urllib.request.Request(
        f"https://{servidor}/{tema}",
        data=mensaje.encode("utf-8"),
        headers={"Title": titulo.encode("utf-8").decode("latin-1", "ignore") or "Clipsito"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(peticion, timeout=12):
            pass
    except (urllib.error.URLError, OSError) as exc:
        raise RuntimeError(
            "No se pudo enviar el aviso. Comprueba tu conexión a internet. (" + str(exc)[:120] + ")"
        ) from exc


def _update_estado() -> dict:
    estado = ctx.trabajos.estado_update()
    grabando = [s.get("title") or s.get("channel") or s.get("id") for s in ctx.gestor.listar() if s.get("status") == "grabando"]
    pendientes = 0
    for resumen in ctx.gestor.listar():
        sesion = ctx.gestor.obtener(resumen["id"])
        if sesion is None:
            continue
        pendientes += len([c for c in sesion.clips if c.get("state") in ("esperando", "procesando")])
    estado.update(
        {
            "current": config.VERSION,
            "latest": config.VERSION,
            "configured": False,
            "recording": grabando,
            "pending_renders": pendientes,
        }
    )
    return estado


# --------------------------------------------------------------------------- #
# Registro de rutas
# --------------------------------------------------------------------------- #
def registrar(app: Flask) -> None:
    global _fav_hilo
    app.jinja_env.auto_reload = False
    try:
        app.json.ensure_ascii = False
    except AttributeError:
        app.config["JSON_AS_ASCII"] = False

    # ------------------------------------------------------------------ base
    def _contexto_ui() -> dict:
        ajustes = ctx.almacen.ajustes
        elegido = str(ajustes.get("ui_pick") or "auto").lower()
        idioma = "en" if elegido.startswith("en") else "es"
        diccionario = {}
        if idioma != "es":
            ruta = config.WEB / "static" / "i18n" / f"{idioma}.json"
            diccionario = config.leer_json(ruta, {}) or {}
        return {
            "yt_on": False,
            "ui_lang": idioma,
            "ui_dict": diccionario,
            "ui_langs": config.ui_langs(),
            "ui_pick": elegido,
        }

    @app.get("/")
    def index():
        return render_template("index.html", **_contexto_ui())

    @app.get("/movil")
    def movil_page():
        return render_template("movil.html", **_contexto_ui())

    @app.get("/movil/sw.js")
    def movil_sw():
        return send_file(config.WEB / "static" / "m" / "sw.js", mimetype="text/javascript")

    @app.get("/movil/manifest.webmanifest")
    def movil_manifest():
        return send_file(
            config.WEB / "static" / "m" / "manifest.webmanifest",
            mimetype="application/manifest+json",
        )

    def _render_movil() -> str:
        # La pasarela llama desde otro hilo: hace falta un contexto de la app.
        with app.app_context():
            return render_template("movil.html", **_contexto_ui())

    movil.configurar(int(app.config.get("PUERTO") or 5077), _render_movil)

    # ------------------------------------------------------------ control móvil
    @app.get("/api/mobile")
    @_api
    def mobile_get():
        return jsonify(movil.estado())

    @app.put("/api/mobile")
    @_api
    def mobile_set():
        body = _cuerpo()
        if "on" in body:
            return jsonify(movil.activar(_bool(body.get("on"))))
        return jsonify(movil.estado())

    @app.post("/api/mobile/pair")
    @_api
    def mobile_pair():
        try:
            return jsonify(movil.nuevo_codigo())
        except RuntimeError as exc:
            return jsonify({"error": str(exc)}), 409

    @app.patch("/api/mobile/devices/<did>")
    @_api
    def mobile_device_patch(did: str):
        body = _cuerpo()
        try:
            return jsonify(movil.cambiar_permisos(did, body.get("perms")))
        except KeyError:
            return jsonify({"error": "Ese dispositivo ya no está vinculado."}), 404

    @app.delete("/api/mobile/devices/<did>")
    @_api
    def mobile_device_delete(did: str):
        movil.borrar_dispositivo(did)
        return jsonify(movil.estado())

    @app.put("/api/mobile/remote")
    @_api
    def mobile_remote_set():
        body = _cuerpo()
        if "on" not in body:
            return jsonify(movil.estado())
        try:
            return jsonify(movil.activar_remoto(_bool(body.get("on"))))
        except RuntimeError as exc:
            return jsonify({"error": str(exc)}), 402

    @app.get("/api/ping")
    def api_ping():
        return Response(status=204)

    @app.get("/api/alive")
    def api_alive():
        return Response(status=204)

    @app.get("/api/health")
    @_api
    def health():
        actividad = ctx.almacen.actividad
        return jsonify({"busy": actividad.get("busy", 0), "queue": actividad.get("queue", 0), "heat": 100})

    @app.get("/api/license")
    @_api
    def license_get():
        return jsonify(_licencia())

    @app.post("/api/license/activate")
    @_api
    def license_activate():
        return jsonify(_licencia())

    @app.post("/api/license/deactivate")
    @_api
    def license_deactivate():
        return jsonify(_licencia())

    @app.post("/api/license/buy")
    @_api
    def license_buy():
        return jsonify({"ok": True, "url": "", "message": "Esta versión es libre: no hace falta comprar nada."})

    # --------------------------------------------------------------- espacio
    @app.get("/api/storage")
    @_api
    def storage_get():
        return jsonify(ctx.trabajos.storage())

    @app.put("/api/storage")
    @_api
    def storage_set():
        body = _cuerpo()
        guardado = dict(ctx.almacen.ajustes.get("storage") or {})
        if "keep_days" in body:
            guardado["keep_days"] = max(0, _entero(body.get("keep_days"), 3))
        if "auto_free" in body:
            guardado["auto_free"] = _bool(body.get("auto_free"), True)
        if "max_gb" in body:
            try:
                valor = float(body.get("max_gb") or 0)
            except (TypeError, ValueError):
                valor = 0.0
            guardado["max_gb"] = round(max(0.0, min(2000.0, valor)), 1)
        ctx.almacen.set(storage=guardado)
        return jsonify(ctx.trabajos.storage())

    @app.post("/api/storage/free-all")
    @_api
    def storage_free_all():
        return jsonify(ctx.trabajos.liberar_todo())

    @app.post("/api/storage/wipe")
    @_api
    def storage_wipe():
        return jsonify(ctx.trabajos.borrar_todo())

    # ------------------------------------------------------------ carpeta medios
    @app.get("/api/media-dir")
    @_api
    def media_dir_get():
        return jsonify(ctx.almacen.media_estado())

    @app.post("/api/media-dir")
    @_api
    def media_dir_set():
        body = _cuerpo()
        destino = str(body.get("path") or "").strip()
        por_defecto = _bool(body.get("default"))
        if not destino and not por_defecto:
            raise RuntimeError("Elige una carpeta.")
        return jsonify(ctx.almacen.mover_medios(destino or None, por_defecto))

    @app.post("/api/media-dir/pick")
    @_api
    def media_dir_pick():
        return jsonify({"path": ctx.trabajos.elegir_carpeta()})

    @app.post("/api/media-dir/open")
    @_api
    def media_dir_open():
        ctx.trabajos.abrir_carpeta(ctx.almacen.raiz_medios())
        return jsonify({"ok": True})

    # ---------------------------------------------------------------- encoder
    @app.get("/api/encoder")
    @_api
    def encoder_get():
        estado = ctx.trabajos.estado_encoder()
        estado.setdefault("hw_label", "")
        return jsonify(estado)

    @app.put("/api/encoder")
    @_api
    def encoder_set():
        return jsonify(ctx.trabajos.set_encoder(str(_cuerpo().get("mode") or "auto")))

    # ------------------------------------------------------- subtítulos / juez
    @app.get("/api/subs")
    @_api
    def subs_get():
        return jsonify(ctx.trabajos.estado_subs())

    @app.put("/api/subs")
    @_api
    def subs_set():
        return jsonify(ctx.trabajos.set_subs(_cuerpo()))

    @app.get("/api/judge")
    @_api
    def judge_get():
        return jsonify(ctx.trabajos.estado_juez())

    @app.put("/api/judge")
    @_api
    def judge_set():
        body = _cuerpo()
        if "on" in body:
            ctx.almacen.set(judge={"on": _bool(body.get("on"))})
        return jsonify(ctx.trabajos.estado_juez())

    # ---------------------------------------------------------------- plantillas
    @app.get("/api/templates")
    @_api
    def list_templates():
        return jsonify(
            {
                "default": ctx.almacen.plantillas.get("default"),
                "fonts": config.FONTS,
                "fonts_ok": {nombre: config.font_ok(nombre) for nombre in config.FONTS},
                "templates": ctx.almacen.plantillas.get("templates") or [],
            }
        )

    @app.post("/api/templates")
    @_api
    def create_template():
        body = _cuerpo()
        origen = str(body.get("from") or "").strip()
        if origen:
            base = ctx.almacen.plantilla(origen)
            nombre = _texto(body.get("name")) or f"{base.get('name') or 'Plantilla'} (copia)"
            nuevo = copy.deepcopy(base)
            _fusionar(nuevo, {k: v for k, v in body.items() if k not in ("from", "id")})
            nuevo["name"] = nombre
        else:
            nombre = _texto(body.get("name")) or "Nueva plantilla"
            nuevo = ctx.almacen.plantilla(None)
            nuevo["name"] = nombre
            nuevo["subs"] = dict(nuevo.get("subs") or {})
        base_id = re.sub(r"[^a-z0-9]+", "-", nombre.lower()).strip("-") or "plantilla"
        usado = {t.get("id") for t in ctx.almacen.plantillas["templates"]}
        tid = base_id
        while tid in usado:
            tid = f"{base_id}-{uuid.uuid4().hex[:4]}"
        nuevo["id"] = tid
        ctx.almacen.plantillas["templates"].append(nuevo)
        ctx.almacen.guardar_plantillas()
        return jsonify(nuevo)

    @app.put("/api/templates/<tid>")
    @_api
    def update_template(tid: str):
        body = _cuerpo()
        plantillas = ctx.almacen.plantillas
        objetivo = None
        for tpl in plantillas["templates"]:
            if tpl.get("id") == tid:
                objetivo = tpl
                break
        if objetivo is None:
            abort(404)
        hacer_default = _bool(body.pop("make_default", False))
        _fusionar(objetivo, body)
        objetivo["id"] = tid
        if hacer_default:
            plantillas["default"] = tid
        ctx.almacen.guardar_plantillas()
        return jsonify(objetivo)

    @app.delete("/api/templates/<tid>")
    @_api
    def delete_template(tid: str):
        plantillas = ctx.almacen.plantillas
        plantillas["templates"] = [t for t in plantillas["templates"] if t.get("id") != tid]
        if not plantillas["templates"]:
            plantillas.update(config.plantillas_fabrica())
        if plantillas.get("default") == tid:
            plantillas["default"] = plantillas["templates"][0]["id"]
        ctx.almacen.guardar_plantillas()
        return jsonify({"ok": True, "default": plantillas["default"]})

    @app.post("/api/templates/reset")
    @_api
    def reset_templates():
        data = ctx.almacen.reiniciar_plantillas()
        return jsonify(
            {
                "default": data.get("default"),
                "fonts": config.FONTS,
                "fonts_ok": {nombre: config.font_ok(nombre) for nombre in config.FONTS},
                "templates": data.get("templates") or [],
            }
        )

    @app.post("/api/templates/preview")
    @_api
    def preview_template():
        body = _cuerpo()
        tpl = body.get("template") if isinstance(body.get("template"), dict) else {}
        base = ctx.almacen.plantilla(tpl.get("id") or ctx.almacen.plantillas.get("default"))
        tpl = _fusionar(copy.deepcopy(base), tpl)
        source = None
        at = 1.0
        canal_nombre = ""
        sid = str(body.get("sid") or "").strip()
        if sid:
            sesion = ctx.gestor.obtener(sid)
            if sesion is not None:
                source = sesion.src_path()
                canal_nombre = sesion.datos.get("channel") or ""
                if source is not None:
                    try:
                        dur = float(media.probe(source).get("duration") or 0.0)
                    except Exception:
                        dur = 0.0
                    at = min(max(0.2, dur * 0.35), max(0.2, dur - 1.0))
        if not canal_nombre:
            canal_nombre = "Clipsito"
        carpeta = config.CACHE / f"preview_{uuid.uuid4().hex[:8]}"
        try:
            data = video.preview(
                tpl,
                source,
                at,
                [],
                title=_texto(body.get("title")),
                channel=canal_nombre,
                video=_bool(body.get("video")),
                out_dir=carpeta,
            )
        finally:
            shutil.rmtree(carpeta, ignore_errors=True)
        tipo = "video/mp4" if _bool(body.get("video")) else "image/jpeg"
        return Response(data, mimetype=tipo, headers={"Cache-Control": "no-store"})

    # ------------------------------------------------------------------- marca
    @app.post("/api/brand/logo")
    @_api
    def upload_logo():
        archivo = request.files.get("file")
        if archivo is None or not archivo.filename:
            raise RuntimeError("No has elegido ninguna imagen.")
        nombre = _guardar_marca(archivo, "logo")
        return jsonify({"logo": nombre})

    @app.post("/api/brand/image")
    @_api
    def upload_brand_image():
        archivo = request.files.get("file")
        if archivo is None or not archivo.filename:
            raise RuntimeError("No has elegido ninguna imagen.")
        kind = "frame" if _texto(request.args.get("kind")) == "frame" else "bg"
        nombre = _guardar_marca(archivo, kind)
        return jsonify({"image": nombre})

    @app.get("/brand/<name>")
    def brand_file(name: str):
        nombre = Path(str(name)).name
        ruta = config.MARCA / nombre
        if not ruta.is_file():
            abort(404)
        return send_file(ruta, conditional=True, max_age=0)

    # ---------------------------------------------------------------- ajustes
    @app.get("/api/notify")
    @_api
    def notify_get():
        return jsonify(_notify_estado())

    @app.put("/api/notify")
    @_api
    def notify_set():
        body = _cuerpo()
        conf = dict(ctx.almacen.ajustes.get("notify") or {})
        if "on" in body:
            conf["on"] = _bool(body.get("on"))
        if "clips" in body:
            conf["clips"] = _bool(body.get("clips"), True)
        ctx.almacen.set(notify=conf)
        return jsonify(_notify_estado())

    @app.post("/api/notify/new-topic")
    @_api
    def notify_new_topic():
        from .almacen import nuevo_tema

        conf = dict(ctx.almacen.ajustes.get("notify") or {})
        conf["topic"] = nuevo_tema()
        ctx.almacen.set(notify=conf)
        return jsonify(_notify_estado())

    @app.post("/api/notify/test")
    @_api
    def notify_test():
        _enviar_aviso("Clipsito", "Aviso de prueba: los avisos en el móvil funcionan.")
        return jsonify({"ok": True})

    @app.get("/api/onboarding")
    @_api
    def onboarding_get():
        return jsonify({"show": not bool(ctx.almacen.ajustes.get("onboarding"))})

    @app.post("/api/onboarding")
    @_api
    def onboarding_done():
        ctx.almacen.set(onboarding=True)
        return jsonify({"show": False})

    @app.get("/api/error-reports")
    @_api
    def err_reports_get():
        return jsonify({"available": False, "on": bool(ctx.almacen.ajustes.get("error_reports"))})

    @app.put("/api/error-reports")
    @_api
    def err_reports_set():
        activo = _bool(_cuerpo().get("on"))
        ctx.almacen.set(error_reports=activo)
        return jsonify({"available": False, "on": activo})

    @app.post("/api/report")
    @_api
    def api_report():
        body = _cuerpo()
        carpeta = config.REPORTES
        carpeta.mkdir(parents=True, exist_ok=True)
        nombre = f"informe-{time.strftime('%Y%m%d-%H%M%S')}.zip"
        destino = carpeta / nombre
        sesiones = []
        for resumen in ctx.gestor.listar():
            sesiones.append(
                {
                    "id": resumen.get("id"),
                    "title": resumen.get("title"),
                    "status": resumen.get("status"),
                    "created": resumen.get("created"),
                    "clips": resumen.get("clips_count"),
                }
            )
        ajustes = copy.deepcopy(ctx.almacen.ajustes)
        for clave in ("tiktok", "youtube"):
            if isinstance(ajustes.get(clave), dict):
                ajustes[clave].pop("token", None)
                ajustes[clave].pop("refresh_token", None)
                ajustes[clave].pop("client_secret", None)
        with zipfile.ZipFile(destino, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr(
                "sistema.txt",
                f"Clipsito {config.VERSION}\r\n"
                f"Windows: {os.environ.get('OS', '')}\r\n"
                f"Python: {os.sys.version}\r\n"
                f"Datos: {config.DATOS}\r\n",
            )
            z.writestr("ajustes.json", json.dumps(ajustes, indent=2, ensure_ascii=False))
            z.writestr("sesiones.json", json.dumps(sesiones, indent=2, ensure_ascii=False))
            z.writestr(
                "descripcion.txt",
                "Descripción: " + _texto(body.get("description")) + "\r\n"
                "Contacto: " + _texto(body.get("contact")) + "\r\n",
            )
            errores = config.CACHE / "errores.log"
            if errores.is_file():
                z.write(errores, "errores.log")
        try:
            ctx.trabajos.abrir_carpeta(carpeta)
        except Exception:
            pass
        return jsonify(
            {
                "file": destino.name,
                "folder": str(carpeta),
                "email": "",
                "mail_opened": False,
            }
        )

    @app.post("/api/pick-file")
    @_api
    def pick_file():
        return jsonify({"path": ctx.trabajos.elegir_archivo()})

    @app.post("/api/ui-lang")
    @_api
    def set_ui_lang():
        idioma = _texto(_cuerpo().get("lang")) or "auto"
        ctx.almacen.set(ui_pick=idioma)
        return jsonify({"ok": True, "ui_pick": idioma})

    # ---------------------------------------------------------------- favoritos
    @app.get("/api/favorites")
    @_api
    def list_favorites():
        return jsonify([_fav_publico(f) for f in ctx.almacen.favoritos if isinstance(f, dict)])

    @app.post("/api/favorites")
    @_api
    def add_favorite():
        body = _cuerpo()
        url = _texto(body.get("url"))
        sesion = None
        if not url and body.get("session"):
            sesion = ctx.gestor.obtener(str(body["session"]))
            if sesion is not None:
                url = str(sesion.datos.get("url") or "")
        if not url or not sessions_mod.is_url(url):
            raise RuntimeError("Pega el enlace de un canal (Twitch, Kick o YouTube).")
        for fav in ctx.almacen.favoritos:
            if str(fav.get("url") or "").lower() == url.lower():
                return jsonify(_fav_publico(fav))
        info = {"live": False, "name": canal(url), "title": ""}
        try:
            live = sessions_mod.live_info(url)
            info.update(
                {
                    "live": bool(live.get("live")),
                    "name": live.get("uploader") or canal(url),
                    "title": live.get("title") or "",
                    "category": live.get("category") or "",
                }
            )
        except Exception:
            pass
        fav = {
            "id": uuid.uuid4().hex[:8],
            "url": url,
            "name": info.get("name") or canal(url),
            "ident": login_canal(url) or info.get("name") or canal(url),
            "platform": plataforma(url),
            "auto": True,
            "title": info.get("title") or "",
            "category": info.get("category") or "",
            "created": time.time(),
        }
        ctx.almacen.favoritos.append(fav)
        ctx.almacen.guardar_favoritos()
        _comprobar_fav(fav)
        return jsonify(_fav_publico(fav))

    @app.patch("/api/favorites/<fid>")
    @_api
    def update_favorite(fid: str):
        for fav in ctx.almacen.favoritos:
            if str(fav.get("id")) == fid:
                if "auto" in _cuerpo():
                    fav["auto"] = _bool(_cuerpo().get("auto"), True)
                ctx.almacen.guardar_favoritos()
                return jsonify(_fav_publico(fav))
        abort(404)

    @app.delete("/api/favorites/<fid>")
    @_api
    def delete_favorite(fid: str):
        ctx.almacen.favoritos = [f for f in ctx.almacen.favoritos if str(f.get("id")) != fid]
        ctx.almacen.guardar_favoritos()
        return jsonify({"ok": True})

    # ------------------------------------------------------------------ sesiones
    @app.get("/api/sessions")
    @_api
    def list_sessions():
        return jsonify(ctx.gestor.listar())

    @app.post("/api/sessions")
    @_api
    def create_session():
        body = _cuerpo()
        url = _texto(body.get("url"))
        archivo = _texto(body.get("file"))
        ajustes = body.get("settings") if isinstance(body.get("settings"), dict) else {}
        if not url and not archivo:
            raise RuntimeError("Pega el enlace de un directo o elige un vídeo.")
        if url and not re.match(r"https?://", url, re.IGNORECASE):
            raise RuntimeError(
                "Pega el enlace de un directo de YouTube, Twitch (twitch.tv/canal) o Kick (kick.com/canal)."
            )
        sesion = ctx.gestor.crear(url=url, file=archivo, settings=ajustes)
        if archivo:
            ctx.trabajos.preparar_local(sesion, archivo)
        else:
            ctx.trabajos.preparar_enlace(sesion)
        return jsonify(sesion.resumen())

    @app.get("/api/sessions/<sid>")
    @_api
    def session_detail(sid: str):
        return jsonify(_sesion(sid).detalle())

    @app.delete("/api/sessions/<sid>")
    @_api
    def delete_session(sid: str):
        sesion = _sesion(sid)
        # los cortes ya hechos se conservan en la carpeta del canal
        listos = [c for c in sesion.clips if c.get("state") == "listo" and sesion.clip_path(c)]
        for clip in listos:
            ctx.almacen.exportar_clip(sesion, clip)
        ctx.trabajos.detener(sesion)
        ctx.gestor.borrar(sid)
        return jsonify({"ok": True})

    @app.get("/api/frame")
    @_api
    def source_frame():
        sid = _texto(request.args.get("sid"))
        sesion = ctx.gestor.obtener(sid)
        if sesion is None:
            abort(404)
        origen = sesion.src_path()
        if origen is None:
            # Un VOD no tiene el vídeo entero: se usa la miniatura de un corte.
            for clip in sesion.clips:
                thumb = sesion.thumb_path(clip)
                if thumb is not None:
                    return Response(
                        thumb.read_bytes(), mimetype="image/jpeg",
                        headers={"Cache-Control": "no-store"},
                    )
            abort(404)
        try:
            dur = float(media.probe(origen).get("duration") or 0.0)
        except Exception:
            dur = 0.0
        en = _texto(request.args.get("t"))
        at = 0.0
        if en:
            try:
                valor = float(en)
                at = max(0.0, valor if valor < 100000 else dur - 1.0)
            except ValueError:
                at = 0.0
        if dur:
            at = min(at, max(0.0, dur - 0.2))
        data = media.frame_jpeg(origen, at, width=640)
        # En una grabación en curso el último grupo de fotogramas aún no está
        # completo: se prueba un poco antes para no devolver una imagen vacía.
        for atras in (2.0, 5.0, 10.0):
            if data or not dur or at - atras <= 0:
                break
            data = media.frame_jpeg(origen, at - atras, width=640)
        if not data:
            abort(404)
        return Response(data, mimetype="image/jpeg", headers={"Cache-Control": "no-store"})

    @app.post("/api/sessions/<sid>/stop")
    @_api
    def stop_session(sid: str):
        return jsonify(ctx.trabajos.detener(_sesion(sid)))

    @app.post("/api/sessions/<sid>/resume")
    @_api
    def resume_session(sid: str):
        return jsonify(ctx.trabajos.reanudar(_sesion(sid)))

    @app.post("/api/sessions/<sid>/reanalyze")
    @_api
    def reanalyze_session(sid: str):
        # Vuelve a escuchar la grabación de un directo ya guardado, sin tener
        # que grabar otra vez por haber cerrado la app a mitad.
        return jsonify(ctx.trabajos.reanalizar(_sesion(sid)))

    @app.post("/api/sessions/<sid>/next-range")
    @_api
    def next_range_session(sid: str):
        # VOD largos: analiza el tramo siguiente sin crear otra sesión.
        body = _cuerpo()
        minutos = body.get("minutos") or body.get("minutes")
        return jsonify(ctx.trabajos.seguir_tramo(_sesion(sid), minutos))

    @app.post("/api/sessions/<sid>/render-pending")
    @_api
    def render_pending(sid: str):
        # Los cortes automáticos se crean «pendientes» y solo se renderiza el
        # mejor: aquí se encola el resto a petición del usuario.
        draft = bool(_cuerpo().get("draft"))
        return jsonify(ctx.trabajos.renderizar_pendientes(_sesion(sid), draft))

    @app.post("/api/sessions/<sid>/free")
    @_api
    def free_recording(sid: str):
        return jsonify(ctx.trabajos.liberar(_sesion(sid)))

    @app.patch("/api/sessions/<sid>/settings")
    @_api
    def update_settings(sid: str):
        sesion = _sesion(sid)
        body = _cuerpo()
        if "keywords" in body:
            valor = body.get("keywords")
            if isinstance(valor, str):
                body["keywords"] = [p.strip() for p in valor.split(",") if p.strip()][:40]
            elif isinstance(valor, list):
                body["keywords"] = [str(p).strip() for p in valor if str(p).strip()][:40]
        _fusionar(sesion.settings, body)
        sesion.guardar()
        return jsonify({"settings": sesion.settings})

    @app.get("/api/sessions/<sid>/vocab")
    @_api
    def vocab_get(sid: str):
        return jsonify(_sesion(sid).datos.get("vocab") or {})

    @app.put("/api/sessions/<sid>/vocab")
    @_api
    def vocab_put(sid: str):
        return jsonify(ctx.trabajos.aprender_vocab(_sesion(sid), _cuerpo()))

    @app.delete("/api/sessions/<sid>/learn")
    @_api
    def forget_learning(sid: str):
        sesion = _sesion(sid)
        sesion.datos["learn"] = {}
        sesion.datos["peaks"] = []
        sesion.guardar()
        return jsonify({"ok": True})

    @app.post("/api/sessions/<sid>/clip")
    @_api
    def manual_clip(sid: str):
        sesion = _sesion(sid)
        body = _cuerpo()
        if body.get("mark"):
            return jsonify(ctx.trabajos.marca(sesion, str(body.get("mark"))))
        if body.get("seconds") is not None:
            return jsonify(ctx.trabajos.grabar_ahora(sesion, _entero(body.get("seconds"), 30)))
        if body.get("from") is not None and body.get("to") is not None:
            a = float(body.get("from") or 0)
            b = float(body.get("to") or 0)
            if b - a < 1.0:
                raise RuntimeError("El corte es demasiado corto.")
            if not sesion.tiene_medio():
                raise RuntimeError("El vídeo de esta sesión ya no está en el disco.")
            motivo = "Momento buscado"
            if body.get("q"):
                motivo += f" · {str(body.get('q'))[:80]}"
            clip = sesion.nuevo_clip(a, b, source="manual", reason=motivo, sig="manual")
            clip["state"] = "esperando"
            clip["step"] = "En cola…"
            sesion.guardar()
            ctx.trabajos.renderizar(sesion, clip)
            return jsonify({"clip": clip["id"], "pending": False})
        raise RuntimeError("No se ha indicado qué momento cortar.")

    @app.get("/api/sessions/<sid>/search")
    @_api
    def search_get(sid: str):
        return jsonify(ctx.trabajos.busqueda(_sesion(sid)))

    @app.post("/api/sessions/<sid>/search")
    @_api
    def search_start(sid: str):
        sesion = _sesion(sid)
        consulta = _texto(_cuerpo().get("q"))
        if len(consulta) < 2:
            raise RuntimeError("Escribe qué momento buscas.")
        ctx.trabajos._busquedas[sid] = {
            "q": consulta, "done": False, "pct": 1, "step": "Leyendo lo que se dijo…",
            "results": [], "maybe": [], "error": "",
            "cover": [0, sesion.datos.get("duration") or 0], "secs": 0, "smart": False,
        }
        threading.Thread(
            target=ctx.trabajos.buscar,
            args=(sesion, consulta),
            daemon=True,
            name="buscar-momento",
        ).start()
        return jsonify(ctx.trabajos.busqueda(sesion))

    @app.delete("/api/sessions/<sid>/search")
    @_api
    def search_cancel(sid: str):
        ctx.trabajos.cancelar_busqueda(_sesion(sid))
        return jsonify({"ok": True})

    # -------------------------------------------------------------------- cortes
    @app.delete("/api/sessions/<sid>/clips/<cid>")
    @_api
    def delete_clip(sid: str, cid: str):
        sesion = _sesion(sid)
        if not sesion.borrar_clip(cid):
            abort(404)
        return jsonify({"ok": True})

    @app.get("/api/sessions/<sid>/clips/<cid>/subs")
    @_api
    def clip_subs(sid: str, cid: str):
        sesion = _sesion(sid)
        return jsonify(ctx.trabajos.subs_clip(sesion, _clip(sesion, cid)))

    @app.route("/api/sessions/<sid>/clips/<cid>/ideas", methods=["GET", "POST"])
    @_api
    def clip_ideas_api(sid: str, cid: str):
        sesion = _sesion(sid)
        clip = _clip(sesion, cid)
        n = request.args.get("n")
        if n is None:
            n = _cuerpo().get("n", 0)
        return jsonify(ctx.trabajos.ideas(sesion, clip, max(0, _entero(n, 0))))

    @app.post("/api/sessions/<sid>/clips/<cid>/reexport")
    @_api
    def reexport_clip(sid: str, cid: str):
        sesion = _sesion(sid)
        return jsonify(ctx.trabajos.reexportar(sesion, _clip(sesion, cid), _cuerpo()))

    @app.post("/api/sessions/<sid>/clips/<cid>/retry")
    @_api
    def retry_clip(sid: str, cid: str):
        sesion = _sesion(sid)
        return jsonify(ctx.trabajos.reintentar(sesion, _clip(sesion, cid)))

    @app.post("/api/sessions/<sid>/clips/<cid>/draft")
    @_api
    def draft_clip(sid: str, cid: str):
        # 360p rápido para decidir qué momentos merecen el render definitivo.
        sesion = _sesion(sid)
        return jsonify(ctx.trabajos.renderizar_draft(sesion, _clip(sesion, cid)))

    @app.post("/api/sessions/<sid>/clips/<cid>/final")
    @_api
    def final_clip(sid: str, cid: str):
        sesion = _sesion(sid)
        return jsonify(ctx.trabajos.reexportar(sesion, _clip(sesion, cid), {"draft": False}))

    @app.post("/api/sessions/<sid>/clips/<cid>/reveal")
    @_api
    def reveal_clip(sid: str, cid: str):
        sesion = _sesion(sid)
        clip = _clip(sesion, cid)
        archivo = ctx.almacen.ruta_exportada(sesion, clip) or sesion.clip_path(clip)
        if archivo is None or not Path(archivo).is_file():
            archivo = sesion.clip_path(clip)
        if archivo is None:
            raise RuntimeError("El vídeo del corte ya no está en el disco.")
        _revelar(archivo)
        return jsonify({"ok": True})

    @app.post("/api/sessions/<sid>/clips/<cid>/project")
    @_api
    def clip_project(sid: str, cid: str):
        sesion = _sesion(sid)
        return jsonify(ctx.trabajos.proyecto(sesion, _clip(sesion, cid)))

    @app.get("/api/sessions/<sid>/clips/<cid>/project.zip")
    @_api
    def clip_project_zip(sid: str, cid: str):
        sesion = _sesion(sid)
        clip = _clip(sesion, cid)
        proj = clip.get("proj") or {}
        nombre = proj.get("zip") or f"proyecto_{cid}.zip"
        ruta = sesion.dir / nombre
        if not ruta.is_file() or ruta.stat().st_size < 1024:
            origen = sesion.clip_source(clip) or sesion.src_path() or sesion.audio_path()
            if origen is None:
                raise RuntimeError("El vídeo de esta sesión ya no está en el disco.")
            tpl = copy.deepcopy(ctx.almacen.plantilla((clip.get("tpl") or {}).get("id")))
            ruta = video.project_zip(sesion, clip, origen, tpl)
            clip["proj"] = {**(clip.get("proj") or {}), "zip": ruta.name, "state": "listo"}
            sesion.guardar()
        return send_file(ruta, as_attachment=True, download_name=ruta.name, conditional=True)

    @app.post("/api/sessions/<sid>/clips/<cid>/project/reveal")
    @_api
    def clip_project_reveal(sid: str, cid: str):
        sesion = _sesion(sid)
        clip = _clip(sesion, cid)
        proj = clip.get("proj") or {}
        ruta = sesion.dir / (proj.get("zip") or f"proyecto_{cid}.zip")
        if not ruta.is_file():
            origen = sesion.clip_source(clip) or sesion.src_path() or sesion.audio_path()
            if origen is None:
                raise RuntimeError("El vídeo de esta sesión ya no está en el disco.")
            tpl = copy.deepcopy(ctx.almacen.plantilla((clip.get("tpl") or {}).get("id")))
            ruta = video.project_zip(sesion, clip, origen, tpl)
            clip["proj"] = {**(clip.get("proj") or {}), "zip": ruta.name, "state": "listo"}
            sesion.guardar()
        _revelar(ruta)
        return jsonify({"ok": True})

    @app.post("/api/sessions/<sid>/clips/<cid>/trim")
    @_api
    def trim_preview(sid: str, cid: str):
        sesion = _sesion(sid)
        clip = _clip(sesion, cid)
        origen = sesion.clip_source(clip) or sesion.src_path()
        base = 0.0
        if origen is None:
            a = float(clip.get("a") or 0)
            b = float(clip.get("b") or 0)
            if b - a < 1:
                raise RuntimeError("El corte no tiene duración.")
            origen, base = ctx.trabajos.fuente_tramo(sesion, a, b, pad=20.0)
        archivo, w0, w1 = video.trim_window(sesion.dir, clip, origen, base=base)
        niveles, paso = video.audio_levels(origen, w0 - base, w1 - base, offset=base)
        return jsonify(
            {
                "w0": round(w0, 2),
                "w1": round(w1, 2),
                "a": float(clip.get("a") or w0),
                "b": float(clip.get("b") or w1),
                "peak": clip.get("peak"),
                "levels": niveles,
                "step": paso,
                "url": f"/media/{sid}/{archivo.name}?v={int(time.time())}",
            }
        )

    @app.delete("/api/sessions/<sid>/clips/<cid>/trim")
    @_api
    def trim_close(sid: str, cid: str):
        sesion = _sesion(sid)
        for path in sesion.dir.glob(f"trim_{cid}*.mp4"):
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
        return jsonify({"ok": True})

    @app.post("/api/sessions/<sid>/clips/<cid>/tiktok")
    @_api
    def tiktok_send(sid: str, cid: str):
        _sesion(sid)
        conf = ctx.almacen.ajustes.get("tiktok") or {}
        if not conf.get("token"):
            raise RuntimeError("TikTok no está conectado. Conéctalo en «Espacio y exportación».")
        raise RuntimeError(
            "TikTok ha cambiado su API: sube el corte desde la web de TikTok. "
            "El vídeo ya está en tu carpeta de cortes."
        )

    @app.post("/api/sessions/<sid>/clips/<cid>/youtube")
    @_api
    def youtube_send(sid: str, cid: str):
        _sesion(sid)
        raise RuntimeError("YouTube no está disponible en esta versión libre.")

    # ------------------------------------------------------------- proveedores
    @app.get("/api/tiktok")
    @_api
    def tiktok_get():
        conf = ctx.almacen.ajustes.get("tiktok") or {}
        return jsonify(
            {
                "client_key": "" if not conf.get("client_key") else "configurado",
                "configured": bool(conf.get("client_key") and conf.get("client_secret")),
                "connected": bool(conf.get("token")),
                "name": conf.get("name") or "",
                "redirect": f"http://127.0.0.1:{app.config.get('PUERTO', 5099)}/tiktok/callback/",
                "stats": bool(conf.get("stats")),
                "stats_at": float(conf.get("stats_at") or 0),
                "stats_error": conf.get("stats_error") or "",
                "stats_n": int(conf.get("stats_n") or 0),
            }
        )

    @app.post("/api/tiktok/keys")
    @_api
    def tiktok_keys():
        body = _cuerpo()
        conf = dict(ctx.almacen.ajustes.get("tiktok") or {})
        conf["client_key"] = _texto(body.get("client_key"))
        conf["client_secret"] = _texto(body.get("client_secret"))
        ctx.almacen.set(tiktok=conf)
        return jsonify({"ok": True, "configured": bool(conf["client_key"] and conf["client_secret"])})

    @app.post("/api/tiktok/connect")
    @_api
    def tiktok_connect():
        conf = ctx.almacen.ajustes.get("tiktok") or {}
        if not (conf.get("client_key") and conf.get("client_secret")):
            raise RuntimeError("Escribe primero la clave y el secreto de tu app de TikTok.")
        import hashlib
        import base64

        estado = uuid.uuid4().hex
        verificador = uuid.uuid4().hex + uuid.uuid4().hex
        reto = base64.urlsafe_b64encode(hashlib.sha256(verificador.encode()).digest()).decode().rstrip("=")
        app.config["TIKTOK_STATE"] = estado
        app.config["TIKTOK_VERIFIER"] = verificador
        redir = f"http://127.0.0.1:{app.config.get('PUERTO', 5099)}/tiktok/callback/"
        url = (
            "https://www.tiktok.com/v2/auth/authorize/?client_key="
            + urllib.parse.quote(conf["client_key"])
            + "&scope=" + urllib.parse.quote("user.info.basic,video.upload,video.publish")
            + "&response_type=code&redirect_uri=" + urllib.parse.quote(redir, safe="")
            + "&state=" + estado
            + "&code_challenge=" + reto
            + "&code_challenge_method=S256"
        )
        try:
            os.startfile(url)  # type: ignore[attr-defined]
        except Exception:
            pass
        return jsonify({"url": url, "opened": True})

    @app.post("/api/tiktok/stats")
    @_api
    def tiktok_stats():
        return jsonify({"ok": True, "stats": False, "error": ""})

    @app.post("/api/tiktok/disconnect")
    @_api
    def tiktok_disconnect():
        conf = dict(ctx.almacen.ajustes.get("tiktok") or {})
        conf.update({"token": "", "refresh_token": "", "name": ""})
        ctx.almacen.set(tiktok=conf)
        return jsonify({"ok": True})

    @app.get("/tiktok/callback/")
    def tiktok_callback():
        codigo = _texto(request.args.get("code"))
        error = _texto(request.args.get("error_description") or request.args.get("error"))
        if error:
            return Response(
                f"<html><body style='font-family:sans-serif;padding:32px'>"
                f"<h3>No se pudo conectar TikTok</h3><p>{error}</p>"
                f"<p>Puedes cerrar esta pestaña.</p></body></html>",
                mimetype="text/html",
            )
        if not codigo:
            return Response("<html><body>Falta el código de TikTok.</body></html>", mimetype="text/html")
        conf = dict(ctx.almacen.ajustes.get("tiktok") or {})
        redir = f"http://127.0.0.1:{app.config.get('PUERTO', 5099)}/tiktok/callback/"
        datos = urllib.parse.urlencode(
            {
                "client_key": conf.get("client_key") or "",
                "client_secret": conf.get("client_secret") or "",
                "code": codigo,
                "grant_type": "authorization_code",
                "redirect_uri": redir,
                "code_verifier": app.config.get("TIKTOK_VERIFIER") or "",
            }
        ).encode()
        try:
            peticion = urllib.request.Request(
                "https://open.tiktokapis.com/v2/oauth/token/",
                data=datos,
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                method="POST",
            )
            with urllib.request.urlopen(peticion, timeout=20) as respuesta:
                data = json.loads(respuesta.read().decode("utf-8", "ignore"))
            conf["token"] = data.get("access_token") or ""
            conf["refresh_token"] = data.get("refresh_token") or ""
            if conf["token"]:
                ctx.almacen.set(tiktok=conf)
                mensaje = "<h3>TikTok conectado</h3><p>Ya puedes cerrar esta pestaña y volver a Clipsito.</p>"
            else:
                mensaje = "<h3>TikTok no ha devuelto un token</h3><p>" + json.dumps(data)[:500] + "</p>"
        except Exception as exc:  # noqa: BLE001
            mensaje = "<h3>Error al conectar TikTok</h3><p>" + str(exc)[:300] + "</p>"
        return Response(
            "<html><body style='font-family:sans-serif;padding:32px'>" + mensaje + "</body></html>",
            mimetype="text/html",
        )

    @app.get("/api/youtube")
    @_api
    def youtube_get():
        conf = ctx.almacen.ajustes.get("youtube") or {}
        return jsonify(
            {
                "builtin": False,
                "enabled": False,
                "configured": bool(conf.get("client_id") and conf.get("client_secret")),
                "connected": bool(conf.get("refresh_token")),
                "client_id": "" if not conf.get("client_id") else "configurado",
                "name": conf.get("name") or "",
                "privacy": conf.get("privacy") or "public",
                "redirect": f"http://127.0.0.1:{app.config.get('PUERTO', 5099)}/",
            }
        )

    @app.post("/api/youtube/keys")
    @_api
    def youtube_keys():
        body = _cuerpo()
        conf = dict(ctx.almacen.ajustes.get("youtube") or {})
        conf["client_id"] = _texto(body.get("client_id"))
        conf["client_secret"] = _texto(body.get("client_secret"))
        ctx.almacen.set(youtube=conf)
        return jsonify({"ok": True})

    @app.post("/api/youtube/connect")
    @_api
    def youtube_connect():
        raise RuntimeError("YouTube no está disponible en esta versión libre. Usa TikTok o sube el vídeo a mano.")

    @app.post("/api/youtube/disconnect")
    @_api
    def youtube_disconnect():
        conf = dict(ctx.almacen.ajustes.get("youtube") or {})
        conf.update({"refresh_token": "", "name": ""})
        ctx.almacen.set(youtube=conf)
        return jsonify({"ok": True})

    @app.put("/api/youtube/privacy")
    @_api
    def youtube_privacy():
        conf = dict(ctx.almacen.ajustes.get("youtube") or {})
        conf["privacy"] = _texto(_cuerpo().get("privacy")) or "public"
        ctx.almacen.set(youtube=conf)
        return jsonify({"ok": True, "privacy": conf["privacy"]})

    # ------------------------------------------------------------------ resumen
    @app.get("/api/summary")
    @_api
    def summary_get():
        dias = max(1, _entero(request.args.get("days"), 7))
        return jsonify(
            {
                "channels": ctx.trabajos.canales_resumen(dias),
                "job": ctx.trabajos.estado_resumen(),
            }
        )

    @app.post("/api/summary")
    @_api
    def summary_start():
        return jsonify(ctx.trabajos.iniciar_resumen(_cuerpo()))

    @app.post("/api/summary/reveal")
    @_api
    def summary_reveal():
        estado = ctx.trabajos.estado_resumen()
        salida = _texto(estado.get("out"))
        if salida and Path(salida).exists():
            _revelar(Path(salida))
        else:
            ctx.trabajos.abrir_carpeta(config.DATOS / "resumenes")
        return jsonify({"ok": True})

    # ------------------------------------------------------------- actualización
    @app.get("/api/update")
    @_api
    def update_status():
        return jsonify(_update_estado())

    @app.post("/api/update/check")
    @_api
    def update_check():
        estado = _update_estado()
        estado["checked"] = time.time()
        estado["notes"] = ["Esta es la versión libre: sin pagos y sin marca de agua."]
        estado["error"] = "Esta versión se instala desde el código fuente: no hay actualizaciones automáticas."
        return jsonify(estado)

    @app.post("/api/update/download")
    @_api
    def update_download():
        estado = _update_estado()
        estado["state"] = "idle"
        estado["error"] = "Esta versión se instala desde el código fuente: no hay actualizaciones automáticas."
        return jsonify(estado)

    @app.post("/api/update/apply")
    @_api
    def update_apply():
        estado = _update_estado()
        estado["state"] = "idle"
        estado["error"] = "Esta versión se instala desde el código fuente: no hay actualizaciones automáticas."
        return jsonify(estado)

    # ------------------------------------------------------------------ apagar
    @app.post("/api/shutdown")
    @_api
    def api_shutdown():
        objetivo = ctx.apagar or app.config.get("APAGAR")
        if objetivo:
            threading.Thread(target=objetivo, daemon=True, name="apagar").start()
        return jsonify({"ok": True})

    # ------------------------------------------------------------------ medios
    @app.get("/media/<sid>/<path:name>")
    def media_file(sid: str, name: str):
        sesion = ctx.gestor.obtener(sid)
        if sesion is None:
            abort(404)
        relativa = Path(str(name))
        if relativa.is_absolute() or ".." in relativa.parts:
            abort(404)
        ruta = sesion.dir / relativa
        if not ruta.is_file():
            abort(404)
        descargar = _texto(request.args.get("dl")) in ("1", "true", "si")
        tipo = mimetypes.guess_type(ruta.name)[0] or "application/octet-stream"
        return send_file(
            ruta,
            mimetype=tipo,
            as_attachment=descargar,
            download_name=ruta.name if descargar else None,
            conditional=True,
            max_age=0,
        )

    # hilo que vigila los canales favoritos (una sola vez)
    if _fav_hilo is None or not _fav_hilo.is_alive():
        _fav_hilo = threading.Thread(target=_vigilar_favoritos, daemon=True, name="vigilar-favoritos")
        _fav_hilo.start()


def _guardar_marca(archivo, prefijo: str) -> str:
    """Guarda el logo/fondo/marco y devuelve el nombre con el que se sirve."""
    nombre = str(archivo.filename or "")
    extension = Path(nombre).suffix.lower()
    if extension not in (".png", ".jpg", ".jpeg", ".webp"):
        raise RuntimeError("La imagen tiene que ser PNG, JPG o WebP.")
    datos = archivo.read()
    if len(datos) > 20_000_000:
        raise RuntimeError("La imagen es demasiado grande (máximo 20 MB).")
    firma = datos[:12]
    valido = (
        firma.startswith(b"\x89PNG")
        or firma.startswith(b"\xff\xd8")
        or (firma.startswith(b"RIFF") and b"WEBP" in firma)
    )
    if not valido:
        raise RuntimeError("El archivo no parece una imagen PNG, JPG o WebP.")
    config.MARCA.mkdir(parents=True, exist_ok=True)
    destino = _nombre_libre(config.MARCA, f"{prefijo}-{time.strftime('%Y%m%d')}", extension)
    destino.write_bytes(datos)
    return destino.name
