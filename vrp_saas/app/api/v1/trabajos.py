"""Endpoints de optimización asíncrona.

Aislamiento multi-tenant: todas las operaciones exigen `X-Empresa-Id`. Un trabajo de otra empresa responde 404
(no 403) para no revelar su existencia. En la Fase 4 este header lo reemplaza la identidad del token.
"""
from typing import Optional

from fastapi import APIRouter, Header, HTTPException, Query, Request, Response, status
from fastapi.responses import HTMLResponse

from app.cdm import EstadoTrabajo, ResultadoOptimizacion, Trabajo
from app.mapa import resultado_a_geojson, resultado_a_html
from app.trabajos import GestorTrabajos, SolicitudTrabajo

router = APIRouter(prefix="/api/v1/trabajos", tags=["trabajos asíncronos"])


def _gestor(request: Request) -> GestorTrabajos:
    return request.app.state.gestor_trabajos


@router.post("", status_code=status.HTTP_202_ACCEPTED, response_model=Trabajo)
def crear_trabajo(cuerpo: SolicitudTrabajo, request: Request, response: Response,
                  x_empresa_id: str = Header(...)) -> Trabajo:
    """Encola la optimización y responde de inmediato con el `trabajo_id` (HTTP 202)."""
    if cuerpo.solicitud.empresa_id != x_empresa_id:
        raise HTTPException(403, "empresa_id de la solicitud no coincide con X-Empresa-Id")
    url_estado = str(request.url_for("estado_trabajo", trabajo_id="TID")).replace("TID", "{trabajo_id}")
    trabajo = _gestor(request).enviar(cuerpo.solicitud, cuerpo.webhook_url, url_estado)
    response.headers["Location"] = trabajo.url_estado
    return trabajo


@router.get("/{trabajo_id}", name="estado_trabajo", response_model=Trabajo)
def estado_trabajo(trabajo_id: str, request: Request, x_empresa_id: str = Header(...),
                   incluir_resultado: bool = Query(True)) -> Trabajo:
    t = _gestor(request).obtener(trabajo_id, x_empresa_id)
    if t is None:
        raise HTTPException(404, "Trabajo inexistente")
    return t if incluir_resultado else t.model_copy(update={"resultado": None})


@router.get("", response_model=list[Trabajo])
def listar_trabajos(request: Request, x_empresa_id: str = Header(...),
                    estado: Optional[EstadoTrabajo] = None) -> list[Trabajo]:
    return [t.model_copy(update={"resultado": None}) for t in _gestor(request).listar(x_empresa_id, estado)]


@router.delete("/{trabajo_id}", status_code=status.HTTP_204_NO_CONTENT)
def cancelar_trabajo(trabajo_id: str, request: Request, x_empresa_id: str = Header(...)) -> Response:
    r = _gestor(request).cancelar(trabajo_id, x_empresa_id)
    if r is None:
        raise HTTPException(404, "Trabajo inexistente")
    if r is False:
        raise HTTPException(409, "El trabajo ya está en proceso o finalizado y no puede cancelarse")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


def _resultado(request: Request, trabajo_id: str, empresa_id: Optional[str]) -> ResultadoOptimizacion:
    if not empresa_id:
        raise HTTPException(422, "Falta X-Empresa-Id (header) o empresa_id (query)")
    t = _gestor(request).obtener(trabajo_id, empresa_id)
    if t is None:
        raise HTTPException(404, "Trabajo inexistente")
    if t.estado != EstadoTrabajo.COMPLETADO or t.resultado is None:
        raise HTTPException(409, f"El trabajo está {t.estado.value}: el mapa estará disponible al completarse")
    return t.resultado


@router.get("/{trabajo_id}/geojson")
def geojson_trabajo(trabajo_id: str, request: Request, x_empresa_id: Optional[str] = Header(None),
                    empresa_id: Optional[str] = Query(None)) -> dict:
    return resultado_a_geojson(_resultado(request, trabajo_id, x_empresa_id or empresa_id))


@router.get("/{trabajo_id}/mapa", response_class=HTMLResponse)
def mapa_trabajo(trabajo_id: str, request: Request, x_empresa_id: Optional[str] = Header(None),
                 empresa_id: Optional[str] = Query(None)) -> HTMLResponse:
    """Abrible desde el navegador: acepta `?empresa_id=` porque un link no puede enviar headers.
    Fase 4: reemplazar por un token firmado de corta duración."""
    res = _resultado(request, trabajo_id, x_empresa_id or empresa_id)
    return HTMLResponse(resultado_a_html(res, f"Plan de ruteo · trabajo {trabajo_id[:8]}"))
