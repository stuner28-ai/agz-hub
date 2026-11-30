"""Modelo Canónico de Datos (CDM). Única entrada válida del motor de optimización."""
from .catalogo import TipoContenedor
from .comunes import Ubicacion, VentanaHoraria, hhmm_a_seg, seg_a_hhmm
from .flota import Chofer, Compartimento, Deposito, Vehiculo
from .pedidos import LineaPedido, Pedido
from .resultado import (
    CodigoRechazo,
    EtapaRechazo,
    NodoDiagnostico,
    Parada,
    PedidoRechazado,
    ResultadoOptimizacion,
    ResultadoPreprocesamiento,
    Resumen,
    Ruta,
    UsoCapacidad,
)
from .solicitud import ConfiguracionMotor, EstrategiaInicial, Metaheuristica, SolicitudOptimizacion
from .zonas_reglas import ReglaIncompatibilidad, Zona

__all__ = [
    "TipoContenedor", "Ubicacion", "VentanaHoraria", "hhmm_a_seg", "seg_a_hhmm",
    "Chofer", "Compartimento", "Deposito", "Vehiculo", "LineaPedido", "Pedido",
    "CodigoRechazo", "EtapaRechazo", "NodoDiagnostico", "Parada", "PedidoRechazado",
    "ResultadoOptimizacion", "ResultadoPreprocesamiento", "Resumen", "Ruta", "UsoCapacidad",
    "ConfiguracionMotor", "EstrategiaInicial", "Metaheuristica", "SolicitudOptimizacion",
    "ReglaIncompatibilidad", "Zona",
]
