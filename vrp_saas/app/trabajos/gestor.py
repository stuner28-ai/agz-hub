"""Ejecución de trabajos: cola (memoria o base de datos) + pool de procesos local por instancia.

Cada instancia de la API corre un despachador que RECLAMA trabajos de la cola sólo cuando tiene un worker libre.
Con la cola en PostgreSQL, varias instancias comparten la cola (escalado horizontal):
  * un trabajo creado en la instancia A puede ejecutarse en B; el estado se lee desde cualquiera;
  * cada trabajo en ejecución tiene un lease que el latido renueva; si la instancia muere, el lease vence y otra
    instancia lo retoma (hasta `max_intentos`); el resultado de una instancia que perdió el lease se descarta.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import multiprocessing as mp
import os
import socket
import threading
import time
import urllib.request
import uuid
from concurrent.futures import Future, ProcessPoolExecutor
from datetime import datetime, timezone
from typing import Optional

from pydantic import BaseModel, Field, HttpUrl

from app import observabilidad as obs
from app.cdm import EstadoTrabajo, SolicitudOptimizacion, Trabajo

from .cola import ColaMemoria, ColaTrabajos

log = logging.getLogger(__name__)


class SolicitudTrabajo(BaseModel):
    solicitud: SolicitudOptimizacion
    webhook_url: Optional[HttpUrl] = Field(
        None, description="Se notifica por POST al finalizar (COMPLETADO o ERROR). Sólo http/https."
    )


def _ejecutar(solicitud_json: str) -> str:
    """Corre en un proceso del pool. Entrada/salida en JSON para no depender del pickling de Pydantic."""
    from app.solver import MotorRuteo  # import diferido: el proceso padre no necesita cargar OR-Tools

    sol = SolicitudOptimizacion.model_validate_json(solicitud_json)
    return MotorRuteo().optimizar(sol).model_dump_json()


class GestorTrabajos:
    def __init__(self, workers: Optional[int] = None, cola: Optional[ColaTrabajos] = None,
                 webhook_secreto: Optional[str] = None, webhook_reintentos: int = 3,
                 lease_seg: float = 60.0, sondeo_seg: Optional[float] = None, max_intentos: int = 2,
                 instancia: Optional[str] = None):
        self.workers = workers or int(os.getenv("VRP_WORKERS", max(1, (os.cpu_count() or 2) // 2)))
        self.cola: ColaTrabajos = cola or ColaMemoria()
        self.secreto = webhook_secreto if webhook_secreto is not None else os.getenv("VRP_WEBHOOK_SECRETO")
        self.reintentos = webhook_reintentos
        self.lease_seg = lease_seg
        self.sondeo_seg = sondeo_seg if sondeo_seg is not None else float(os.getenv("VRP_COLA_SONDEO_SEG", "1"))
        self.max_intentos = max_intentos
        self.instancia = instancia or f"{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:6]}"
        ctx = mp.get_context("spawn")  # sin fork: el proceso API tiene hilos (uvicorn/threadpool)
        self._pool = ProcessPoolExecutor(self.workers, mp_context=ctx)
        self._cond = threading.Condition()
        self._libres = self.workers
        self._corriendo: set[str] = set()
        self._activo = True
        for objetivo, nombre in ((self._despachar, "vrp-despacho"), (self._latir, "vrp-latido")):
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
        self.cola.encolar(trabajo, solicitud.model_dump_json())
        with self._cond:
            self._cond.notify_all()
        return trabajo

    def obtener(self, trabajo_id: str, empresa_id: str) -> Optional[Trabajo]:
        return self.cola.obtener(trabajo_id, empresa_id)

    def listar(self, empresa_id: str, estado: Optional[EstadoTrabajo] = None, limite: int = 100) -> list[Trabajo]:
        return self.cola.listar(empresa_id, estado, limite)

    def cancelar(self, trabajo_id: str, empresa_id: str) -> Optional[bool]:
        """None = no existe; False = ya empezó (OR-Tools no admite interrupción segura); True = cancelado."""
        r = self.cola.cancelar(trabajo_id, empresa_id)
        if r:
            obs.TRABAJOS.labels("CANCELADO").inc()
        return r

    def cerrar(self) -> None:
        with self._cond:
            self._activo = False
            self._cond.notify_all()
        self._pool.shutdown(wait=False, cancel_futures=True)

    # ---- internos ----
    def _despachar(self) -> None:
        while True:
            with self._cond:
                self._cond.wait_for(lambda: not self._activo or self._libres > 0)
                if not self._activo:
                    return
            try:
                reclamado = self.cola.reclamar(self.instancia, self.lease_seg)
            except Exception:
                log.exception("No se pudo reclamar de la cola")
                reclamado = None
            if reclamado is None:
                with self._cond:
                    self._cond.wait(self.sondeo_seg)  # se despierta antes si se encola algo localmente
                continue
            tid, datos = reclamado
            with self._cond:
                self._libres -= 1
                self._corriendo.add(tid)
            obs.EN_PROCESO.inc()
            fut = self._pool.submit(_ejecutar, datos)
            fut.add_done_callback(lambda f, tid=tid, t0=time.monotonic(): self._al_finalizar(tid, f, t0))

    def _latir(self) -> None:
        """Renueva los leases propios y retoma trabajos de instancias caídas."""
        while self._activo:
            with self._cond:
                corriendo = list(self._corriendo)
            try:
                if corriendo:
                    self.cola.renovar(corriendo, self.instancia, self.lease_seg)
                recuperados = self.cola.recuperar_vencidos(self.max_intentos)
                if recuperados:
                    obs.RECUPERADOS.inc(len(recuperados))
                    log.warning("Trabajos retomados por lease vencido: %s", recuperados)
                    with self._cond:
                        self._cond.notify_all()
            except Exception:
                log.exception("Fallo en el latido de la cola")
            time.sleep(max(0.2, self.lease_seg / 3))

    def _al_finalizar(self, tid: str, fut: Future, t0: float) -> None:
        with self._cond:
            self._libres += 1
            self._corriendo.discard(tid)
            self._cond.notify_all()
        obs.EN_PROCESO.dec()
        exc = fut.exception() if not fut.cancelled() else RuntimeError("cancelado al cerrar la instancia")
        try:
            if exc is not None:
                log.error("Trabajo %s falló: %r", tid, exc)
                t = self.cola.fallar(tid, self.instancia, repr(exc))
            else:
                t = self.cola.completar(tid, self.instancia, fut.result())
        except Exception:
            log.exception("No se pudo registrar el fin del trabajo %s", tid)
            return
        if t is None:
            log.warning("Trabajo %s: el lease se perdió; otra instancia lo retomó y este resultado se descarta", tid)
            return
        obs.TRABAJOS.labels(t.estado.value).inc()
        obs.DURACION_SOLVE.observe(time.monotonic() - t0)
        if t.resultado:
            for r in t.resultado.rechazados:
                obs.PEDIDOS_RECHAZADOS.labels(r.codigo.value).inc()
        if t.webhook_url:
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
        self.cola.marcar_webhook(t.trabajo_id, entregado)
