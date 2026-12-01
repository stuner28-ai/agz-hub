"""Fase 3: ingesta multi-fuente hacia el Modelo Canónico (patrón adaptador).

    archivo / API ──lectores──▶ RegistroCrudo ──mapeo JSON──▶ Borrador ──geocodificación──▶ Pedido CDM
                                                                     │
                                  idempotencia + almacén de remitos ◀┘──▶ consolidación ──▶ solver
"""
from .bandeja import procesar_bandeja
from .configuracion import AlmacenConfiguracion, ConfiguracionInexistente
from .consolidacion import consolidar
from .geocodificacion import (
    CacheGeocodificacion,
    ErrorGeocodificacion,
    GeocodificadorNominatim,
    ServicioGeocodificacion,
    normalizar,
)
from .modelos import (
    FormatoFuente,
    MapeoEmpresa,
    MotivoCuarentena,
    PoliticaDuplicados,
    ResultadoIngesta,
)
from .pipeline import ServiciosIngesta, pedidos_del_dia, procesar_lote, servicios_desde_entorno
from .registro import RegistroRemitos

__all__ = [
    "procesar_bandeja", "AlmacenConfiguracion", "ConfiguracionInexistente", "consolidar", "CacheGeocodificacion",
    "ErrorGeocodificacion", "GeocodificadorNominatim", "ServicioGeocodificacion", "normalizar", "FormatoFuente",
    "MapeoEmpresa", "MotivoCuarentena", "PoliticaDuplicados", "ResultadoIngesta", "ServiciosIngesta",
    "pedidos_del_dia", "procesar_lote", "servicios_desde_entorno", "RegistroRemitos",
]
