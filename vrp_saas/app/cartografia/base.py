"""Contrato común de los proveedores cartográficos (Haversine, OSRM, y los que vengan)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Protocol, Sequence

from app.cdm import Ubicacion

# Valor para pares sin ruta vial (OSRM devuelve null). Supera cualquier horizonte => arco infactible en el solver.
INALCANZABLE = 10**8


class ErrorCartografia(Exception):
    """Fallo del proveedor (red, timeout, respuesta inválida o código de error del motor de ruteo)."""


@dataclass(frozen=True)
class Matrices:
    distancia_m: list[list[int]]
    tiempo_seg: list[list[int]]
    # Distancia (m) entre cada punto y el tramo de calle donde el motor lo "encastra". None si no aplica.
    snap_m: Optional[list[float]] = None
    fuente: str = "HAVERSINE"


class ProveedorMatriz(Protocol):
    nombre: str

    def calcular(self, puntos: Sequence[Ubicacion], perfil: str) -> Matrices: ...

    def geometria(self, puntos: Sequence[Ubicacion], perfil: str) -> list[list[float]]:
        """Trazado [lon, lat] que pasa por los puntos en orden (formato GeoJSON LineString)."""
        ...


def linea_recta(puntos: Sequence[Ubicacion]) -> list[list[float]]:
    return [[p.lon, p.lat] for p in puntos]
