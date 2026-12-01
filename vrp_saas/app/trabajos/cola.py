"""Cola de trabajos: contrato común + implementación en memoria (un solo proceso, sin base de datos).

La implementación distribuida (PostgreSQL, SELECT ... FOR UPDATE SKIP LOCKED) está en app/persistencia/repos.py.

Ciclo de vida: PENDIENTE -(reclamar)-> EN_PROCESO -(completar|fallar)-> COMPLETADO | ERROR
               PENDIENTE -(cancelar)-> CANCELADO
               EN_PROCESO con lease vencido -(recuperar_vencidos)-> PENDIENTE (o ERROR si agotó intentos)
"""
from __future__ import annotations

import threading
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional, Protocol

from app.cdm import EstadoTrabajo, ResultadoOptimizacion, Trabajo

FINALES = {EstadoTrabajo.COMPLETADO, EstadoTrabajo.ERROR, EstadoTrabajo.CANCELADO}


def ahora() -> datetime:
    return datetime.now(timezone.utc)


class ColaTrabajos(Protocol):
    def encolar(self, trabajo: Trabajo, solicitud_json: str) -> None: ...
    def reclamar(self, instancia: str, lease_seg: float) -> Optional[tuple[str, str]]: ...
    def renovar(self, ids: list[str], instancia: str, lease_seg: float) -> None: ...
    def completar(self, trabajo_id: str, instancia: str, resultado_json: str) -> Optional[Trabajo]: ...
    def fallar(self, trabajo_id: str, instancia: str, error: str) -> Optional[Trabajo]: ...
    def cancelar(self, trabajo_id: str, empresa_id: str) -> Optional[bool]: ...
    def obtener(self, trabajo_id: str, empresa_id: str) -> Optional[Trabajo]: ...
    def listar(self, empresa_id: str, estado: Optional[EstadoTrabajo] = None, limite: int = 100) -> list[Trabajo]: ...
    def marcar_webhook(self, trabajo_id: str, entregado: bool) -> None: ...
    def recuperar_vencidos(self, max_intentos: int) -> list[str]: ...


class ColaMemoria:
    """Thread-safe. `limite_por_empresa(empresa_id) -> int | None` acota trabajos EN_PROCESO por empresa."""

    def __init__(self, ttl: timedelta = timedelta(hours=24),
                 limite_por_empresa: Optional[Callable[[str], Optional[int]]] = None):
        self._datos: dict[str, Trabajo] = {}
        self._pendientes: OrderedDict[str, str] = OrderedDict()
        self._meta: dict[str, dict] = {}  # instancia, lease_hasta, intentos
        self._lock = threading.Lock()
        self._ttl = ttl
        self._limite = limite_por_empresa

    def _purgar(self) -> None:
        limite = ahora() - self._ttl
        for k in [k for k, t in self._datos.items() if t.estado in FINALES and (t.finalizado or t.creado) < limite]:
            del self._datos[k]
            self._meta.pop(k, None)

    def encolar(self, trabajo: Trabajo, solicitud_json: str) -> None:
        with self._lock:
            self._purgar()
            self._datos[trabajo.trabajo_id] = trabajo
            self._pendientes[trabajo.trabajo_id] = solicitud_json
            self._meta[trabajo.trabajo_id] = {"intentos": 0}

    def _en_proceso(self, empresa_id: str) -> int:
        return sum(1 for t in self._datos.values() if t.empresa_id == empresa_id and t.estado == EstadoTrabajo.EN_PROCESO)

    def reclamar(self, instancia: str, lease_seg: float) -> Optional[tuple[str, str]]:
        with self._lock:
            for tid, sol in self._pendientes.items():
                t = self._datos[tid]
                lim = self._limite(t.empresa_id) if self._limite else None
                if lim is not None and self._en_proceso(t.empresa_id) >= lim:
                    continue  # equidad: una empresa no acapara los workers
                del self._pendientes[tid]
                self._datos[tid] = t.model_copy(update={"estado": EstadoTrabajo.EN_PROCESO, "iniciado": ahora()})
                m = self._meta[tid]
                m.update(instancia=instancia, lease_hasta=ahora() + timedelta(seconds=lease_seg), solicitud=sol,
                         intentos=m["intentos"] + 1)
                return tid, sol
        return None

    def renovar(self, ids: list[str], instancia: str, lease_seg: float) -> None:
        with self._lock:
            for tid in ids:
                m = self._meta.get(tid)
                if m and m.get("instancia") == instancia:
                    m["lease_hasta"] = ahora() + timedelta(seconds=lease_seg)

    def _finalizar(self, tid: str, instancia: str, **campos) -> Optional[Trabajo]:
        with self._lock:
            t, m = self._datos.get(tid), self._meta.get(tid, {})
            if t is None or t.estado != EstadoTrabajo.EN_PROCESO or m.get("instancia") != instancia:
                return None  # el lease venció y otra instancia lo retomó: este resultado se descarta
            t = t.model_copy(update={"finalizado": ahora(), **campos})
            self._datos[tid] = t
            return t

    def completar(self, trabajo_id: str, instancia: str, resultado_json: str) -> Optional[Trabajo]:
        return self._finalizar(trabajo_id, instancia, estado=EstadoTrabajo.COMPLETADO,
                               resultado=ResultadoOptimizacion.model_validate_json(resultado_json))

    def fallar(self, trabajo_id: str, instancia: str, error: str) -> Optional[Trabajo]:
        return self._finalizar(trabajo_id, instancia, estado=EstadoTrabajo.ERROR, error=error)

    def cancelar(self, trabajo_id: str, empresa_id: str) -> Optional[bool]:
        with self._lock:
            t = self._datos.get(trabajo_id)
            if t is None or t.empresa_id != empresa_id:
                return None
            if self._pendientes.pop(trabajo_id, None) is None:
                return False
            self._datos[trabajo_id] = t.model_copy(update={"estado": EstadoTrabajo.CANCELADO, "finalizado": ahora()})
            return True

    def obtener(self, trabajo_id: str, empresa_id: str) -> Optional[Trabajo]:
        with self._lock:
            t = self._datos.get(trabajo_id)
        return t if t and t.empresa_id == empresa_id else None  # aislamiento por tenant

    def listar(self, empresa_id: str, estado: Optional[EstadoTrabajo] = None, limite: int = 100) -> list[Trabajo]:
        with self._lock:
            self._purgar()
            ts = [t for t in self._datos.values()
                  if t.empresa_id == empresa_id and (estado is None or t.estado == estado)]
        return sorted(ts, key=lambda t: t.creado, reverse=True)[:limite]

    def marcar_webhook(self, trabajo_id: str, entregado: bool) -> None:
        with self._lock:
            t = self._datos.get(trabajo_id)
            if t:
                self._datos[trabajo_id] = t.model_copy(update={"webhook_entregado": entregado})

    def recuperar_vencidos(self, max_intentos: int) -> list[str]:
        recuperados = []
        with self._lock:
            for tid, t in list(self._datos.items()):
                m = self._meta.get(tid, {})
                if t.estado != EstadoTrabajo.EN_PROCESO or m.get("lease_hasta") is None or m["lease_hasta"] > ahora():
                    continue
                if m["intentos"] >= max_intentos:
                    self._datos[tid] = t.model_copy(update={
                        "estado": EstadoTrabajo.ERROR, "finalizado": ahora(),
                        "error": f"Se perdió el proceso que lo ejecutaba ({m['intentos']} intentos)"})
                else:
                    self._datos[tid] = t.model_copy(update={"estado": EstadoTrabajo.PENDIENTE, "iniciado": None})
                    self._pendientes[tid] = m["solicitud"]
                    self._pendientes.move_to_end(tid, last=False)  # conserva su turno
                    m.update(instancia=None, lease_hasta=None)
                recuperados.append(tid)
        return recuperados
