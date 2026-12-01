"""Idempotencia por clave externa + almacén de remitos aceptados por (empresa, fecha de operación).

  * Reenviar el mismo archivo no duplica pedidos (misma clave y mismo contenido = se omite).
  * Una versión distinta de un remito ya ingresado se trata según la política del mapeo.
  * `remitos_del_dia` devuelve todo lo aceptado para la fecha, sin importar en cuántos lotes llegó: es lo que se
    consolida y optimiza.
SQLite en la Fase 3; la Fase 4 lo reemplaza por PostgreSQL con la misma interfaz.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from datetime import date, datetime, timezone
from enum import Enum
from pathlib import Path

from app.cdm import Pedido


class Estado(str, Enum):
    NUEVO = "NUEVO"
    IGUAL = "IGUAL"
    DISTINTO = "DISTINTO"


def huella(pedido_dict: dict) -> str:
    return hashlib.sha256(json.dumps(pedido_dict, sort_keys=True, default=str).encode()).hexdigest()


class RegistroRemitos:
    def __init__(self, ruta_db: str | Path):
        self.ruta = str(ruta_db)
        if self.ruta != ":memory:":
            Path(self.ruta).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._con = sqlite3.connect(self.ruta, check_same_thread=False)
        self._con.executescript("""
            CREATE TABLE IF NOT EXISTS remitos (
                empresa_id TEXT NOT NULL, fecha TEXT NOT NULL, clave TEXT NOT NULL,
                huella TEXT NOT NULL, pedido TEXT NOT NULL, lote_id TEXT NOT NULL, actualizado TEXT NOT NULL,
                PRIMARY KEY (empresa_id, fecha, clave));
        """)

    def estado(self, empresa_id: str, fecha: date, clave: str, h: str) -> Estado:
        with self._lock:
            r = self._con.execute("SELECT huella FROM remitos WHERE empresa_id=? AND fecha=? AND clave=?",
                                  (empresa_id, fecha.isoformat(), clave)).fetchone()
        if r is None:
            return Estado.NUEVO
        return Estado.IGUAL if r[0] == h else Estado.DISTINTO

    def guardar(self, empresa_id: str, fecha: date, lote_id: str, items: list[tuple[str, str, Pedido]]) -> None:
        """items: (clave, huella del borrador, pedido CDM ya validado). Transaccional por lote."""
        ahora = datetime.now(timezone.utc).isoformat()
        with self._lock, self._con:
            self._con.executemany(
                "INSERT OR REPLACE INTO remitos VALUES (?,?,?,?,?,?,?)",
                [(empresa_id, fecha.isoformat(), c, h, p.model_dump_json(), lote_id, ahora) for c, h, p in items])

    def registrar_lote(self, res) -> None:
        """El resultado del lote se devuelve al cliente; en modo local no se archiva (en la base de datos, sí)."""

    def remitos_del_dia(self, empresa_id: str, fecha: date) -> list[Pedido]:
        with self._lock:
            filas = self._con.execute(
                "SELECT pedido FROM remitos WHERE empresa_id=? AND fecha=? ORDER BY actualizado, rowid",
                (empresa_id, fecha.isoformat())).fetchall()
        return [Pedido.model_validate_json(f[0]) for f in filas]
