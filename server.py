"""Servidor propio de Clipsito.

Arranca la app Flask que sirve la interfaz original (``web/index.html``) y la
misma API HTTP del backend de Clipsito. Todo el backend es Python editable
(paquete ``servidor``); no se carga ningún ``.pyd``.

Uso:
    .venv\\Scripts\\python.exe server.py
    .venv\\Scripts\\python.exe server.py --puerto 5099 --datos .cache\\datos
"""
from __future__ import annotations

import argparse
import os
import socket
import sys
import threading
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent


def _puerto_libre(desde: int) -> int:
    for puerto in range(max(1024, desde), desde + 40):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", puerto))
                return puerto
            except OSError:
                continue
    return desde


def crear_app(datos: str | None = None, puerto: int = 5077):
    """Crea la app Flask. ``datos`` se aplica antes de cargar la configuración."""
    if datos:
        os.environ["CLIPSITORD_DATA"] = str(Path(datos).expanduser())
    os.environ.setdefault("PYTHONUTF8", "1")

    from flask import Flask

    from servidor import api, config
    from servidor.contexto import ctx, iniciar

    app = Flask(
        __name__,
        static_folder=str(config.WEB / "static"),
        template_folder=str(config.WEB),
    )
    app.config["PUERTO"] = int(puerto)
    app.config["DATOS"] = str(config.DATOS)
    app.config["APAGAR"] = None

    iniciar()
    api.registrar(app)
    ctx.apagar = app.config.get("APAGAR")
    return app, config


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Servidor de Clipsito")
    parser.add_argument("--puerto", type=int, default=None, help="puerto HTTP (por defecto 5077)")
    parser.add_argument("--host", default="127.0.0.1", help="dirección de escucha (por defecto solo local)")
    parser.add_argument("--datos", default=None, help="carpeta de datos (por defecto %%LOCALAPPDATA%%\\clipsitord\\datos)")
    parser.add_argument("--libre-puerto", action="store_true", help="si el puerto está ocupado, usa el siguiente libre")
    args = parser.parse_args(argv)

    puerto = args.puerto or int(os.environ.get("CLIPSITORD_PORT") or os.environ.get("PORT") or 5077)
    if args.libre_puerto:
        puerto = _puerto_libre(puerto)

    app, config = crear_app(args.datos, puerto)
    from servidor import movil
    from servidor.contexto import ctx

    config.ensure_dirs()

    from werkzeug.serving import make_server

    servidor = make_server(args.host, puerto, app, threaded=True)
    servidor.daemon_threads = True

    # La pasarela móvil (puerto 5078) reenvía a este mismo servidor local.
    movil.configurar(puerto)

    def apagar() -> None:
        # shutdown() no puede llamarse desde el hilo que atiende la petición.
        time.sleep(0.35)
        try:
            movil.parar()
        except Exception:
            pass
        try:
            servidor.shutdown()
        except Exception:
            pass

    ctx.apagar = apagar
    app.config["APAGAR"] = apagar

    # La detección de la tarjeta gráfica tarda unos segundos: se hace aparte.
    def probar_encoder() -> None:
        try:
            ctx.trabajos.probar_encoder()
        except Exception:
            pass

    threading.Thread(target=probar_encoder, daemon=True, name="probar-encoder").start()

    # Si el usuario dejó activado «Controlar desde el móvil», se abre solo.
    try:
        movil.autostart()
    except Exception as exc:  # noqa: BLE001
        print(f"Móvil: no se pudo abrir la pasarela: {exc}", flush=True)

    print(f"Clipsito {config.VERSION} en http://{args.host}:{puerto}/  (datos: {config.DATOS})", flush=True)
    try:
        servidor.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        try:
            movil.parar()
        except Exception:
            pass
        try:
            servidor.server_close()
        except Exception:
            pass
        print("Servidor detenido.", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
