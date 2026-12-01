"""Servidor que imita `/search?format=jsonv2` de Nominatim para tests sin red."""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from app.ingesta import normalizar


class NominatimSimulado:
    def __init__(self, direcciones: dict[str, tuple[float, float]]):
        # Se busca por "contiene" sobre la dirección normalizada (como un geocodificador tolerante).
        self.direcciones = {normalizar(k): v for k, v in direcciones.items()}
        self.consultas: list[dict] = []
        self.caido = False
        self._srv = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self.url = f"http://127.0.0.1:{self._srv.server_port}"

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

            def do_GET(self):
                u = urlsplit(self.path)
                q = {k: v[0] for k, v in parse_qs(u.query).items()}
                sim.consultas.append({**q, "_ua": self.headers.get("User-Agent")})
                if sim.caido:
                    self.send_response(503)
                    self.end_headers()
                    return
                n = normalizar(q.get("q", ""))
                res = [{"lat": str(lat), "lon": str(lon), "type": "house"}
                       for k, (lat, lon) in sim.direcciones.items() if k in n][:1]
                datos = json.dumps(res).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(datos)

        return H
