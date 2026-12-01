import logging
import os
import threading
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.v1.ingesta import router as router_ingesta
from app.api.v1.optimizacion import router as router_v1
from app.api.v1.trabajos import router as router_trabajos
from app.trabajos import GestorTrabajos


@asynccontextmanager
async def ciclo_de_vida(app: FastAPI):
    app.state.gestor_trabajos = GestorTrabajos()
    parar = threading.Event()
    if os.getenv("VRP_BANDEJA_DIR"):  # bandeja SFTP: se procesa en segundo plano
        threading.Thread(target=_vigilar_bandeja, args=(parar,), daemon=True, name="vrp-bandeja").start()
    try:
        yield
    finally:
        parar.set()
        app.state.gestor_trabajos.cerrar()


def _vigilar_bandeja(parar: threading.Event) -> None:
    from app.ingesta import AlmacenConfiguracion, procesar_bandeja, servicios_desde_entorno

    intervalo = float(os.getenv("VRP_BANDEJA_INTERVALO_SEG", "30"))
    while not parar.is_set():
        try:
            for r in procesar_bandeja(os.environ["VRP_BANDEJA_DIR"], servicios_desde_entorno(),
                                      AlmacenConfiguracion()):
                logging.getLogger("vrp.bandeja").info("%s", r)
        except Exception:
            logging.getLogger("vrp.bandeja").exception("Fallo procesando la bandeja")
        parar.wait(intervalo)


app = FastAPI(
    title="Motor de Ruteo y Consolidación de Cargas",
    version="0.4.0",
    description=(
        "CVRP + VRPTW + Flota Heterogénea + Multi-viaje + Pausas (Google OR-Tools) sobre un Modelo Canónico "
        "multi-tenant. Use `/api/v1/trabajos` (asíncrono) para lotes grandes; `/api/v1/optimizar` es síncrono."
    ),
    lifespan=ciclo_de_vida,
)
app.include_router(router_v1)
app.include_router(router_trabajos)
app.include_router(router_ingesta)


@app.get("/health", tags=["infra"])
def health() -> dict:
    return {"estado": "ok"}
