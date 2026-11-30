from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.v1.optimizacion import router as router_v1
from app.api.v1.trabajos import router as router_trabajos
from app.trabajos import GestorTrabajos


@asynccontextmanager
async def ciclo_de_vida(app: FastAPI):
    app.state.gestor_trabajos = GestorTrabajos()
    try:
        yield
    finally:
        app.state.gestor_trabajos.cerrar()


app = FastAPI(
    title="Motor de Ruteo y Consolidación de Cargas",
    version="0.2.0",
    description=(
        "CVRP + VRPTW + Flota Heterogénea + Multi-viaje + Pausas (Google OR-Tools) sobre un Modelo Canónico "
        "multi-tenant. Use `/api/v1/trabajos` (asíncrono) para lotes grandes; `/api/v1/optimizar` es síncrono."
    ),
    lifespan=ciclo_de_vida,
)
app.include_router(router_v1)
app.include_router(router_trabajos)


@app.get("/health", tags=["infra"])
def health() -> dict:
    return {"estado": "ok"}
