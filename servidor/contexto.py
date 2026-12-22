"""Objetos compartidos por toda la app (se rellenan al arrancar el servidor)."""
from __future__ import annotations


class Contexto:
    almacen = None
    gestor = None
    trabajos = None
    apagar = None  # callable que detiene el servidor


ctx = Contexto()


def iniciar() -> None:
    from .almacen import Almacen
    from .modelo import Gestor
    from .trabajos import Trabajos

    if ctx.almacen is not None:
        return
    ctx.almacen = Almacen()
    ctx.gestor = Gestor(ctx.almacen)
    ctx.trabajos = Trabajos(ctx.almacen, ctx.gestor)
