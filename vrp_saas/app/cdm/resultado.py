"""Contratos de salida del motor."""
from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Optional

from pydantic import BaseModel, Field


class CodigoRechazo(str, Enum):
    # --- Calidad de datos (cuarentena) ---
    PEDIDO_DUPLICADO = "PEDIDO_DUPLICADO"
    CONTENEDOR_DESCONOCIDO = "CONTENEDOR_DESCONOCIDO"
    ZONA_DESCONOCIDA = "ZONA_DESCONOCIDA"
    UBICACION_FUERA_DE_RED = "UBICACION_FUERA_DE_RED"
    # --- Reglas pre-solver ---
    CONFLICTO_VENTANA_ZONA = "CONFLICTO_VENTANA_ZONA"
    SIN_VEHICULO_HABILITADO_TAGS = "SIN_VEHICULO_HABILITADO_TAGS"
    RESTRICCION_FISICA_ZONA = "RESTRICCION_FISICA_ZONA"
    SIN_VEHICULO_CON_RAMPA = "SIN_VEHICULO_CON_RAMPA"
    SIN_COMPARTIMENTO_TERMICO = "SIN_COMPARTIMENTO_TERMICO"
    EXCEDE_ALTURA_INTERNA = "EXCEDE_ALTURA_INTERNA"
    EXCEDE_CAPACIDAD_VEHICULO = "EXCEDE_CAPACIDAD_VEHICULO"
    SIN_RUTA_VIAL = "SIN_RUTA_VIAL"
    TIEMPO_TRANSITO_EXCEDIDO = "TIEMPO_TRANSITO_EXCEDIDO"
    VENTANA_INALCANZABLE = "VENTANA_INALCANZABLE"
    # --- Decisión del solver (penalización blanda AddDisjunction) ---
    # Con diagnóstico detallado, el código indica la restricción que, relajada SOLA, permite rutear el pedido.
    FLOTA_SATURADA = "FLOTA_SATURADA"
    BLOQUEO_VENTANA_HORARIA = "BLOQUEO_VENTANA_HORARIA"
    BLOQUEO_TIEMPO_TRANSITO = "BLOQUEO_TIEMPO_TRANSITO"
    BLOQUEO_INCOMPATIBILIDAD = "BLOQUEO_INCOMPATIBILIDAD"
    BLOQUEO_JORNADA = "BLOQUEO_JORNADA"
    CONFLICTO_COMBINATORIO = "CONFLICTO_COMBINATORIO"
    SOLVER_SIN_SOLUCION = "SOLVER_SIN_SOLUCION"
    CARTOGRAFIA_NO_DISPONIBLE = "CARTOGRAFIA_NO_DISPONIBLE"


class EtapaRechazo(str, Enum):
    VALIDACION = "VALIDACION"
    PREPROCESAMIENTO = "PREPROCESAMIENTO"
    SOLVER = "SOLVER"


class PedidoRechazado(BaseModel):
    pedido_id: str
    codigo: CodigoRechazo
    etapa: EtapaRechazo
    detalle: str
    restricciones_limitantes: list[str] = Field(
        default_factory=list, description="Restricciones que, relajadas de a una, permiten rutear el pedido"
    )
    sugerencias: list[str] = Field(
        default_factory=list, description="Una sugerencia cuantificada por cada restricción limitante (mismo orden)"
    )
    lat: Optional[float] = None
    lon: Optional[float] = None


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
    remitos_origen: list[str] = Field(default_factory=list)


class UsoCapacidad(BaseModel):
    peso_kg: float
    peso_pct: float
    volumen_m3: float
    volumen_pct: float
    piso_m2: float
    piso_pct: float = Field(description="% sobre la superficie útil ya afectada por el factor de seguridad")
    por_rango_termico: dict[str, dict[str, float]] = Field(default_factory=dict)


class PausaProgramada(BaseModel):
    nombre: str
    inicio: str
    fin: str
    lugar: str = Field(description="EN_RUTA (viaje N) | DEPOSITO_ENTRE_VIAJES | FUERA_DE_JORNADA")


class Ruta(BaseModel):
    """Un viaje: salida del depósito -> paradas -> regreso. Un vehículo multi-viaje genera varias Rutas."""

    vehiculo_id: str
    viaje: int = 1
    chofer_id: Optional[str]
    deposito_salida: str
    deposito_regreso: Optional[str] = None
    salida: str
    regreso: str
    distancia_km: float
    duracion_min: float
    costo: float
    clases_carga: list[str]
    uso_capacidad: UsoCapacidad
    paradas: list[Parada]
    perfil_ruteo: str = "auto"
    geometria: Optional[list[list[float]]] = Field(
        None, description="[lon, lat] depósito → paradas → depósito (GeoJSON LineString). Ver incluir_geometria"
    )
    geometria_fuente: Optional[str] = None


class Jornada(BaseModel):
    """Vista por vehículo físico: todos sus viajes y las pausas del chofer."""

    vehiculo_id: str
    chofer_id: Optional[str]
    inicio: str
    fin: str
    duracion_min: float
    viajes: int
    pedidos: int
    distancia_km: float
    costo: float
    pausas: list[PausaProgramada]


class Resumen(BaseModel):
    pedidos_recibidos: int
    pedidos_ruteados: int
    pedidos_rechazados: int
    vehiculos_disponibles: int
    vehiculos_utilizados: int
    viajes: int = 0
    distancia_total_km: float
    costo_total: float
    tiempo_computo_seg: float


class DepositoResultado(BaseModel):
    id: str
    nombre: str
    lat: float
    lon: float


class InfoCartografia(BaseModel):
    proveedor_solicitado: str
    fuente_por_perfil: dict[str, str] = Field(default_factory=dict)
    advertencias: list[str] = Field(default_factory=list)


class ResultadoOptimizacion(BaseModel):
    empresa_id: str
    estado_solver: str
    estrategia_inicial_usada: Optional[str] = Field(None, description="Difiere de la configurada si hubo respaldo")
    resumen: Resumen
    jornadas: list[Jornada] = Field(default_factory=list)
    rutas: list[Ruta]
    rechazados: list[PedidoRechazado]
    depositos: list[DepositoResultado] = Field(default_factory=list)
    cartografia: Optional[InfoCartografia] = None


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


# ---------------------------------------------------------------------------- trabajos asíncronos
class EstadoTrabajo(str, Enum):
    PENDIENTE = "PENDIENTE"
    EN_PROCESO = "EN_PROCESO"
    COMPLETADO = "COMPLETADO"
    ERROR = "ERROR"
    CANCELADO = "CANCELADO"


class Trabajo(BaseModel):
    trabajo_id: str
    empresa_id: str
    estado: EstadoTrabajo
    creado: datetime
    iniciado: Optional[datetime] = None
    finalizado: Optional[datetime] = None
    tiempo_limite_seg: float
    url_estado: str
    webhook_url: Optional[str] = None
    webhook_entregado: Optional[bool] = None
    error: Optional[str] = None
    resultado: Optional[ResultadoOptimizacion] = None
