"""Conversión de pedidos multi-contenedor a 3 consumos universales (peso, volumen, huella de piso).

OR-Tools nunca ve tipos de contenedor: sólo ve estas tres magnitudes (más su desagregado por rango térmico).

La huella de piso depende del vehículo cuando su compartimento declara `alto_interno_m`: los niveles reales de
apilado son min(factor_apilabilidad, alto_interno // alto_contenedor). Peso y volumen no dependen del vehículo.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Optional

from app.cdm import ModoHuellaPiso, Pedido, TipoContenedor, Vehiculo

# Escalas enteras para OR-Tools (las dimensiones sólo admiten int64).
ESCALA_PESO = 10        # 0,1 kg
ESCALA_VOLUMEN = 1000   # litros
ESCALA_PISO = 10_000    # cm2


def a_int(valor: float, escala: int) -> int:
    """Demandas: redondeo hacia arriba (conservador)."""
    return math.ceil(valor * escala - 1e-9)


class ContenedorDesconocido(Exception):
    def __init__(self, tipo_id: str):
        super().__init__(tipo_id)
        self.tipo_id = tipo_id


@dataclass(frozen=True)
class Consumo:
    peso_kg: float
    volumen_m3: float
    tiempo_servicio_seg: int
    requiere_rampa: bool
    modo_piso: ModoHuellaPiso
    # (tipo de contenedor, cantidad total en el pedido) — agrupado por tipo para contar posiciones enteras.
    grupos: tuple[tuple[TipoContenedor, int], ...] = field(compare=False, repr=False)

    def piso_m2(self, alto_interno_m: Optional[float] = None) -> Optional[float]:
        """Huella de piso efectiva. None si algún contenedor no entra de pie en ese alto interno."""
        total = 0.0
        for tipo, cantidad in self.grupos:
            niveles = tipo.niveles_efectivos
            if alto_interno_m is not None:
                por_altura = int(round(alto_interno_m * 100, 6) // tipo.alto_cm)
                if por_altura < 1:
                    return None
                niveles = min(niveles, por_altura)
            if self.modo_piso == ModoHuellaPiso.POSICIONES_ENTERAS:
                total += math.ceil(cantidad / niveles) * tipo.superficie_base_m2
            else:
                total += tipo.superficie_base_m2 * cantidad / niveles
        return total

    @property
    def piso_nominal_m2(self) -> float:
        return self.piso_m2(None)

    @property
    def peso_int(self) -> int:
        return a_int(self.peso_kg, ESCALA_PESO)

    @property
    def volumen_int(self) -> int:
        return a_int(self.volumen_m3, ESCALA_VOLUMEN)


def calcular_consumo(
    pedido: Pedido,
    catalogo: dict[str, TipoContenedor],
    tiempo_fijo_default_seg: int,
    modo_piso: ModoHuellaPiso = ModoHuellaPiso.POSICIONES_ENTERAS,
) -> Consumo:
    peso = volumen = 0.0
    servicio = float(
        pedido.tiempo_fijo_arribo_seg if pedido.tiempo_fijo_arribo_seg is not None else tiempo_fijo_default_seg
    )
    rampa = False
    cantidades: dict[str, int] = {}
    for linea in pedido.lineas:
        tipo = catalogo.get(linea.tipo_contenedor_id)
        if tipo is None:
            raise ContenedorDesconocido(linea.tipo_contenedor_id)
        peso += linea.peso_neto_kg + tipo.peso_tara_kg * linea.cantidad
        volumen += tipo.volumen_unitario_m3 * linea.cantidad
        servicio += tipo.tiempo_servicio_por_unidad_seg * linea.cantidad
        rampa = rampa or tipo.requiere_rampa_hidraulica
        cantidades[tipo.id] = cantidades.get(tipo.id, 0) + linea.cantidad
    grupos = tuple((catalogo[t], c) for t, c in cantidades.items())
    return Consumo(peso, volumen, int(math.ceil(servicio)), rampa, modo_piso, grupos)


@dataclass(frozen=True)
class CapacidadEfectiva:
    """Capacidades enteras escaladas. El piso ya incluye el factor de seguridad por fragmentación."""

    peso: int
    volumen: int
    piso: int
    por_rango: dict[str, tuple[int, int]] = field(default_factory=dict)  # rango -> (volumen, piso)

    def excesos(self, c: Consumo, rango: str, piso_int: int) -> list[str]:
        """Dimensiones excedidas si el pedido viajara SOLO en el vehículo (vacía = entra)."""
        out = []
        if c.peso_int > self.peso:
            out.append("peso")
        if c.volumen_int > self.volumen:
            out.append("volumen")
        if piso_int > self.piso:
            out.append("piso")
        vol_r, piso_r = self.por_rango.get(rango, (0, 0))
        if c.volumen_int > vol_r:
            out.append(f"volumen[{rango}]")
        if piso_int > piso_r:
            out.append(f"piso[{rango}]")
        return out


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
