"""Geocodificación con caché local.

Orden de resolución: corrección manual de la empresa > caché global > proveedor externo.
  * Caché global: dirección normalizada -> coordenadas. Una dirección es un dato público: compartirla entre
    empresas no expone información de ningún cliente y ahorra consultas.
  * Correcciones: por empresa (un planificador fija a mano dónde descarga su cliente: la entrada de servicio
    no es la puerta de la calle). Nunca se comparten.
  * Caché negativa: una dirección no encontrada no se vuelve a consultar durante `ttl_negativo`.
  * Proveedor: API compatible con Nominatim (`/search?format=jsonv2`). Respeta 1 consulta/seg por defecto y usa
    un User-Agent genérico (sin datos del usuario ni de la empresa).
Configuración del servidor: VRP_GEOCODER_URL (sin definir = sin proveedor externo), VRP_GEOCODER_INTERVALO_SEG.
"""
from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
import unicodedata
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional, Protocol


class ErrorGeocodificacion(Exception):
    """El proveedor no respondió (red, timeout, HTTP). Distinto de "no encontró la dirección"."""


def normalizar(direccion: str) -> str:
    s = unicodedata.normalize("NFKD", direccion).encode("ascii", "ignore").decode().lower()
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return " ".join(s.split())


@dataclass(frozen=True)
class Punto:
    lat: float
    lon: float
    fuente: str          # CORRECCION | CACHE | <nombre del proveedor>
    precision: str = ""  # tipo de resultado del proveedor (house, street, city...)


class Geocodificador(Protocol):
    nombre: str

    def buscar(self, direccion: str, pais: Optional[str]) -> Optional[tuple[float, float, str]]: ...


class GeocodificadorNominatim:
    nombre = "NOMINATIM"

    def __init__(self, url_base: str, intervalo_seg: float = 1.0, timeout_seg: float = 15):
        self.url = url_base.rstrip("/")
        self.intervalo = intervalo_seg
        self.timeout = timeout_seg
        self._ultimo = 0.0
        self._lock = threading.Lock()

    def buscar(self, direccion: str, pais: Optional[str]) -> Optional[tuple[float, float, str]]:
        q = {"q": direccion, "format": "jsonv2", "limit": "1", "addressdetails": "0"}
        if pais:
            q["countrycodes"] = pais
        req = urllib.request.Request(f"{self.url}/search?{urllib.parse.urlencode(q)}",
                                     headers={"User-Agent": "vrp-saas-geocoder/1.0"})
        with self._lock:  # límite de tasa global del proceso
            espera = self._ultimo + self.intervalo - time.monotonic()
            if espera > 0:
                time.sleep(espera)
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as r:
                    datos = json.loads(r.read())
            except Exception as e:
                raise ErrorGeocodificacion(f"Geocodificador no disponible: {e}") from e
            finally:
                self._ultimo = time.monotonic()
        if not datos:
            return None
        d = datos[0]
        return float(d["lat"]), float(d["lon"]), str(d.get("type") or d.get("addresstype") or "")


class CacheGeocodificacion:
    def __init__(self, ruta_db: str | Path, ttl_negativo: timedelta = timedelta(days=7)):
        self.ruta = str(ruta_db)
        if self.ruta != ":memory:":
            Path(self.ruta).parent.mkdir(parents=True, exist_ok=True)
        self.ttl_negativo = ttl_negativo
        self._lock = threading.Lock()
        self._con = sqlite3.connect(self.ruta, check_same_thread=False)
        self._con.executescript("""
            CREATE TABLE IF NOT EXISTS geocache (
                clave TEXT PRIMARY KEY, direccion TEXT, lat REAL, lon REAL, fuente TEXT, precision TEXT,
                actualizado TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS correcciones (
                empresa_id TEXT NOT NULL, clave TEXT NOT NULL, direccion TEXT, lat REAL NOT NULL, lon REAL NOT NULL,
                actualizado TEXT NOT NULL, PRIMARY KEY (empresa_id, clave));
        """)

    @staticmethod
    def _ahora() -> datetime:
        return datetime.now(timezone.utc)

    def correccion(self, empresa_id: str, clave: str) -> Optional[Punto]:
        with self._lock:
            r = self._con.execute("SELECT lat, lon FROM correcciones WHERE empresa_id=? AND clave=?",
                                  (empresa_id, clave)).fetchone()
        return Punto(r[0], r[1], "CORRECCION", "manual") if r else None

    def obtener(self, clave: str) -> tuple[bool, Optional[Punto]]:
        """-> (hay entrada vigente, punto). (True, None) = caché negativa vigente."""
        with self._lock:
            r = self._con.execute("SELECT lat, lon, precision, actualizado FROM geocache WHERE clave=?",
                                  (clave,)).fetchone()
        if not r:
            return False, None
        if r[0] is None:
            vigente = datetime.fromisoformat(r[3]) > self._ahora() - self.ttl_negativo
            return vigente, None
        return True, Punto(r[0], r[1], "CACHE", r[2] or "")

    def guardar(self, clave: str, direccion: str, res: Optional[tuple[float, float, str]], fuente: str) -> None:
        lat, lon, prec = res if res else (None, None, None)
        with self._lock, self._con:
            self._con.execute("INSERT OR REPLACE INTO geocache VALUES (?,?,?,?,?,?,?)",
                              (clave, direccion, lat, lon, fuente, prec, self._ahora().isoformat()))

    def corregir(self, empresa_id: str, direccion: str, lat: float, lon: float) -> None:
        with self._lock, self._con:
            self._con.execute("INSERT OR REPLACE INTO correcciones VALUES (?,?,?,?,?,?)",
                              (empresa_id, normalizar(direccion), direccion, lat, lon, self._ahora().isoformat()))


class ServicioGeocodificacion:
    def __init__(self, cache: CacheGeocodificacion, proveedor: Optional[Geocodificador]):
        self.cache = cache
        self.proveedor = proveedor

    def resolver(self, empresa_id: str, direccion: str, pais: Optional[str]) -> tuple[Optional[Punto], str]:
        """-> (punto, motivo si no hay punto). Lanza ErrorGeocodificacion si el proveedor falla."""
        clave = normalizar(direccion)
        if not clave:
            return None, "Dirección vacía"
        p = self.cache.correccion(empresa_id, clave)
        if p:
            return p, ""
        hay, p = self.cache.obtener(clave)
        if hay:
            return p, "" if p else "La dirección no fue encontrada (resultado en caché)"
        if self.proveedor is None:
            return None, "Sin coordenadas y sin geocodificador configurado (VRP_GEOCODER_URL)"
        res = self.proveedor.buscar(direccion, pais)
        self.cache.guardar(clave, direccion, res, self.proveedor.nombre)
        if res is None:
            return None, "El geocodificador no encontró la dirección"
        return Punto(res[0], res[1], self.proveedor.nombre, res[2]), ""
