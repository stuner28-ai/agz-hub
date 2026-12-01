"""Administración por empresa (rol admin; requiere base de datos).

    GET/PUT /api/v1/config/operacion        flota, catálogo, zonas, reglas y configuración (versionada)
    GET/PUT /api/v1/config/mapeos/{id}      mapeos de ingesta (versionados)
    GET/POST /api/v1/admin/api-keys         claves de la empresa (la clave se muestra UNA vez al crearla)
    DELETE  /api/v1/admin/api-keys/{id}     revocación
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field, ValidationError

from app.cdm import SolicitudOptimizacion
from app.ingesta.configuracion import ConfiguracionInexistente
from app.ingesta.modelos import MapeoEmpresa
from app.seguridad import Contexto, Rol, requiere

router = APIRouter(prefix="/api/v1", tags=["administración"])
_admin = Depends(requiere(Rol.ADMIN))


def _infra(request: Request):
    infra = getattr(request.app.state, "infra", None)
    if infra is None or infra.db is None:
        raise HTTPException(501, "Requiere base de datos (VRP_DB_URL)")
    return infra


class Version(BaseModel):
    version: int


class ConfigVersionada(BaseModel):
    version: int
    contenido: dict[str, Any]


@router.get("/config/operacion", response_model=ConfigVersionada)
def ver_operacion(request: Request, ctx: Contexto = _admin) -> ConfigVersionada:
    almacen = _infra(request).almacen
    try:
        return ConfigVersionada(version=almacen.version(ctx.empresa_id, "operacion", "operacion"),
                                contenido=almacen.operacion(ctx.empresa_id))
    except ConfiguracionInexistente as e:
        raise HTTPException(404, str(e)) from e


@router.put("/config/operacion", response_model=Version)
def guardar_operacion(contenido: dict[str, Any], request: Request, ctx: Contexto = _admin) -> Version:
    """Se valida armando una solicitud de optimización vacía: si la flota o el catálogo están mal, 422."""
    op = {k: v for k, v in contenido.items() if k != "consolidacion"}
    try:
        SolicitudOptimizacion.model_validate({**op, "empresa_id": ctx.empresa_id, "pedidos": []})
        if "consolidacion" in contenido:
            from app.ingesta.modelos import ConsolidacionConfig
            ConsolidacionConfig.model_validate(contenido["consolidacion"])
    except ValidationError as e:
        raise HTTPException(422, f"Operación inválida: {e.errors()[:5]}") from e
    return Version(version=_infra(request).almacen.guardar_operacion(ctx.empresa_id, contenido, ctx.api_key_id))


@router.get("/config/mapeos/{mapeo_id}", response_model=ConfigVersionada)
def ver_mapeo(mapeo_id: str, request: Request, ctx: Contexto = _admin) -> ConfigVersionada:
    almacen = _infra(request).almacen
    try:
        m = almacen.mapeo(ctx.empresa_id, mapeo_id)
    except ConfiguracionInexistente as e:
        raise HTTPException(404, str(e)) from e
    return ConfigVersionada(version=almacen.version(ctx.empresa_id, "mapeo", mapeo_id),
                            contenido=m.model_dump(mode="json"))


@router.put("/config/mapeos/{mapeo_id}", response_model=Version)
def guardar_mapeo(mapeo_id: str, mapeo: MapeoEmpresa, request: Request, ctx: Contexto = _admin) -> Version:
    if mapeo.id != mapeo_id or mapeo.empresa_id != ctx.empresa_id:
        raise HTTPException(422, "El id y la empresa del mapeo deben coincidir con la URL y la credencial")
    return Version(version=_infra(request).almacen.guardar_mapeo(mapeo, ctx.api_key_id))


# ------------------------------------------------------------------ API keys
class NuevaApiKey(BaseModel):
    nombre: str = Field(..., min_length=1, max_length=200)
    roles: list[Rol] = Field(..., min_length=1)


class ApiKeyCreada(BaseModel):
    id: str
    clave: str = Field(description="Se muestra una única vez: guardarla en un gestor de secretos")
    roles: list[Rol]


class ApiKeyInfo(BaseModel):
    id: str
    nombre: str
    prefijo: str
    roles: list[str]
    creada: datetime
    revocada: Optional[datetime] = None
    ultimo_uso: Optional[datetime] = None


@router.post("/admin/api-keys", response_model=ApiKeyCreada, status_code=status.HTTP_201_CREATED)
def crear_api_key(cuerpo: NuevaApiKey, request: Request, ctx: Contexto = _admin) -> ApiKeyCreada:
    kid, clave = _infra(request).api_keys.crear(ctx.empresa_id, cuerpo.nombre, [r.value for r in cuerpo.roles])
    return ApiKeyCreada(id=kid, clave=clave, roles=cuerpo.roles)


@router.get("/admin/api-keys", response_model=list[ApiKeyInfo])
def listar_api_keys(request: Request, ctx: Contexto = _admin) -> list[ApiKeyInfo]:
    return [ApiKeyInfo(**k) for k in _infra(request).api_keys.listar(ctx.empresa_id)]


@router.delete("/admin/api-keys/{kid}", status_code=status.HTTP_204_NO_CONTENT)
def revocar_api_key(kid: str, request: Request, ctx: Contexto = _admin) -> Response:
    infra = _infra(request)
    if kid == ctx.api_key_id:
        raise HTTPException(409, "No se puede revocar la clave con la que se hace el pedido")
    if not infra.api_keys.revocar(ctx.empresa_id, kid):
        raise HTTPException(404, "API key inexistente o ya revocada")
    if hasattr(infra.autenticador, "invalidar"):
        infra.autenticador.invalidar()  # efecto inmediato en esta instancia; en otras, al vencer su caché (60 s)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
