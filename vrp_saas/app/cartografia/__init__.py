"""Proveedores de matrices de distancia/tiempo.

Fase 1: Haversine con factor de circuidad.  Fase 2: OSRM (misma interfaz `ProveedorMatriz`).
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Protocol, Sequence

from app.cdm import Ubicacion


@dataclass(frozen=True)
class Matrices:
    distancia_m: list[list[int]]
    tiempo_seg: list[list[int]]


class ProveedorMatriz(Protocol):
    def calcular(self, puntos: Sequence[Ubicacion]) -> Matrices: ...


class ProveedorHaversine:
    RADIO_TIERRA_M = 6_371_000.0

    def __init__(self, velocidad_kmh: float, factor_circuidad: float):
        self.velocidad_ms = velocidad_kmh / 3.6
        self.circuidad = factor_circuidad

    def _dist(self, a: Ubicacion, b: Ubicacion) -> float:
        la1, lo1, la2, lo2 = map(math.radians, (a.lat, a.lon, b.lat, b.lon))
        h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
        return 2 * self.RADIO_TIERRA_M * math.asin(math.sqrt(h)) * self.circuidad

    def calcular(self, puntos: Sequence[Ubicacion]) -> Matrices:
        n = len(puntos)
        dist = [[0] * n for _ in range(n)]
        tiempo = [[0] * n for _ in range(n)]
        for i in range(n):
            for j in range(i + 1, n):
                d = self._dist(puntos[i], puntos[j])
                dist[i][j] = dist[j][i] = int(round(d))
                tiempo[i][j] = tiempo[j][i] = int(math.ceil(d / self.velocidad_ms))
        return Matrices(dist, tiempo)
