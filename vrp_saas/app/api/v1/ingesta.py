"""Endpoints de ingesta (Fase 3). La empresa sale de la credencial; mapeos y operación son por empresa.

    POST /api/v1/ingesta/archivo          multipart: archivo + mapeo_id (o mapeo JSON inline) [+ fecha_operacion]
    POST /api/v1/ingesta/registros        JSON (API / webhooks): {mapeo_id | mapeo, registros, fecha_operacion}
    GET  /api/v1/ingesta/pedidos?fecha=   pedidos del día (todos los lotes), consolidados
    POST /api/v1/ingesta/optimizar?fecha= pedidos del día + operacion.json -> trabajo asíncrono (202)
    PUT  /api/v1/ingesta/geocodificacion  corrección manual de coordenadas de una dirección (por empresa)
    GET  /api/v1/ingesta/mapeos           mapeos configurados
"""
from __future__ import annotations

import os
from datetime import date
from typing import Any, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, Response, UploadFile, status
from pydantic import BaseModel, Field, HttpUrl, ValidationError

from app.cdm import Pedido, Trabajo
from app.ingesta import (
    AlmacenConfiguracion,
    ConfiguracionInexistente,
    FormatoFuente,
    MapeoEmpresa,
    ResultadoIngesta,
    ServiciosIngesta,
    pedidos_del_dia,
    procesar_lote,
    servicios_desde_entorno,
)
from app.infra import validar_limites
from app.ingesta.modelos import Consolidacion
from app.seguridad import Contexto, Rol, requiere

router = APIRouter(prefix="/api/v1/ingesta", tags=["ingesta"])


def _almacen(request: Request) -> AlmacenConfiguracion:
    return getattr(request.app.state, "almacen_config", None) or AlmacenConfiguracion()


def _servicios(request: Request) -> ServiciosIngesta:
    return getattr(request.app.state, "servicios_ingesta", None) or servicios_desde_entorno()


def _mapeo(request: Request, empresa_id: str, mapeo_id: Optional[str], mapeo: Optional[Any]) -> MapeoEmpresa:
    if (mapeo_id is None) == (mapeo is None):
        raise HTTPException(400, "Indicar exactamente uno: mapeo_id (configurado) o mapeo (inline)")
    if mapeo_id is not None:
        try:
            return _almacen(request).mapeo(empresa_id, mapeo_id)
        except ConfiguracionInexistente as e:
            raise HTTPException(404, str(e)) from e
    try:
        m = mapeo if isinstance(mapeo, MapeoEmpresa) else (
            MapeoEmpresa.model_validate_json(mapeo) if isinstance(mapeo, str) else MapeoEmpresa.model_validate(mapeo))
    except ValidationError as e:
        raise HTTPException(422, f"Mapeo inválido: {e.errors()[:3]}") from e
    if m.empresa_id != empresa_id:
        raise HTTPException(403, "El mapeo declara otra empresa")
    return m


@router.post("/archivo", response_model=ResultadoIngesta)
def ingestar_archivo(request: Request, archivo: UploadFile = File(...), mapeo_id: Optional[str] = Form(None),
                     mapeo: Optional[str] = Form(None), fecha_operacion: Optional[date] = Form(None),
                     ctx: Contexto = Depends(requiere(Rol.OPERADOR))) -> ResultadoIngesta:
    """Archivo .csv / .xlsx / .txt (ancho fijo) / .xml / .json. Filas con error -> cuarentena, el resto sigue."""
    m = _mapeo(request, ctx.empresa_id, mapeo_id, mapeo)
    limite = int(float(os.getenv("VRP_INGESTA_MAX_MB", "20")) * 1024 * 1024)
    contenido = archivo.file.read(limite + 1)
    if len(contenido) > limite:
        raise HTTPException(413, f"Archivo mayor a {limite // (1024 * 1024)} MB")
    return procesar_lote(contenido, m, ctx.empresa_id, fecha_operacion or date.today(), _servicios(request))


class SolicitudRegistros(BaseModel):
    mapeo_id: Optional[str] = None
    mapeo: Optional[MapeoEmpresa] = None
    fecha_operacion: Optional[date] = None
    registros: list[dict[str, Any]] | dict[str, Any] = Field(
        ..., description="Lista de registros, u objeto que la contiene bajo `lector.registro` del mapeo")


@router.post("/registros", response_model=ResultadoIngesta)
def ingestar_registros(cuerpo: SolicitudRegistros, request: Request,
                       ctx: Contexto = Depends(requiere(Rol.OPERADOR))) -> ResultadoIngesta:
    """Canal API / webhooks. El mapeo debe ser de formato json."""
    m = _mapeo(request, ctx.empresa_id, cuerpo.mapeo_id, cuerpo.mapeo)
    if m.formato != FormatoFuente.JSON:
        raise HTTPException(422, f"El mapeo '{m.id}' es de formato {m.formato.value}; este canal requiere json")
    return procesar_lote(cuerpo.registros, m, ctx.empresa_id, cuerpo.fecha_operacion or date.today(),
                         _servicios(request))


class PedidosDelDia(BaseModel):
    empresa_id: str
    fecha_operacion: date
    pedidos: list[Pedido]
    consolidaciones: list[Consolidacion]


def _consolidacion(request: Request, empresa_id: str):
    try:
        return _almacen(request).consolidacion(empresa_id)
    except ConfiguracionInexistente:
        return None


@router.get("/pedidos", response_model=PedidosDelDia)
def pedidos(request: Request, fecha: date = Query(default_factory=date.today),
            ctx: Contexto = Depends(requiere(Rol.LECTURA))) -> PedidosDelDia:
    p, c = pedidos_del_dia(ctx.empresa_id, fecha, _servicios(request), _consolidacion(request, ctx.empresa_id))
    return PedidosDelDia(empresa_id=ctx.empresa_id, fecha_operacion=fecha, pedidos=p, consolidaciones=c)


class OpcionesOptimizacion(BaseModel):
    webhook_url: Optional[HttpUrl] = None


@router.post("/optimizar", status_code=status.HTTP_202_ACCEPTED, response_model=Trabajo)
def optimizar_dia(request: Request, response: Response, cuerpo: Optional[OpcionesOptimizacion] = None,
                  fecha: date = Query(default_factory=date.today),
                  ctx: Contexto = Depends(requiere(Rol.OPERADOR))) -> Trabajo:
    """Toma todos los remitos aceptados de la fecha, los consolida y encola la optimización con la operación
    configurada de la empresa (flota, catálogo, zonas, reglas)."""
    almacen = _almacen(request)
    p, _ = pedidos_del_dia(ctx.empresa_id, fecha, _servicios(request), _consolidacion(request, ctx.empresa_id))
    if not p:
        raise HTTPException(409, f"No hay pedidos ingresados para {fecha.isoformat()}")
    try:
        solicitud = almacen.solicitud(ctx.empresa_id, fecha, p)
    except ConfiguracionInexistente as e:
        raise HTTPException(404, str(e)) from e
    except ValidationError as e:
        raise HTTPException(422, f"operacion.json inválido: {e.errors()[:3]}") from e
    validar_limites(getattr(request.app.state, "infra", None), solicitud, sincrono=False)
    url_estado = str(request.url_for("estado_trabajo", trabajo_id="TID")).replace("TID", "{trabajo_id}")
    t = request.app.state.gestor_trabajos.enviar(solicitud, cuerpo.webhook_url if cuerpo else None, url_estado)
    response.headers["Location"] = t.url_estado
    return t


class CorreccionGeocodigo(BaseModel):
    direccion: str = Field(..., min_length=3)
    lat: float = Field(..., ge=-90, le=90)
    lon: float = Field(..., ge=-180, le=180)


@router.put("/geocodificacion", status_code=status.HTTP_204_NO_CONTENT)
def corregir_geocodigo(cuerpo: CorreccionGeocodigo, request: Request,
                       ctx: Contexto = Depends(requiere(Rol.OPERADOR))) -> Response:
    """Fija las coordenadas de una dirección para esta empresa (prevalece sobre la caché y el proveedor)."""
    _servicios(request).geocodificacion.cache.corregir(ctx.empresa_id, cuerpo.direccion, cuerpo.lat, cuerpo.lon)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/mapeos")
def mapeos(request: Request, ctx: Contexto = Depends(requiere(Rol.LECTURA))) -> list[str]:
    try:
        return _almacen(request).mapeos(ctx.empresa_id)
    except ConfiguracionInexistente as e:
        raise HTTPException(404, str(e)) from e
