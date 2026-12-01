from __future__ import annotations

import math
from typing import Sequence

from app.cdm import Ubicacion

from .base import Matrices, linea_recta


class ProveedorHaversine:
    """Distancia ortodrómica x factor de circuidad, a velocidad promedio constante. Sin dependencia externa."""

    nombre = "HAVERSINE"
    RADIO_TIERRA_M = 6_371_000.0

    def __init__(self, velocidad_kmh: float, factor_circuidad: float):
        self.velocidad_ms = velocidad_kmh / 3.6
        self.circuidad = factor_circuidad

    def _dist(self, a: Ubicacion, b: Ubicacion) -> float:
        la1, lo1, la2, lo2 = map(math.radians, (a.lat, a.lon, b.lat, b.lon))
        h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
        return 2 * self.RADIO_TIERRA_M * math.asin(math.sqrt(h)) * self.circuidad

    def calcular(self, puntos: Sequence[Ubicacion], perfil: str = "") -> Matrices:
        n = len(puntos)
        dist = [[0] * n for _ in range(n)]
        tiempo = [[0] * n for _ in range(n)]
        for i in range(n):
            for j in range(i + 1, n):
                d = self._dist(puntos[i], puntos[j])
                dist[i][j] = dist[j][i] = int(round(d))
                tiempo[i][j] = tiempo[j][i] = int(math.ceil(d / self.velocidad_ms))
        return Matrices(dist, tiempo, None, self.nombre)

    def geometria(self, puntos: Sequence[Ubicacion], perfil: str = "") -> list[list[float]]:
        return linea_recta(puntos)
