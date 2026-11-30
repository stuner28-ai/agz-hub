"""Flota heterogénea: depósitos, vehículos, compartimentos térmicos y choferes."""
from __future__ import annotations

from typing import Optional

from pydantic import Field, model_validator

from .comunes import ModeloCDM, Ubicacion, VentanaHoraria


class Deposito(ModeloCDM):
    id: str
    nombre: str
    ubicacion: Ubicacion


class Compartimento(ModeloCDM):
    """Un vehículo mono-temperatura tiene 1 compartimento; uno bi-temperatura tiene 2 (capacidades independientes)."""

    id: str
    rango_termico: str = Field("AMBIENTE", examples=["AMBIENTE", "REFRIGERADO_2_8", "CONGELADO"])
    volumen_m3: float = Field(..., gt=0)
    superficie_piso_util_m2: float = Field(..., gt=0)


class Chofer(ModeloCDM):
    id: str
    nombre: str
    tags_habilitados: set[str] = Field(default_factory=set)


class Vehiculo(ModeloCDM):
    id: str
    descripcion: str = ""
    deposito_inicio_id: str
    deposito_fin_id: Optional[str] = None

    # Capacidad de carga
    capacidad_peso_kg: float = Field(..., gt=0)
    compartimentos: list[Compartimento] = Field(..., min_length=1)

    # Atributos físicos (para restricciones de zona)
    peso_bruto_total_kg: float = Field(..., gt=0, description="PBT del vehículo cargado")
    altura_m: float = Field(..., gt=0)
    largo_m: float = Field(..., gt=0)
    tiene_rampa_hidraulica: bool = False
    separacion_estanca: bool = Field(
        False, description="Compartimentos estancos: permite clases incompatibles si la regla lo admite"
    )

    # Cumplimiento
    tags_habilitados: set[str] = Field(default_factory=set)
    chofer: Optional[Chofer] = None

    # Jornada
    turno: VentanaHoraria
    duracion_max_jornada_min: Optional[int] = Field(None, gt=0)

    # Costos (moneda de la empresa)
    costo_fijo: float = Field(0, ge=0)
    costo_por_km: float = Field(0, ge=0)
    costo_por_hora: float = Field(0, ge=0)

    @model_validator(mode="after")
    def _validar(self) -> "Vehiculo":
        rangos = [c.rango_termico for c in self.compartimentos]
        if len(rangos) != len(set(rangos)):
            raise ValueError(f"Vehículo {self.id}: cada rango térmico debe tener un único compartimento")
        if self.deposito_fin_id is None:
            self.deposito_fin_id = self.deposito_inicio_id
        return self

    @property
    def tags_efectivos(self) -> set[str]:
        """Habilitaciones del vehículo + las del chofer asignado."""
        return self.tags_habilitados | (self.chofer.tags_habilitados if self.chofer else set())

    @property
    def rangos_termicos(self) -> set[str]:
        return {c.rango_termico for c in self.compartimentos}

    @property
    def volumen_total_m3(self) -> float:
        return sum(c.volumen_m3 for c in self.compartimentos)

    @property
    def piso_total_m2(self) -> float:
        return sum(c.superficie_piso_util_m2 for c in self.compartimentos)

    def compartimento(self, rango: str) -> Optional[Compartimento]:
        return next((c for c in self.compartimentos if c.rango_termico == rango), None)
