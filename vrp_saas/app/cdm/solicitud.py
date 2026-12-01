"""Solicitud de optimización: el único objeto que lee el motor (OR-Tools nunca ve formatos de origen)."""
from __future__ import annotations

from collections import Counter
from datetime import date
from enum import Enum
from typing import Optional

from pydantic import Field, model_validator

from .catalogo import TipoContenedor
from .comunes import ModeloCDM
from .flota import Deposito, Vehiculo
from .pedidos import Pedido
from .zonas_reglas import ReglaIncompatibilidad, Zona


class EstrategiaInicial(str, Enum):
    PARALLEL_CHEAPEST_INSERTION = "PARALLEL_CHEAPEST_INSERTION"
    LOCAL_CHEAPEST_INSERTION = "LOCAL_CHEAPEST_INSERTION"
    PATH_CHEAPEST_ARC = "PATH_CHEAPEST_ARC"
    SAVINGS = "SAVINGS"
    AUTOMATIC = "AUTOMATIC"


class Metaheuristica(str, Enum):
    GUIDED_LOCAL_SEARCH = "GUIDED_LOCAL_SEARCH"
    SIMULATED_ANNEALING = "SIMULATED_ANNEALING"
    TABU_SEARCH = "TABU_SEARCH"
    GREEDY_DESCENT = "GREEDY_DESCENT"
    AUTOMATIC = "AUTOMATIC"


class ModoHuellaPiso(str, Enum):
    POSICIONES_ENTERAS = "POSICIONES_ENTERAS"  # ceil(cantidad / niveles) * superficie_base, por tipo de contenedor
    FRACCIONAL = "FRACCIONAL"                  # (superficie_base * cantidad) / niveles


class ProveedorCartografico(str, Enum):
    AUTO = "AUTO"            # OSRM si el servidor tiene uno configurado; si no, Haversine
    HAVERSINE = "HAVERSINE"
    OSRM = "OSRM"


class AnteFallaCartografia(str, Enum):
    RESPALDO_HAVERSINE = "RESPALDO_HAVERSINE"  # sigue con Haversine e informa la advertencia
    ERROR = "ERROR"                            # no rutea: pedidos rechazados con CARTOGRAFIA_NO_DISPONIBLE


class ConfiguracionMotor(ModeloCDM):
    tiempo_limite_seg: float = Field(10, gt=0, le=600)
    factor_seguridad_piso: float = Field(0.85, gt=0, le=1)
    modo_huella_piso: ModoHuellaPiso = ModoHuellaPiso.POSICIONES_ENTERAS
    tiempo_fijo_arribo_seg: int = Field(300, ge=0)
    # Cartografía
    proveedor_cartografico: ProveedorCartografico = ProveedorCartografico.AUTO
    ante_falla_cartografia: AnteFallaCartografia = AnteFallaCartografia.RESPALDO_HAVERSINE
    max_distancia_snap_m: float = Field(
        500, gt=0, description="Si OSRM encastra el punto a más de esta distancia de una calle: geocodificación mala"
    )
    incluir_geometria: bool = Field(False, description="Trazado por calle de cada viaje (GeoJSON) en la respuesta")
    # Parámetros de Haversine (proveedor sin red vial, o respaldo).
    velocidad_promedio_kmh: float = Field(25, gt=0)
    factor_circuidad: float = Field(1.35, ge=1)
    # Penalización por pedido no asignado (moneda), multiplicada por la prioridad del pedido.
    penalizacion_no_asignado: float = Field(5_000_000, gt=0)
    estrategia_inicial: EstrategiaInicial = EstrategiaInicial.PARALLEL_CHEAPEST_INSERTION
    metaheuristica: Metaheuristica = Metaheuristica.GUIDED_LOCAL_SEARCH
    # Diagnóstico de descartes: re-resuelve relajando una restricción por vez para identificar la limitante.
    diagnostico_detallado: bool = True
    max_pedidos_diagnosticados: int = Field(10, ge=0, le=100)
    tiempo_por_prueba_diagnostico_seg: float = Field(1.0, gt=0, le=30)


class SolicitudOptimizacion(ModeloCDM):
    empresa_id: str = Field(..., description="Tenant")
    fecha_operacion: Optional[date] = None
    catalogo_contenedores: list[TipoContenedor] = Field(..., min_length=1)
    depositos: list[Deposito] = Field(..., min_length=1)
    flota: list[Vehiculo] = Field(..., min_length=1)
    zonas: list[Zona] = Field(default_factory=list)
    reglas_incompatibilidad: list[ReglaIncompatibilidad] = Field(default_factory=list)
    pedidos: list[Pedido] = Field(default_factory=list)
    configuracion: ConfiguracionMotor = Field(default_factory=ConfiguracionMotor)

    @model_validator(mode="after")
    def _validar_maestros(self) -> "SolicitudOptimizacion":
        """Errores en datos maestros (flota/catálogo/zonas) invalidan la solicitud (HTTP 422).
        Errores en pedidos NO: esos van a cuarentena en el pre-procesador sin frenar el lote."""
        for nombre, items in (
            ("catalogo_contenedores", self.catalogo_contenedores),
            ("depositos", self.depositos),
            ("flota", self.flota),
            ("zonas", self.zonas),
        ):
            dup = [k for k, n in Counter(i.id for i in items).items() if n > 1]
            if dup:
                raise ValueError(f"IDs duplicados en {nombre}: {dup}")
        ids_dep = {d.id for d in self.depositos}
        for v in self.flota:
            for dep in (v.deposito_inicio_id, v.deposito_fin_id):
                if dep not in ids_dep:
                    raise ValueError(f"Vehículo {v.id} referencia depósito inexistente '{dep}'")
        return self
