"""Pedidos canónicos. Cualquier adaptador de ingesta (Fase 3) debe producir exactamente esta forma."""
from __future__ import annotations

from typing import Optional

from pydantic import Field

from .comunes import ModeloCDM, Ubicacion, VentanaHoraria


class LineaPedido(ModeloCDM):
    tipo_contenedor_id: str
    cantidad: int = Field(..., gt=0)
    peso_neto_kg: float = Field(0, ge=0, description="Peso de la mercadería de toda la línea (sin taras)")


class Pedido(ModeloCDM):
    id: str = Field(..., description="Clave externa (idempotencia)")
    cliente_id: str
    ubicacion: Ubicacion
    zona_id: Optional[str] = None
    lineas: list[LineaPedido] = Field(..., min_length=1)
    ventana: Optional[VentanaHoraria] = None
    tiempo_fijo_arribo_seg: Optional[int] = Field(
        None, ge=0, description="Si es None se usa el valor por defecto de la configuración"
    )
    tags_requeridos: set[str] = Field(default_factory=set)
    clase_carga: str = "GENERAL"
    rango_termico: str = "AMBIENTE"
    tiempo_max_en_transito_min: Optional[int] = Field(None, gt=0)
    prioridad: int = Field(1, ge=1, le=10)
    remitos_origen: list[str] = Field(
        default_factory=list, description="Remitos consolidados en este nodo (vacío = el pedido es un remito)"
    )
