"""Cliente del servicio HTTP de OSRM (Open Source Routing Machine), API v1.

  * /table  -> matrices de duración/distancia por calle. OSRM limita `sources x destinations <= max_table_size²`
               (por defecto 100): las matrices grandes se piden por bloques de `max_tabla` x `max_tabla` en paralelo.
  * /route  -> geometría completa del viaje (GeoJSON) para el mapa. OSRM limita las coordenadas por consulta
               (`max_viaroute_size`, 500 por defecto): los viajes largos se piden por tramos y se concatenan.
  * Pares sin ruta (null) -> INALCANZABLE. La distancia de "encastre" (snap) de cada punto a la red se informa
    para detectar geocodificaciones malas.

Sólo usa la biblioteca estándar. Las URLs base se configuran del lado del servidor (nunca desde la solicitud).
"""
from __future__ import annotations

import json
import logging
import math
import threading
import time
import urllib.error
import urllib.request
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from typing import Optional, Sequence

from app.cdm import Ubicacion

from .base import INALCANZABLE, ErrorCartografia, Matrices

log = logging.getLogger(__name__)


class ErrorOSRM(ErrorCartografia):
    def __init__(self, codigo: str, mensaje: str):
        super().__init__(f"OSRM {codigo}: {mensaje}")
        self.codigo = codigo


def _coords(puntos: Sequence[Ubicacion]) -> str:
    return ";".join(f"{p.lon:.6f},{p.lat:.6f}" for p in puntos)


class ProveedorOSRM:
    nombre = "OSRM"

    def __init__(self, urls_por_perfil: dict[str, str], url_defecto: Optional[str] = None, timeout_seg: float = 30,
                 max_tabla: int = 100, max_ruta: int = 500, reintentos: int = 2, paralelo: int = 4,
                 tam_cache: int = 64):
        self.urls = {k: v.rstrip("/") for k, v in urls_por_perfil.items()}
        self.url_defecto = url_defecto.rstrip("/") if url_defecto else None
        self.timeout = timeout_seg
        self.max_tabla = max_tabla
        self.max_ruta = max_ruta
        self.reintentos = reintentos
        self.paralelo = paralelo
        self._cache: OrderedDict[tuple, Matrices] = OrderedDict()
        self._tam_cache = tam_cache
        self._lock = threading.Lock()
        self.consultas = 0  # métrica simple (también la usan los tests)

    # ------------------------------------------------------------------ HTTP
    def _url(self, perfil: str) -> str:
        url = self.urls.get(perfil) or self.url_defecto
        if not url:
            raise ErrorCartografia(f"No hay servidor OSRM configurado para el perfil '{perfil}'")
        return url

    def _get(self, url: str) -> dict:
        ultimo: Exception | None = None
        for intento in range(self.reintentos + 1):
            with self._lock:
                self.consultas += 1
            try:
                with urllib.request.urlopen(url, timeout=self.timeout) as r:
                    datos = json.loads(r.read())
            except urllib.error.HTTPError as e:  # OSRM responde 400 con {"code": ..., "message": ...}
                try:
                    datos = json.loads(e.read())
                except Exception:
                    datos = None
                if datos is None or e.code >= 500:
                    ultimo = ErrorCartografia(f"HTTP {e.code} desde OSRM")
                    time.sleep(0.2 * 2**intento)
                    continue
            except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as e:
                ultimo = ErrorCartografia(f"OSRM no disponible: {e}")
                time.sleep(0.2 * 2**intento)
                continue
            if datos.get("code") != "Ok":
                raise ErrorOSRM(datos.get("code", "?"), datos.get("message", ""))  # error lógico: no reintentar
            return datos
        raise ultimo or ErrorCartografia("OSRM no disponible")

    # ------------------------------------------------------------------ /table
    def calcular(self, puntos: Sequence[Ubicacion], perfil: str) -> Matrices:
        clave = (perfil, tuple((round(p.lat, 6), round(p.lon, 6)) for p in puntos))
        with self._lock:
            if clave in self._cache:
                self._cache.move_to_end(clave)
                return self._cache[clave]
        n = len(puntos)
        dist = [[0] * n for _ in range(n)]
        tiempo = [[0] * n for _ in range(n)]
        snap: list[float] = [0.0] * n
        bloques = [list(range(i, min(i + self.max_tabla, n))) for i in range(0, n, self.max_tabla)]
        tareas = [(a, b) for a in bloques for b in bloques]
        base = self._url(perfil)

        def pedir(origenes: list[int], destinos: list[int]):
            indices = list(dict.fromkeys(origenes + destinos))
            pos = {g: i for i, g in enumerate(indices)}
            url = (f"{base}/table/v1/{perfil}/{_coords([puntos[i] for i in indices])}"
                   f"?annotations=duration,distance"
                   f"&sources={';'.join(str(pos[i]) for i in origenes)}"
                   f"&destinations={';'.join(str(pos[i]) for i in destinos)}")
            return origenes, destinos, self._get(url)

        with ThreadPoolExecutor(min(self.paralelo, len(tareas))) as ex:
            for origenes, destinos, r in ex.map(lambda t: pedir(*t), tareas):
                durs, dists = r.get("durations"), r.get("distances")
                if durs is None or dists is None:
                    raise ErrorCartografia("OSRM no devolvió duraciones y distancias (¿annotations no soportado?)")
                for fi, i in enumerate(origenes):
                    snap[i] = float(r["sources"][fi].get("distance", 0.0))
                    for cj, j in enumerate(destinos):
                        if i == j:
                            continue
                        d, s = durs[fi][cj], dists[fi][cj]
                        tiempo[i][j] = INALCANZABLE if d is None else int(math.ceil(d))
                        dist[i][j] = INALCANZABLE if s is None else int(round(s))
        res = Matrices(dist, tiempo, snap, self.nombre)
        with self._lock:
            self._cache[clave] = res
            while len(self._cache) > self._tam_cache:
                self._cache.popitem(last=False)
        return res

    # ------------------------------------------------------------------ /route
    def geometria(self, puntos: Sequence[Ubicacion], perfil: str) -> list[list[float]]:
        base = self._url(perfil)
        salida: list[list[float]] = []
        paso = self.max_ruta - 1  # tramos solapados en un punto para que la línea sea continua
        for ini in range(0, max(1, len(puntos) - 1), paso):
            tramo = puntos[ini:ini + self.max_ruta]
            if len(tramo) < 2:
                break
            r = self._get(f"{base}/route/v1/{perfil}/{_coords(tramo)}?overview=full&geometries=geojson&steps=false")
            coords = r["routes"][0]["geometry"]["coordinates"]
            salida.extend(coords[1:] if salida else coords)
        return salida
