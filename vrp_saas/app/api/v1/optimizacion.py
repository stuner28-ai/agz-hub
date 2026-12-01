"""Endpoints REST v1.

Los endpoints son `def` (no `async def`): el solve es CPU-bound y FastAPI lo ejecuta en su threadpool
sin bloquear el event loop.
"""
from typing import Optional

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse

from app.cdm import ResultadoOptimizacion, ResultadoPreprocesamiento, SolicitudOptimizacion
from app.infra import validar_limites
from app.mapa import resultado_a_geojson, resultado_a_html
from app.seguridad import Contexto, Rol, requiere, verificar_empresa
from app.solver import MotorRuteo

router = APIRouter(prefix="/api/v1", tags=["optimizacion"])
_motor = MotorRuteo()
_ctx = Depends(requiere(Rol.OPERADOR, opcional_en_dev=True))


def _validar(request: Request, ctx: Optional[Contexto], solicitud: SolicitudOptimizacion) -> None:
    verificar_empresa(ctx, solicitud.empresa_id)
    validar_limites(getattr(request.app.state, "infra", None), solicitud, sincrono=True)


@router.post("/optimizar", response_model=ResultadoOptimizacion)
def optimizar(solicitud: SolicitudOptimizacion, request: Request,
              ctx: Optional[Contexto] = _ctx) -> ResultadoOptimizacion:
    """Pre-procesa reglas/zonas y resuelve CVRP + VRPTW + flota heterogénea con OR-Tools."""
    _validar(request, ctx, solicitud)
    return _motor.optimizar(solicitud)


@router.post("/preprocesar", response_model=ResultadoPreprocesamiento)
def preprocesar(solicitud: SolicitudOptimizacion, request: Request,
                ctx: Optional[Contexto] = _ctx) -> ResultadoPreprocesamiento:
    """Dry-run: consumos, ventanas efectivas, vehículos elegibles y rechazos, sin ejecutar el solver."""
    _validar(request, ctx, solicitud)
    return _motor.diagnosticar(solicitud)


def _con_geometria(solicitud: SolicitudOptimizacion) -> SolicitudOptimizacion:
    cfg = solicitud.configuracion.model_copy(update={"incluir_geometria": True})
    return solicitud.model_copy(update={"configuracion": cfg})


@router.post("/mapa", response_class=HTMLResponse)
def mapa(solicitud: SolicitudOptimizacion, request: Request,
         ctx: Optional[Contexto] = _ctx) -> HTMLResponse:
    """Optimiza (con trazado por calle) y devuelve un mapa HTML autocontenido (Leaflet)."""
    _validar(request, ctx, solicitud)
    res = _motor.optimizar(_con_geometria(solicitud))
    return HTMLResponse(resultado_a_html(res, f"Plan de ruteo · {solicitud.empresa_id}"))


@router.post("/geojson")
def geojson(solicitud: SolicitudOptimizacion, request: Request,
            ctx: Optional[Contexto] = _ctx) -> dict:
    """Optimiza (con trazado por calle) y devuelve el plan como GeoJSON FeatureCollection."""
    _validar(request, ctx, solicitud)
    return resultado_a_geojson(_motor.optimizar(_con_geometria(solicitud)))
