"""Conexión a la base de datos y contexto de empresa por transacción.

En PostgreSQL cada transacción fija `app.empresa_id` (SET LOCAL vía set_config): las políticas de Row-Level
Security sólo dejan ver/escribir filas de esa empresa. Si un repositorio olvidara un WHERE empresa_id, la base
igual aísla; y sin empresa fijada no se ve nada (falla cerrada). Los procesos internos que operan sobre todas
las empresas (cola de trabajos) usan `sistema=True`.

La aplicación debe conectarse con un rol SIN privilegio de superusuario (los superusuarios ignoran RLS).
SQLite queda soportado para desarrollo de un solo nodo (sin RLS: aísla el filtro de los repositorios).
"""
from __future__ import annotations

from contextlib import contextmanager
from typing import Iterator, Optional

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Connection, Engine


class BaseDatos:
    def __init__(self, url: str, pool_size: int = 10):
        self.url = url
        if url.startswith("sqlite"):
            self.engine: Engine = create_engine(url, connect_args={"check_same_thread": False, "timeout": 30})

            @event.listens_for(self.engine, "connect")
            def _pragmas(dbapi_con, _):
                cur = dbapi_con.cursor()
                cur.execute("PRAGMA foreign_keys=ON")
                cur.execute("PRAGMA journal_mode=WAL")
                cur.close()
        else:
            self.engine = create_engine(url, pool_pre_ping=True, pool_size=pool_size, max_overflow=pool_size)
        self.es_postgres = self.engine.dialect.name == "postgresql"

    @contextmanager
    def tx(self, empresa_id: Optional[str] = None, sistema: bool = False) -> Iterator[Connection]:
        with self.engine.begin() as con:
            if self.es_postgres:
                if empresa_id is not None:
                    con.execute(text("SELECT set_config('app.empresa_id', :e, true)"), {"e": empresa_id})
                if sistema:
                    con.execute(text("SELECT set_config('app.rol', 'sistema', true)"))
            yield con

    def ping(self) -> bool:
        with self.engine.connect() as con:
            return con.execute(text("SELECT 1")).scalar() == 1

    def cerrar(self) -> None:
        self.engine.dispose()
