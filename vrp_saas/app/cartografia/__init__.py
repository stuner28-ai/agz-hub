"""Proveedores de matrices de distancia/tiempo y de geometría de rutas.

Configuración del lado del servidor (las URLs nunca vienen en la solicitud, para evitar SSRF):
    VRP_OSRM_URL            servidor OSRM por defecto (p.ej. http://osrm-auto:5000)
    VRP_OSRM_URL_<PERFIL>   servidor para un perfil puntual (p.ej. VRP_OSRM_URL_CAMION=http://osrm-camion:5000)
    VRP_OSRM_TIMEOUT_SEG, VRP_OSRM_MAX_TABLA (debe coincidir con --max-table-size del servidor)
"""
from __future__ import annotations

import os
from typing import Optional

from .base import INALCANZABLE, ErrorCartografia, Matrices, ProveedorMatriz, linea_recta
from .haversine import ProveedorHaversine
from .osrm import ErrorOSRM, ProveedorOSRM

_PREFIJO = "VRP_OSRM_URL_"
_osrm_compartido: Optional[ProveedorOSRM] = None  # una instancia por proceso: comparte la caché entre solicitudes


def osrm_desde_entorno() -> Optional[ProveedorOSRM]:
    """ProveedorOSRM configurado por variables de entorno, o None si no hay ninguna URL."""
    global _osrm_compartido
    defecto = os.getenv("VRP_OSRM_URL")
    perfiles = {k[len(_PREFIJO):].lower(): v for k, v in os.environ.items() if k.startswith(_PREFIJO) and v}
    if not defecto and not perfiles:
        return None
    firma = (defecto, tuple(sorted(perfiles.items())))
    if _osrm_compartido is None or getattr(_osrm_compartido, "_firma", None) != firma:
        _osrm_compartido = ProveedorOSRM(
            perfiles, defecto,
            timeout_seg=float(os.getenv("VRP_OSRM_TIMEOUT_SEG", "30")),
            max_tabla=int(os.getenv("VRP_OSRM_MAX_TABLA", "100")),
        )
        _osrm_compartido._firma = firma
    return _osrm_compartido


__all__ = [
    "INALCANZABLE", "ErrorCartografia", "ErrorOSRM", "Matrices", "ProveedorMatriz", "ProveedorHaversine",
    "ProveedorOSRM", "linea_recta", "osrm_desde_entorno",
]
