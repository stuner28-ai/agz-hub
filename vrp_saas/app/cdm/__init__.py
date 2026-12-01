"""Modelo Canónico de Datos (CDM). Única entrada válida del motor de optimización."""
from .catalogo import TipoContenedor
from .comunes import Ubicacion, VentanaHoraria, hhmm_a_seg, seg_a_hhmm
from .flota import Chofer, Compartimento, Deposito, PausaObligatoria, Vehiculo
from .pedidos import LineaPedido, Pedido
from .resultado import (
    CodigoRechazo,
    DepositoResultado,
    EstadoTrabajo,
    EtapaRechazo,
    InfoCartografia,
    Jornada,
    NodoDiagnostico,
    PausaProgramada,
    Parada,
    PedidoRechazado,
    ResultadoOptimizacion,
    ResultadoPreprocesamiento,
    Resumen,
    Ruta,
    Trabajo,
    UsoCapacidad,
)
from .solicitud import (
    AnteFallaCartografia,
    ConfiguracionMotor,
    EstrategiaInicial,
    Metaheuristica,
    ModoHuellaPiso,
    ProveedorCartografico,
    SolicitudOptimizacion,
)
from .zonas_reglas import ReglaIncompatibilidad, Zona

__all__ = [
    "TipoContenedor", "Ubicacion", "VentanaHoraria", "hhmm_a_seg", "seg_a_hhmm",
    "Chofer", "Compartimento", "Deposito", "PausaObligatoria", "Vehiculo", "LineaPedido", "Pedido",
    "CodigoRechazo", "EstadoTrabajo", "EtapaRechazo", "Jornada", "PausaProgramada", "Trabajo", "NodoDiagnostico", "Parada", "PedidoRechazado",
    "ResultadoOptimizacion", "ResultadoPreprocesamiento", "Resumen", "Ruta", "UsoCapacidad",
    "ConfiguracionMotor", "EstrategiaInicial", "Metaheuristica", "ModoHuellaPiso", "SolicitudOptimizacion",
    "ReglaIncompatibilidad", "Zona", "DepositoResultado", "InfoCartografia", "AnteFallaCartografia",
    "ProveedorCartografico",
]
