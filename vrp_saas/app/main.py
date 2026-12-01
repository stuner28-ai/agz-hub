import logging
import os
import threading
import time
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from app.api.v1.admin import router as router_admin
from app.api.v1.entregas import router as router_entregas
from app.api.v1.ingesta import router as router_ingesta
from app.api.v1.optimizacion import router as router_v1
from app.api.v1.trabajos import router as router_trabajos
from app.infra import construir_infra
from app.trabajos import GestorTrabajos

log_acceso = logging.getLogger("vrp.acceso")


@asynccontextmanager
async def ciclo_de_vida(app: FastAPI):
    infra = construir_infra()
    app.state.infra = infra
    app.state.autenticador = infra.autenticador
    app.state.almacen_config = infra.almacen
    app.state.servicios_ingesta = infra.servicios_ingesta  # None en modo local: se crean al primer uso
    app.state.gestor_trabajos = GestorTrabajos(cola=infra.cola)
    parar = threading.Event()
    if os.getenv("VRP_BANDEJA_DIR"):  # bandeja SFTP: se procesa en segundo plano
        threading.Thread(target=_vigilar_bandeja, args=(infra, parar), daemon=True, name="vrp-bandeja").start()
    try:
        yield
    finally:
        parar.set()
        app.state.gestor_trabajos.cerrar()
        infra.cerrar()


def _vigilar_bandeja(infra, parar: threading.Event) -> None:
    from app.ingesta import procesar_bandeja, servicios_desde_entorno

    intervalo = float(os.getenv("VRP_BANDEJA_INTERVALO_SEG", "30"))
    while not parar.is_set():
        try:
            for r in procesar_bandeja(os.environ["VRP_BANDEJA_DIR"],
                                      infra.servicios_ingesta or servicios_desde_entorno(), infra.almacen):
                logging.getLogger("vrp.bandeja").info("%s", r)
        except Exception:
            logging.getLogger("vrp.bandeja").exception("Fallo procesando la bandeja")
        parar.wait(intervalo)


app = FastAPI(
    title="Motor de Ruteo y Consolidación de Cargas",
    version="0.5.0",
    description=(
        "CVRP + VRPTW + Flota Heterogénea + Multi-viaje + Pausas (Google OR-Tools) sobre un Modelo Canónico "
        "multi-tenant. Use `/api/v1/trabajos` (asíncrono) para lotes grandes; `/api/v1/optimizar` es síncrono."
    ),
    lifespan=ciclo_de_vida,
)
app.include_router(router_v1)
app.include_router(router_trabajos)
app.include_router(router_ingesta)
app.include_router(router_admin)
app.include_router(router_entregas)


@app.middleware("http")
async def id_de_pedido(request: Request, call_next):
    """X-Request-ID (se respeta el del cliente si viene) + log de acceso con duración."""
    rid = request.headers.get("x-request-id") or uuid.uuid4().hex
    t0 = time.perf_counter()
    respuesta = await call_next(request)
    respuesta.headers["X-Request-ID"] = rid
    log_acceso.info("%s %s %s %.1fms rid=%s", request.method, request.url.path, respuesta.status_code,
                    (time.perf_counter() - t0) * 1000, rid)
    return respuesta


@app.get("/health", tags=["infra"])
def health() -> dict:
    """Liveness: el proceso responde."""
    return {"estado": "ok"}


@app.get("/health/listo", tags=["infra"])
def listo(request: Request):
    """Readiness: dependencias disponibles (base de datos). Para el balanceador / Kubernetes."""
    infra = getattr(request.app.state, "infra", None)
    detalle = {"modo": infra.modo if infra else "desconocido", "base_de_datos": None}
    if infra is not None and infra.db is not None:
        try:
            detalle["base_de_datos"] = infra.db.ping()
        except Exception as e:
            detalle["base_de_datos"] = False
            detalle["error"] = type(e).__name__
    ok = detalle["base_de_datos"] is not False
    return JSONResponse({"estado": "ok" if ok else "degradado", **detalle}, status_code=200 if ok else 503)


@app.get("/metrics", tags=["infra"], include_in_schema=False)
def metricas() -> Response:
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)
