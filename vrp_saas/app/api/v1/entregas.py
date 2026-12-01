"""Resultados reales de entrega (requiere base de datos). Materia prima de la Fase 5 (ROADMAP.md).

    POST /api/v1/entregas                  registra paradas ejecutadas (idempotente por fecha + pedido)
    GET  /api/v1/entregas?desde=&hasta=    detalle
    GET  /api/v1/entregas/resumen          cumplimiento, desvíos y clientes con más exceso de descarga
"""
from __future__ import annotations

from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from app.cdm.entregas import EntregaRegistrada, RegistroEntrega, ResumenEntregas
from app.seguridad import Contexto, Rol, requiere

router = APIRouter(prefix="/api/v1/entregas", tags=["entregas reales"])


def _repo(request: Request):
    infra = getattr(request.app.state, "infra", None)
    if infra is None or infra.entregas is None:
        raise HTTPException(501, "Requiere base de datos (VRP_DB_URL)")
    return infra.entregas


class LoteEntregas(BaseModel):
    entregas: list[RegistroEntrega] = Field(..., min_length=1, max_length=5000)


@router.post("", response_model=list[EntregaRegistrada])
def registrar(cuerpo: LoteEntregas, request: Request,
              ctx: Contexto = Depends(requiere(Rol.OPERADOR))) -> list[EntregaRegistrada]:
    """Una fila por parada. Con `trabajo_id`, se calcula el desvío contra el plan y si se cumplió la ventana."""
    return _repo(request).registrar(ctx.empresa_id, cuerpo.entregas)


@router.get("", response_model=list[EntregaRegistrada])
def listar(request: Request, desde: date = Query(...), hasta: Optional[date] = None,
           ctx: Contexto = Depends(requiere(Rol.LECTURA))) -> list[EntregaRegistrada]:
    filas = _repo(request).listar(ctx.empresa_id, desde, hasta or desde)
    return [EntregaRegistrada.model_validate({k: v for k, v in f.items()
                                              if k in EntregaRegistrada.model_fields}) for f in filas]


@router.get("/resumen", response_model=ResumenEntregas)
def resumen(request: Request, desde: date = Query(...), hasta: Optional[date] = None,
            ctx: Contexto = Depends(requiere(Rol.LECTURA))) -> ResumenEntregas:
    return _repo(request).resumen(ctx.empresa_id, desde, hasta or desde)
