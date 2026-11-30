"""Endpoints REST v1.

Los endpoints son `def` (no `async def`): el solve es CPU-bound y FastAPI lo ejecuta en su threadpool
sin bloquear el event loop.
"""
from fastapi import APIRouter

from app.cdm import ResultadoOptimizacion, ResultadoPreprocesamiento, SolicitudOptimizacion
from app.solver import MotorRuteo

router = APIRouter(prefix="/api/v1", tags=["optimizacion"])
_motor = MotorRuteo()


@router.post("/optimizar", response_model=ResultadoOptimizacion)
def optimizar(solicitud: SolicitudOptimizacion) -> ResultadoOptimizacion:
    """Pre-procesa reglas/zonas y resuelve CVRP + VRPTW + flota heterogénea con OR-Tools."""
    return _motor.optimizar(solicitud)


@router.post("/preprocesar", response_model=ResultadoPreprocesamiento)
def preprocesar(solicitud: SolicitudOptimizacion) -> ResultadoPreprocesamiento:
    """Dry-run: consumos, ventanas efectivas, vehículos elegibles y rechazos, sin ejecutar el solver."""
    return _motor.diagnosticar(solicitud)
