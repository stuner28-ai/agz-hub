"""Contratos de salida del motor."""
from __future__ import annotations

from enum import Enum
from typing import Optional

from pydantic import BaseModel, Field


class CodigoRechazo(str, Enum):
    # --- Calidad de datos (cuarentena) ---
    PEDIDO_DUPLICADO = "PEDIDO_DUPLICADO"
    CONTENEDOR_DESCONOCIDO = "CONTENEDOR_DESCONOCIDO"
    ZONA_DESCONOCIDA = "ZONA_DESCONOCIDA"
    # --- Reglas pre-solver ---
    CONFLICTO_VENTANA_ZONA = "CONFLICTO_VENTANA_ZONA"
    SIN_VEHICULO_HABILITADO_TAGS = "SIN_VEHICULO_HABILITADO_TAGS"
    RESTRICCION_FISICA_ZONA = "RESTRICCION_FISICA_ZONA"
    SIN_VEHICULO_CON_RAMPA = "SIN_VEHICULO_CON_RAMPA"
    SIN_COMPARTIMENTO_TERMICO = "SIN_COMPARTIMENTO_TERMICO"
    EXCEDE_CAPACIDAD_VEHICULO = "EXCEDE_CAPACIDAD_VEHICULO"
    TIEMPO_TRANSITO_EXCEDIDO = "TIEMPO_TRANSITO_EXCEDIDO"
    VENTANA_INALCANZABLE = "VENTANA_INALCANZABLE"
    # --- Decisión del solver (penalización blanda AddDisjunction) ---
    FLOTA_SATURADA = "FLOTA_SATURADA"
    CONFLICTO_COMBINATORIO = "CONFLICTO_COMBINATORIO"
    SOLVER_SIN_SOLUCION = "SOLVER_SIN_SOLUCION"


class EtapaRechazo(str, Enum):
    VALIDACION = "VALIDACION"
    PREPROCESAMIENTO = "PREPROCESAMIENTO"
    SOLVER = "SOLVER"


class PedidoRechazado(BaseModel):
    pedido_id: str
    codigo: CodigoRechazo
    etapa: EtapaRechazo
    detalle: str


class Parada(BaseModel):
    secuencia: int
    pedido_id: str
    cliente_id: str
    lat: float
    lon: float
    llegada: str
    inicio_servicio: str
    fin_servicio: str
    espera_min: float
    ventana_efectiva: str
    tiempo_en_transito_min: float = Field(description="Desde la salida del depósito hasta el inicio de la descarga")
    tiempo_max_en_transito_min: Optional[int] = None
    clase_carga: str
    rango_termico: str
    peso_kg: float
    volumen_m3: float
    piso_m2: float


class UsoCapacidad(BaseModel):
    peso_kg: float
    peso_pct: float
    volumen_m3: float
    volumen_pct: float
    piso_m2: float
    piso_pct: float = Field(description="% sobre la superficie útil ya afectada por el factor de seguridad")
    por_rango_termico: dict[str, dict[str, float]] = Field(default_factory=dict)


class Ruta(BaseModel):
    vehiculo_id: str
    chofer_id: Optional[str]
    deposito_salida: str
    salida: str
    regreso: str
    distancia_km: float
    duracion_min: float
    costo: float
    clases_carga: list[str]
    uso_capacidad: UsoCapacidad
    paradas: list[Parada]


class Resumen(BaseModel):
    pedidos_recibidos: int
    pedidos_ruteados: int
    pedidos_rechazados: int
    vehiculos_disponibles: int
    vehiculos_utilizados: int
    distancia_total_km: float
    costo_total: float
    tiempo_computo_seg: float


class ResultadoOptimizacion(BaseModel):
    empresa_id: str
    estado_solver: str
    resumen: Resumen
    rutas: list[Ruta]
    rechazados: list[PedidoRechazado]


class NodoDiagnostico(BaseModel):
    pedido_id: str
    vehiculos_permitidos: list[str]
    ventana_efectiva: str
    peso_kg: float
    volumen_m3: float
    piso_m2: float
    tiempo_servicio_min: float


class ResultadoPreprocesamiento(BaseModel):
    empresa_id: str
    aceptados: list[NodoDiagnostico]
    rechazados: list[PedidoRechazado]
