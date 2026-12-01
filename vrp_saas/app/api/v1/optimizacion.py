"""Endpoints REST v1.

Los endpoints son `def` (no `async def`): el solve es CPU-bound y FastAPI lo ejecuta en su threadpool
sin bloquear el event loop.
"""
from fastapi import APIRouter
from fastapi.responses import HTMLResponse

from app.cdm import ResultadoOptimizacion, ResultadoPreprocesamiento, SolicitudOptimizacion
from app.mapa import resultado_a_geojson, resultado_a_html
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


def _con_geometria(solicitud: SolicitudOptimizacion) -> SolicitudOptimizacion:
    cfg = solicitud.configuracion.model_copy(update={"incluir_geometria": True})
    return solicitud.model_copy(update={"configuracion": cfg})


@router.post("/mapa", response_class=HTMLResponse)
def mapa(solicitud: SolicitudOptimizacion) -> HTMLResponse:
    """Optimiza (con trazado por calle) y devuelve un mapa HTML autocontenido (Leaflet)."""
    res = _motor.optimizar(_con_geometria(solicitud))
    return HTMLResponse(resultado_a_html(res, f"Plan de ruteo · {solicitud.empresa_id}"))


@router.post("/geojson")
def geojson(solicitud: SolicitudOptimizacion) -> dict:
    """Optimiza (con trazado por calle) y devuelve el plan como GeoJSON FeatureCollection."""
    return resultado_a_geojson(_motor.optimizar(_con_geometria(solicitud)))
