"""Catálogo de contenedores configurable por empresa (Pallet ARLOG, Roll Container, Caja, Bin...)."""
from __future__ import annotations

from pydantic import Field

from .comunes import ModeloCDM


class TipoContenedor(ModeloCDM):
    id: str
    nombre: str
    largo_cm: float = Field(..., gt=0)
    ancho_cm: float = Field(..., gt=0)
    alto_cm: float = Field(..., gt=0)
    peso_tara_kg: float = Field(0, ge=0)
    apilable: bool = False
    factor_apilabilidad: int = Field(1, ge=1, description="Niveles de apilado admitidos")
    requiere_rampa_hidraulica: bool = False
    tiempo_servicio_por_unidad_seg: float = Field(
        0, ge=0, description="Tiempo variable de descarga por unidad de este contenedor"
    )

    @property
    def niveles_efectivos(self) -> int:
        """Un contenedor no apilable siempre ocupa 1 nivel, aunque se informe otro factor."""
        return self.factor_apilabilidad if self.apilable else 1

    @property
    def superficie_base_m2(self) -> float:
        return (self.largo_cm / 100.0) * (self.ancho_cm / 100.0)

    @property
    def volumen_unitario_m3(self) -> float:
        return self.superficie_base_m2 * (self.alto_cm / 100.0)
