"""Endpoints de optimización asíncrona.

La empresa sale de la credencial (API key) o, en modo desarrollo, de `X-Empresa-Id`. Un trabajo de otra empresa
responde 404 (no 403) para no revelar su existencia.

El mapa se puede abrir desde un navegador con un link firmado y temporal (POST /{id}/enlace-mapa).
"""
from datetime import timedelta
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

from app.cdm import EstadoTrabajo, ResultadoOptimizacion, Trabajo
from app.infra import validar_limites
from app.mapa import resultado_a_geojson, resultado_a_html
from app.seguridad import Contexto, Rol, requiere, verificar_empresa
from app.trabajos import GestorTrabajos, SolicitudTrabajo

router = APIRouter(prefix="/api/v1/trabajos", tags=["trabajos asíncronos"])


def _gestor(request: Request) -> GestorTrabajos:
    return request.app.state.gestor_trabajos


@router.post("", status_code=status.HTTP_202_ACCEPTED, response_model=Trabajo)
def crear_trabajo(cuerpo: SolicitudTrabajo, request: Request, response: Response,
                  ctx: Contexto = Depends(requiere(Rol.OPERADOR))) -> Trabajo:
    """Encola la optimización y responde de inmediato con el `trabajo_id` (HTTP 202)."""
    verificar_empresa(ctx, cuerpo.solicitud.empresa_id)
    validar_limites(getattr(request.app.state, "infra", None), cuerpo.solicitud, sincrono=False)
    url_estado = str(request.url_for("estado_trabajo", trabajo_id="TID")).replace("TID", "{trabajo_id}")
    trabajo = _gestor(request).enviar(cuerpo.solicitud, cuerpo.webhook_url, url_estado)
    response.headers["Location"] = trabajo.url_estado
    return trabajo


@router.get("/{trabajo_id}", name="estado_trabajo", response_model=Trabajo)
def estado_trabajo(trabajo_id: str, request: Request, incluir_resultado: bool = Query(True),
                   ctx: Contexto = Depends(requiere(Rol.LECTURA))) -> Trabajo:
    t = _gestor(request).obtener(trabajo_id, ctx.empresa_id)
    if t is None:
        raise HTTPException(404, "Trabajo inexistente")
    return t if incluir_resultado else t.model_copy(update={"resultado": None})


@router.get("", response_model=list[Trabajo])
def listar_trabajos(request: Request, estado: Optional[EstadoTrabajo] = None,
                    limite: int = Query(100, ge=1, le=500),
                    ctx: Contexto = Depends(requiere(Rol.LECTURA))) -> list[Trabajo]:
    return [t.model_copy(update={"resultado": None})
            for t in _gestor(request).listar(ctx.empresa_id, estado, limite)]


@router.delete("/{trabajo_id}", status_code=status.HTTP_204_NO_CONTENT)
def cancelar_trabajo(trabajo_id: str, request: Request,
                     ctx: Contexto = Depends(requiere(Rol.OPERADOR))) -> Response:
    r = _gestor(request).cancelar(trabajo_id, ctx.empresa_id)
    if r is None:
        raise HTTPException(404, "Trabajo inexistente")
    if r is False:
        raise HTTPException(409, "El trabajo ya está en proceso o finalizado y no puede cancelarse")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ------------------------------------------------------------------ mapa y GeoJSON
def _completado(request: Request, trabajo_id: str, empresa_id: str) -> ResultadoOptimizacion:
    t = _gestor(request).obtener(trabajo_id, empresa_id)
    if t is None:
        raise HTTPException(404, "Trabajo inexistente")
    if t.estado != EstadoTrabajo.COMPLETADO or t.resultado is None:
        raise HTTPException(409, f"El trabajo está {t.estado.value}: el mapa estará disponible al completarse")
    return t.resultado


def _empresa_para_mapa(request: Request, trabajo_id: str, token: Optional[str],
                       empresa_id: Optional[str]) -> str:
    """Credencial normal, o token firmado (link del navegador), o `?empresa_id=` sólo en modo desarrollo."""
    infra = getattr(request.app.state, "infra", None)
    if token:
        e = infra.enlaces.verificar(token, trabajo_id) if infra else None
        if e is None:
            raise HTTPException(403, "Link inválido o vencido")
        return e
    aut = getattr(request.app.state, "autenticador", None)
    ctx = aut.autenticar(request) if aut else None
    if ctx is not None:
        if not ctx.puede(Rol.LECTURA):
            raise HTTPException(403, "Se requiere rol 'lectura'")
        return ctx.empresa_id
    if empresa_id and (aut is None or aut.modo == "cabecera_dev"):
        return empresa_id
    if aut is not None and aut.modo == "api_key":
        raise HTTPException(401, "Credencial ausente o inválida", headers={"WWW-Authenticate": "Bearer"})
    raise HTTPException(422, "Falta X-Empresa-Id (header) o empresa_id (query)")


@router.get("/{trabajo_id}/geojson")
def geojson_trabajo(trabajo_id: str, request: Request, token: Optional[str] = Query(None),
                    empresa_id: Optional[str] = Query(None)) -> dict:
    e = _empresa_para_mapa(request, trabajo_id, token, empresa_id)
    return resultado_a_geojson(_completado(request, trabajo_id, e))


@router.get("/{trabajo_id}/mapa", response_class=HTMLResponse)
def mapa_trabajo(trabajo_id: str, request: Request, token: Optional[str] = Query(None),
                 empresa_id: Optional[str] = Query(None)) -> HTMLResponse:
    e = _empresa_para_mapa(request, trabajo_id, token, empresa_id)
    return HTMLResponse(resultado_a_html(_completado(request, trabajo_id, e),
                                         f"Plan de ruteo · trabajo {trabajo_id[:8]}"))


class EnlaceMapa(BaseModel):
    url: str
    expira: str


@router.post("/{trabajo_id}/enlace-mapa", response_model=EnlaceMapa)
def enlace_mapa(trabajo_id: str, request: Request, minutos: int = Query(60, ge=1, le=7 * 24 * 60),
                ctx: Contexto = Depends(requiere(Rol.LECTURA))) -> EnlaceMapa:
    """Link para abrir el mapa en un navegador o compartirlo, sin credenciales y con vencimiento."""
    _completado(request, trabajo_id, ctx.empresa_id)
    token, expira = request.app.state.infra.enlaces.firmar(trabajo_id, ctx.empresa_id, timedelta(minutes=minutos))
    url = str(request.url_for("mapa_trabajo", trabajo_id=trabajo_id).include_query_params(token=token))
    return EnlaceMapa(url=url, expira=expira.isoformat())
