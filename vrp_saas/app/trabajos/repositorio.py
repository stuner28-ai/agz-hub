from __future__ import annotations

import threading
from datetime import datetime, timedelta, timezone
from typing import Optional, Protocol

from app.cdm import EstadoTrabajo, Trabajo


class RepositorioTrabajos(Protocol):
    def guardar(self, trabajo: Trabajo) -> None: ...
    def obtener(self, trabajo_id: str) -> Optional[Trabajo]: ...
    def actualizar(self, trabajo_id: str, **campos) -> Optional[Trabajo]: ...
    def marcar_iniciado(self, trabajo_id: str, iniciado: datetime) -> None: ...
    def listar(self, empresa_id: str, estado: Optional[EstadoTrabajo] = None) -> list[Trabajo]: ...


class RepositorioMemoria:
    """Thread-safe. Purga trabajos finalizados más viejos que `ttl`. Se pierde al reiniciar (Fase 4: DB)."""

    FINALES = {EstadoTrabajo.COMPLETADO, EstadoTrabajo.ERROR, EstadoTrabajo.CANCELADO}

    def __init__(self, ttl: timedelta = timedelta(hours=24)):
        self._datos: dict[str, Trabajo] = {}
        self._lock = threading.Lock()
        self._ttl = ttl

    def _purgar(self) -> None:
        limite = datetime.now(timezone.utc) - self._ttl
        for k in [k for k, t in self._datos.items()
                  if t.estado in self.FINALES and (t.finalizado or t.creado) < limite]:
            del self._datos[k]

    def guardar(self, trabajo: Trabajo) -> None:
        with self._lock:
            self._purgar()
            self._datos[trabajo.trabajo_id] = trabajo

    def obtener(self, trabajo_id: str) -> Optional[Trabajo]:
        with self._lock:
            return self._datos.get(trabajo_id)

    def actualizar(self, trabajo_id: str, **campos) -> Optional[Trabajo]:
        with self._lock:
            t = self._datos.get(trabajo_id)
            if t is None:
                return None
            t = t.model_copy(update=campos)
            self._datos[trabajo_id] = t
            return t

    def marcar_iniciado(self, trabajo_id: str, iniciado: datetime) -> None:
        """Atómico: el aviso de inicio puede llegar DESPUÉS del de fin; nunca retrocede un estado final."""
        with self._lock:
            t = self._datos.get(trabajo_id)
            if t is None:
                return
            campos = {"iniciado": t.iniciado or iniciado}
            if t.estado == EstadoTrabajo.PENDIENTE:
                campos["estado"] = EstadoTrabajo.EN_PROCESO
            self._datos[trabajo_id] = t.model_copy(update=campos)

    def listar(self, empresa_id: str, estado: Optional[EstadoTrabajo] = None) -> list[Trabajo]:
        with self._lock:
            self._purgar()
            return sorted((t for t in self._datos.values()
                           if t.empresa_id == empresa_id and (estado is None or t.estado == estado)),
                          key=lambda t: t.creado, reverse=True)
