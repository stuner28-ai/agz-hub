"""Resultados reales de entrega (lo que pasó en la calle). Materia prima del aprendizaje de la Fase 5 (ROADMAP.md).

Se informan desde la app de choferes, el TMS o la prueba de entrega del WMS, una fila por parada. Si traen el
`trabajo_id` del plan, el sistema calcula el desvío contra lo planificado.
"""
from __future__ import annotations

from datetime import date, datetime
from enum import Enum
from typing import Optional

from pydantic import BaseModel, Field, model_validator


class ResultadoEntregaTipo(str, Enum):
    ENTREGADO = "ENTREGADO"
    PARCIAL = "PARCIAL"
    RECHAZADO = "RECHAZADO"
    AUSENTE = "AUSENTE"   # cliente cerrado / nadie para recibir


class RegistroEntrega(BaseModel):
    fecha: date
    pedido_id: str = Field(..., description="Id del pedido/parada en el plan (consolidado o remito)")
    trabajo_id: Optional[str] = Field(None, description="Plan ejecutado: habilita la comparación contra lo planificado")
    vehiculo_id: Optional[str] = None
    chofer_id: Optional[str] = None
    secuencia_real: Optional[int] = Field(None, ge=1)
    llegada_real: Optional[datetime] = None
    inicio_descarga_real: Optional[datetime] = None
    fin_descarga_real: Optional[datetime] = None
    resultado: ResultadoEntregaTipo
    motivo: Optional[str] = Field(None, max_length=500)
    lat_real: Optional[float] = Field(None, ge=-90, le=90)
    lon_real: Optional[float] = Field(None, ge=-180, le=180)

    @model_validator(mode="after")
    def _validar(self) -> "RegistroEntrega":
        for f in ("llegada_real", "inicio_descarga_real", "fin_descarga_real"):
            v = getattr(self, f)
            if v is not None and v.tzinfo is None:
                raise ValueError(f"{f} debe incluir zona horaria (ISO 8601, p.ej. 2026-12-02T09:15:00-03:00)")
        horas = [x for x in (self.llegada_real, self.inicio_descarga_real, self.fin_descarga_real) if x]
        if horas != sorted(horas):
            raise ValueError("Los horarios deben respetar llegada <= inicio de descarga <= fin de descarga")
        if self.resultado in (ResultadoEntregaTipo.RECHAZADO, ResultadoEntregaTipo.AUSENTE) and not self.motivo:
            raise ValueError("Un rechazo o ausencia requiere motivo")
        return self


class EntregaRegistrada(RegistroEntrega):
    cliente_id: Optional[str] = None
    inicio_planificado: Optional[str] = None
    ventana_planificada: Optional[str] = None
    dentro_ventana: Optional[bool] = None
    desvio_inicio_min: Optional[float] = Field(None, description="Real − planificado (positivo = tarde)")
    descarga_planificada_min: Optional[float] = None
    descarga_real_min: Optional[float] = None


class ResumenEntregas(BaseModel):
    desde: date
    hasta: date
    paradas: int
    por_resultado: dict[str, int]
    pct_entregado: float
    pct_dentro_ventana: Optional[float] = Field(None, description="Sobre las paradas comparables con el plan")
    desvio_medio_min: Optional[float] = None
    desvio_p90_min: Optional[float] = None
    clientes_con_mas_exceso_de_descarga: list[dict] = Field(
        default_factory=list, description="Señal de calibración: descarga real vs planificada por cliente")
