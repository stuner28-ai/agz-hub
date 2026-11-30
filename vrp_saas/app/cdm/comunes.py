"""Tipos base reutilizados por todo el Modelo Canónico de Datos (CDM)."""
from __future__ import annotations

import re
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator

_HHMM = re.compile(r"^(\d{1,2}):([0-5]\d)$")

# Se admiten horas hasta 47:59 para turnos que cruzan la medianoche ("26:00" = 02:00 del día siguiente).
HORA_MAXIMA = 47


def hhmm_a_seg(valor: str) -> int:
    m = _HHMM.match(valor.strip())
    if not m:
        raise ValueError(f"Hora inválida '{valor}'. Formato esperado HH:MM")
    horas, minutos = int(m.group(1)), int(m.group(2))
    if horas > HORA_MAXIMA:
        raise ValueError(f"Hora '{valor}' fuera de rango (máx {HORA_MAXIMA}:59)")
    return horas * 3600 + minutos * 60


def seg_a_hhmm(segundos: float) -> str:
    s = int(round(segundos))
    h, resto = divmod(s, 3600)
    return f"{h:02d}:{resto // 60:02d}"


class ModeloCDM(BaseModel):
    """Base de todos los modelos: rechaza campos desconocidos para detectar errores de mapeo."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class VentanaHoraria(ModeloCDM):
    inicio: str = Field(..., examples=["08:00"])
    fin: str = Field(..., examples=["12:00"])

    @model_validator(mode="after")
    def _validar(self) -> "VentanaHoraria":
        if hhmm_a_seg(self.inicio) >= hhmm_a_seg(self.fin):
            raise ValueError(f"Ventana inválida: inicio {self.inicio} >= fin {self.fin}")
        return self

    @property
    def inicio_seg(self) -> int:
        return hhmm_a_seg(self.inicio)

    @property
    def fin_seg(self) -> int:
        return hhmm_a_seg(self.fin)


class Ubicacion(ModeloCDM):
    lat: float = Field(..., ge=-90, le=90)
    lon: float = Field(..., ge=-180, le=180)
    direccion: Optional[str] = None
