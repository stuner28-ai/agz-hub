"""Zonas de tránsito y matriz de incompatibilidad de cargas (todo configurable, sin hardcodeo)."""
from __future__ import annotations

from typing import Optional

from pydantic import Field, model_validator

from .comunes import ModeloCDM, VentanaHoraria


class Zona(ModeloCDM):
    id: str
    nombre: str
    tags_requeridos: set[str] = Field(default_factory=set)
    peso_bruto_max_vehiculo_kg: Optional[float] = Field(None, gt=0)
    altura_max_m: Optional[float] = Field(None, gt=0)
    largo_max_m: Optional[float] = Field(None, gt=0)
    ventana_circulacion_municipal: Optional[VentanaHoraria] = None


class ReglaIncompatibilidad(ModeloCDM):
    clase_a: str
    clase_b: str
    permite_con_separacion_estanca: bool = True
    motivo: str = ""

    @model_validator(mode="after")
    def _validar(self) -> "ReglaIncompatibilidad":
        if self.clase_a == self.clase_b:
            raise ValueError("Una regla de incompatibilidad requiere dos clases distintas")
        return self

    @property
    def par(self) -> frozenset[str]:
        return frozenset((self.clase_a, self.clase_b))
