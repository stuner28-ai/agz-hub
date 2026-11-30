from __future__ import annotations

import hashlib
import hmac
import json
import logging
import multiprocessing as mp
import os
import queue
import threading
import time
import urllib.request
import uuid
from collections import OrderedDict
from concurrent.futures import Future, ProcessPoolExecutor
from datetime import datetime, timezone
from typing import Optional

from pydantic import BaseModel, Field, HttpUrl

from app.cdm import EstadoTrabajo, ResultadoOptimizacion, SolicitudOptimizacion, Trabajo

from .repositorio import RepositorioMemoria, RepositorioTrabajos

log = logging.getLogger(__name__)


class SolicitudTrabajo(BaseModel):
    solicitud: SolicitudOptimizacion
    webhook_url: Optional[HttpUrl] = Field(
        None, description="Se notifica por POST al finalizar (COMPLETADO o ERROR). Sólo http/https."
    )


# ---------------------------------------------------------------------------- lado worker (otro proceso)
_cola_eventos: Optional[mp.Queue] = None


def _inicializar_worker(cola: mp.Queue) -> None:
    global _cola_eventos
    _cola_eventos = cola


def _ejecutar(trabajo_id: str, solicitud_json: str) -> str:
    """Corre en un proceso del pool. Entrada/salida en JSON para no depender del pickling de Pydantic."""
    if _cola_eventos is not None:
        _cola_eventos.put((trabajo_id, time.time()))
    from app.solver import MotorRuteo  # import diferido: el proceso padre no necesita cargar OR-Tools

    sol = SolicitudOptimizacion.model_validate_json(solicitud_json)
    return MotorRuteo().optimizar(sol).model_dump_json()


# ---------------------------------------------------------------------------- lado API
class GestorTrabajos:
    def __init__(self, workers: Optional[int] = None, repositorio: Optional[RepositorioTrabajos] = None,
                 webhook_secreto: Optional[str] = None, webhook_reintentos: int = 3):
        self.workers = workers or int(os.getenv("VRP_WORKERS", max(1, (os.cpu_count() or 2) // 2)))
        self.repo = repositorio or RepositorioMemoria()
        self.secreto = webhook_secreto if webhook_secreto is not None else os.getenv("VRP_WEBHOOK_SECRETO")
        self.reintentos = webhook_reintentos
        ctx = mp.get_context("spawn")  # sin fork: el proceso API tiene hilos (uvicorn/threadpool)
        self._cola = ctx.Queue()
        self._pool = ProcessPoolExecutor(self.workers, mp_context=ctx,
                                         initializer=_inicializar_worker, initargs=(self._cola,))
        # Cola propia: el ProcessPoolExecutor pre-asigna trabajos a su cola interna y éstos ya no se pueden
        # cancelar. Sólo se envía al pool cuando hay un worker libre => PENDIENTE siempre es cancelable.
        self._pendientes: OrderedDict[str, str] = OrderedDict()
        self._cond = threading.Condition()
        self._libres = self.workers
        self._activo = True
        for objetivo, nombre in ((self._escuchar_inicios, "vrp-inicios"), (self._despachar, "vrp-despacho")):
            threading.Thread(target=objetivo, daemon=True, name=nombre).start()

    # ---- API ----
    def enviar(self, solicitud: SolicitudOptimizacion, webhook_url: Optional[str], url_estado: str) -> Trabajo:
        tid = uuid.uuid4().hex
        trabajo = Trabajo(
            trabajo_id=tid, empresa_id=solicitud.empresa_id, estado=EstadoTrabajo.PENDIENTE,
            creado=datetime.now(timezone.utc), tiempo_limite_seg=solicitud.configuracion.tiempo_limite_seg,
            url_estado=url_estado.replace("{trabajo_id}", tid),
            webhook_url=str(webhook_url) if webhook_url else None,
        )
        self.repo.guardar(trabajo)
        with self._cond:
            self._pendientes[tid] = solicitud.model_dump_json()
            self._cond.notify_all()
        return trabajo

    def obtener(self, trabajo_id: str, empresa_id: str) -> Optional[Trabajo]:
        t = self.repo.obtener(trabajo_id)
        return t if t and t.empresa_id == empresa_id else None  # aislamiento por tenant

    def listar(self, empresa_id: str, estado: Optional[EstadoTrabajo] = None) -> list[Trabajo]:
        return self.repo.listar(empresa_id, estado)

    def cancelar(self, trabajo_id: str, empresa_id: str) -> Optional[bool]:
        """None = no existe; False = ya empezó (OR-Tools no admite interrupción segura); True = cancelado."""
        if self.obtener(trabajo_id, empresa_id) is None:
            return None
        with self._cond:
            if self._pendientes.pop(trabajo_id, None) is None:
                return False
        self.repo.actualizar(trabajo_id, estado=EstadoTrabajo.CANCELADO, finalizado=datetime.now(timezone.utc))
        return True

    def cerrar(self) -> None:
        with self._cond:
            self._activo = False
            self._cond.notify_all()
        self._pool.shutdown(wait=False, cancel_futures=True)

    # ---- internos ----
    def _despachar(self) -> None:
        while True:
            with self._cond:
                self._cond.wait_for(lambda: not self._activo or (self._libres > 0 and self._pendientes))
                if not self._activo:
                    return
                tid, datos = self._pendientes.popitem(last=False)
                self._libres -= 1
            fut = self._pool.submit(_ejecutar, tid, datos)
            fut.add_done_callback(lambda f, tid=tid: self._al_finalizar(tid, f))

    def _escuchar_inicios(self) -> None:
        while self._activo:
            try:
                tid, ts = self._cola.get(timeout=0.5)
            except queue.Empty:
                continue
            except (EOFError, OSError):
                return
            self.repo.marcar_iniciado(tid, datetime.fromtimestamp(ts, timezone.utc))

    def _al_finalizar(self, tid: str, fut: Future) -> None:
        with self._cond:
            self._libres += 1
            self._cond.notify_all()
        ahora = datetime.now(timezone.utc)
        if fut.cancelled():
            self.repo.actualizar(tid, estado=EstadoTrabajo.CANCELADO, finalizado=ahora)
            return
        exc = fut.exception()
        if exc is not None:
            log.error("Trabajo %s falló: %r", tid, exc)
            t = self.repo.actualizar(tid, estado=EstadoTrabajo.ERROR, finalizado=ahora, error=repr(exc))
        else:
            t = self.repo.actualizar(tid, estado=EstadoTrabajo.COMPLETADO, finalizado=ahora,
                                     resultado=ResultadoOptimizacion.model_validate_json(fut.result()))
        if t and t.webhook_url:
            threading.Thread(target=self._notificar, args=(t,), daemon=True).start()

    def _notificar(self, t: Trabajo) -> None:
        """POST liviano (sin el resultado completo: el receptor lo pide por url_estado). Firma HMAC opcional."""
        cuerpo = {
            "trabajo_id": t.trabajo_id, "empresa_id": t.empresa_id, "estado": t.estado.value,
            "url_estado": t.url_estado, "error": t.error,
            "resumen": t.resultado.resumen.model_dump() if t.resultado else None,
        }
        datos = json.dumps(cuerpo).encode()
        headers = {"Content-Type": "application/json", "User-Agent": "vrp-saas-webhook/1"}
        if self.secreto:
            headers["X-VRP-Firma"] = "sha256=" + hmac.new(self.secreto.encode(), datos, hashlib.sha256).hexdigest()
        entregado = False
        for intento in range(self.reintentos):
            try:
                req = urllib.request.Request(t.webhook_url, data=datos, headers=headers, method="POST")
                with urllib.request.urlopen(req, timeout=10) as r:
                    entregado = 200 <= r.status < 300
                if entregado:
                    break
            except Exception as exc:
                log.warning("Webhook %s intento %d falló: %r", t.trabajo_id, intento + 1, exc)
            time.sleep(2 ** intento)
        self.repo.actualizar(t.trabajo_id, webhook_entregado=entregado)
