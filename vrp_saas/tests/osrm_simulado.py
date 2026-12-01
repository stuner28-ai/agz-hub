"""Servidor HTTP que imita la API v1 de OSRM (/table y /route) para tests sin red ni datos de OpenStreetMap.

Reproduce lo que el cliente debe manejar del OSRM real:
  * coordenadas "lon,lat;lon,lat", parámetros sources/destinations/annotations;
  * límite de tabla: sources x destinations > max_tabla² -> HTTP 400 {"code": "TooBig"};
  * límite de /route (max_ruta coordenadas) -> HTTP 400 {"code": "TooBig"};
  * pares sin ruta (islas) -> null; distancia de encastre por punto en sources[].distance;
  * asimetría (ir hacia el norte cuesta 5 % más), velocidad por perfil, fallos 503 transitorios.
"""
from __future__ import annotations

import json
import math
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit


def _hav(a, b) -> float:
    (lo1, la1), (lo2, la2) = a, b
    la1, lo1, la2, lo2 = map(math.radians, (la1, lo1, la2, lo2))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 2 * 6_371_000 * math.asin(math.sqrt(h))


def _clave(pt) -> tuple[float, float]:
    return round(pt[0], 4), round(pt[1], 4)


class OSRMSimulado:
    def __init__(self, max_tabla: int = 100, max_ruta: int = 500, velocidades_kmh: dict[str, float] | None = None):
        self.max_tabla = max_tabla
        self.max_ruta = max_ruta
        self.velocidades = velocidades_kmh or {}
        self.islas: set[tuple[float, float]] = set()       # (lon, lat) redondeados
        self.snaps: dict[tuple[float, float], float] = {}  # (lon, lat) -> metros
        self.fallos_restantes = 0
        self.consultas: dict[str, int] = {"table": 0, "route": 0}
        self._srv = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self.url = f"http://127.0.0.1:{self._srv.server_port}"

    # ---- modelo de "red vial" ----
    def distancia(self, a, b) -> float:
        return _hav(a, b) * 1.3 * (1.05 if b[1] > a[1] else 1.0)

    def duracion(self, a, b, perfil: str) -> float:
        return self.distancia(a, b) / (self.velocidades.get(perfil, 30) / 3.6)

    def sin_ruta(self, a, b) -> bool:
        return a != b and (_clave(a) in self.islas or _clave(b) in self.islas)

    # ---- servidor ----
    def __enter__(self):
        threading.Thread(target=self._srv.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *a):
        self._srv.shutdown()

    def _handler(self):
        sim = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _json(self, codigo: int, cuerpo: dict):
                datos = json.dumps(cuerpo).encode()
                self.send_response(codigo)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(datos)))
                self.end_headers()
                self.wfile.write(datos)

            def do_GET(self):
                u = urlsplit(self.path)  # urlparse cortaría en ";" (params RFC 1808)
                partes = u.path.strip("/").split("/")  # servicio, v1, perfil, coords
                if len(partes) != 4 or partes[1] != "v1" or partes[0] not in ("table", "route"):
                    return self._json(400, {"code": "InvalidUrl", "message": "URL inválida"})
                servicio, _, perfil, coords = partes
                sim.consultas[servicio] += 1
                if sim.fallos_restantes > 0:
                    sim.fallos_restantes -= 1
                    self.send_response(503)
                    self.end_headers()
                    return
                pts = [tuple(map(float, c.split(","))) for c in coords.split(";")]
                q = {k: v[0] for k, v in parse_qs(u.query).items()}
                if servicio == "table":
                    return self._table(pts, perfil, q)
                return self._route(pts, perfil, q)

            def _idx(self, valor, n):
                return list(range(n)) if valor in (None, "all") else [int(x) for x in valor.split(";")]

            def _table(self, pts, perfil, q):
                src, dst = self._idx(q.get("sources"), len(pts)), self._idx(q.get("destinations"), len(pts))
                if len(src) * len(dst) > sim.max_tabla ** 2:
                    return self._json(400, {"code": "TooBig", "message": "Too many table coordinates"})
                anot = q.get("annotations", "duration").split(",")
                wp = lambda i: {"location": list(pts[i]), "distance": sim.snaps.get(_clave(pts[i]), 3.0),
                                "name": "Calle simulada", "hint": ""}
                cuerpo = {"code": "Ok", "sources": [wp(i) for i in src], "destinations": [wp(j) for j in dst]}
                celda = lambda f, i, j: None if sim.sin_ruta(pts[i], pts[j]) else (0.0 if i == j else f(i, j))
                if "duration" in anot:
                    cuerpo["durations"] = [[celda(lambda a, b: round(sim.duracion(pts[a], pts[b], perfil), 1), i, j)
                                            for j in dst] for i in src]
                if "distance" in anot:
                    cuerpo["distances"] = [[celda(lambda a, b: round(sim.distancia(pts[a], pts[b]), 1), i, j)
                                            for j in dst] for i in src]
                self._json(200, cuerpo)

            def _route(self, pts, perfil, q):
                if len(pts) > sim.max_ruta:
                    return self._json(400, {"code": "TooBig", "message": "Too many trace coordinates"})
                if any(sim.sin_ruta(a, b) for a, b in zip(pts, pts[1:])):
                    return self._json(400, {"code": "NoRoute", "message": "Impossible route between points"})
                geo = [list(pts[0])]
                for a, b in zip(pts, pts[1:]):  # tramo "en L" como si siguiera la grilla de calles
                    codo = [a[0], b[1]]
                    geo += ([codo] if codo not in (list(a), list(b)) else []) + [list(b)]
                dist = sum(sim.distancia(a, b) for a, b in zip(pts, pts[1:]))
                self._json(200, {"code": "Ok", "routes": [{
                    "geometry": {"type": "LineString", "coordinates": geo}, "distance": dist,
                    "duration": dist / (sim.velocidades.get(perfil, 30) / 3.6)}],
                    "waypoints": [{"location": list(p)} for p in pts]})

        return H
