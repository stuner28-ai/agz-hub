"""Conversión de pedidos multi-contenedor a 3 consumos universales (peso, volumen, huella de piso).

OR-Tools nunca ve tipos de contenedor: sólo ve estas tres magnitudes (más su desagregado por rango térmico).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from app.cdm import Pedido, TipoContenedor, Vehiculo

# Escalas enteras para OR-Tools (las dimensiones sólo admiten int64).
ESCALA_PESO = 10        # 0,1 kg
ESCALA_VOLUMEN = 1000   # litros
ESCALA_PISO = 10_000    # cm2


class ContenedorDesconocido(Exception):
    def __init__(self, tipo_id: str):
        super().__init__(tipo_id)
        self.tipo_id = tipo_id


@dataclass(frozen=True)
class Consumo:
    peso_kg: float
    volumen_m3: float
    piso_m2: float
    tiempo_servicio_seg: int
    requiere_rampa: bool

    @property
    def peso_int(self) -> int:
        return math.ceil(self.peso_kg * ESCALA_PESO - 1e-9)

    @property
    def volumen_int(self) -> int:
        return math.ceil(self.volumen_m3 * ESCALA_VOLUMEN - 1e-9)

    @property
    def piso_int(self) -> int:
        return math.ceil(self.piso_m2 * ESCALA_PISO - 1e-9)


def calcular_consumo(
    pedido: Pedido, catalogo: dict[str, TipoContenedor], tiempo_fijo_default_seg: int
) -> Consumo:
    peso = volumen = piso = 0.0
    servicio = float(
        pedido.tiempo_fijo_arribo_seg if pedido.tiempo_fijo_arribo_seg is not None else tiempo_fijo_default_seg
    )
    rampa = False
    for linea in pedido.lineas:
        tipo = catalogo.get(linea.tipo_contenedor_id)
        if tipo is None:
            raise ContenedorDesconocido(linea.tipo_contenedor_id)
        peso += linea.peso_neto_kg + tipo.peso_tara_kg * linea.cantidad
        volumen += tipo.volumen_unitario_m3 * linea.cantidad
        # Huella de piso efectiva = (superficie_base * cantidad) / factor_apilabilidad
        piso += (tipo.superficie_base_m2 * linea.cantidad) / tipo.niveles_efectivos
        servicio += tipo.tiempo_servicio_por_unidad_seg * linea.cantidad
        rampa = rampa or tipo.requiere_rampa_hidraulica
    return Consumo(peso, volumen, piso, int(math.ceil(servicio)), rampa)


@dataclass(frozen=True)
class CapacidadEfectiva:
    """Capacidades enteras escaladas. El piso ya incluye el factor de seguridad por fragmentación."""

    peso: int
    volumen: int
    piso: int
    por_rango: dict[str, tuple[int, int]] = field(default_factory=dict)  # rango -> (volumen, piso)

    def admite(self, c: Consumo, rango: str) -> list[str]:
        """Devuelve la lista de dimensiones excedidas (vacía si el pedido entra solo en el vehículo)."""
        excesos = []
        if c.peso_int > self.peso:
            excesos.append("peso")
        if c.volumen_int > self.volumen:
            excesos.append("volumen")
        if c.piso_int > self.piso:
            excesos.append("piso")
        vol_r, piso_r = self.por_rango.get(rango, (0, 0))
        if c.volumen_int > vol_r:
            excesos.append(f"volumen[{rango}]")
        if c.piso_int > piso_r:
            excesos.append(f"piso[{rango}]")
        return excesos


def capacidad_efectiva(v: Vehiculo, factor_piso: float) -> CapacidadEfectiva:
    por_rango = {
        c.rango_termico: (
            int(c.volumen_m3 * ESCALA_VOLUMEN),
            int(c.superficie_piso_util_m2 * factor_piso * ESCALA_PISO),
        )
        for c in v.compartimentos
    }
    return CapacidadEfectiva(
        peso=int(v.capacidad_peso_kg * ESCALA_PESO),
        volumen=sum(x[0] for x in por_rango.values()),
        piso=sum(x[1] for x in por_rango.values()),
        por_rango=por_rango,
    )
