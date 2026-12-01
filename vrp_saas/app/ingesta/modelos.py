"""Contratos de la capa de ingesta: mapeo dinámico por empresa (JSON) y resultado de un lote.

El mapeo describe CÓMO leer una fuente concreta (InfoLog, SAP, WMS legacy, planilla de un cliente) y CÓMO
convertir cada registro al Modelo Canónico (CDM). Agregar una fuente nueva = escribir un JSON, no código.
"""
from __future__ import annotations

from datetime import date, datetime
from enum import Enum
from typing import Any, ClassVar, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.cdm import Pedido

ID_SEGURO = r"^[A-Za-z0-9_\-]{1,64}$"  # se usa en rutas de archivos: evita path traversal


class FormatoFuente(str, Enum):
    CSV = "csv"
    XLSX = "xlsx"
    ANCHO_FIJO = "ancho_fijo"
    XML = "xml"
    JSON = "json"


class TipoCampo(str, Enum):
    TEXTO = "texto"
    ENTERO = "entero"
    DECIMAL = "decimal"
    HORA = "hora"          # -> "HH:MM"
    LISTA = "lista"        # -> list[str]
    BOOLEANO = "booleano"


class _Base(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ColumnaAnchoFijo(_Base):
    nombre: str
    inicio: int = Field(..., ge=1, description="Posición 1-based, como en los layouts legacy")
    largo: int = Field(..., ge=1)


class OpcionesLector(_Base):
    encoding: str = "utf-8-sig"
    # CSV
    delimitador: Optional[str] = Field(None, description="None = autodetección")
    # CSV / XLSX: fila (1-based) con los encabezados; las anteriores se ignoran
    fila_encabezado: int = Field(1, ge=1)
    # XLSX
    hoja: Optional[str] = None
    # Ancho fijo
    columnas: list[ColumnaAnchoFijo] = Field(default_factory=list)
    lineas_a_omitir: int = Field(0, ge=0, description="Encabezados del archivo de ancho fijo")
    # XML / JSON
    registro: Optional[str] = Field(None, description="XML: ruta ElementTree (p.ej. './/Remito'); JSON: clave de la lista")
    lineas: Optional[str] = Field(None, description="Sub-ruta de líneas de cada registro (un registro por línea)")


class Campo(_Base):
    """Cómo obtener un valor canónico desde el registro de origen. Exactamente una de columna/plantilla/constante."""

    columna: Optional[str] = None
    plantilla: Optional[str] = Field(None, description="p.ej. '{CALLE} {ALTURA}, {LOCALIDAD}'")
    constante: Optional[Any] = None
    tipo: TipoCampo = TipoCampo.TEXTO
    requerido: bool = False
    defecto: Optional[Any] = None
    valores: Optional[dict[str, Any]] = Field(None, description="Tabla de traducción origen -> canónico")
    estricto: bool = Field(True, description="Con `valores`: un valor no listado es error (si no, pasa tal cual)")
    formatos_hora: list[str] = Field(default_factory=lambda: ["%H:%M", "%H:%M:%S", "%H%M", "%H.%M"])
    separador_decimal: str = Field(".", pattern=r"^[.,]$")
    separador_lista: str = ","
    mayusculas: bool = False

    @model_validator(mode="after")
    def _una_fuente(self) -> "Campo":
        if sum(x is not None for x in (self.columna, self.plantilla, self.constante)) != 1:
            raise ValueError("Cada campo necesita exactamente una de: columna, plantilla, constante")
        return self


class PoliticaDuplicados(str, Enum):
    IGNORAR = "IGNORAR"        # misma clave ya ingresada para la fecha: se omite (reenvío del mismo archivo)
    REEMPLAZAR = "REEMPLAZAR"  # la versión nueva reemplaza a la anterior (corrección en el sistema origen)
    CUARENTENA = "CUARENTENA"  # una versión distinta de una clave ya ingresada requiere revisión humana


class ConsolidacionConfig(_Base):
    activa: bool = True
    # Un nodo = mismo cliente, mismo punto, misma ventana, mismo rango térmico y misma clase de carga
    # (la clase evita juntar en una parada cargas que la matriz de incompatibilidad separaría).
    precision_coordenadas: int = Field(5, ge=3, le=7, description="Decimales: 5 ≈ 1 m")
    agrupar_lineas_mismo_contenedor: bool = True


class MapeoEmpresa(_Base):
    id: str = Field(..., pattern=ID_SEGURO)
    empresa_id: str
    descripcion: str = ""
    formato: FormatoFuente
    lector: OpcionesLector = Field(default_factory=OpcionesLector)
    campos: dict[str, Campo] = Field(..., description="Campos de cabecera del pedido (CDM Pedido)")
    lineas: dict[str, Campo] = Field(..., description="Campos de línea (CDM LineaPedido)")
    politica_duplicados: PoliticaDuplicados = PoliticaDuplicados.IGNORAR
    consolidacion: ConsolidacionConfig = Field(default_factory=ConsolidacionConfig)
    pais_geocodificacion: Optional[str] = Field("ar", description="Código ISO para acotar el geocodificador")

    CAMPOS_CABECERA: ClassVar[set[str]] = {"id", "cliente_id", "lat", "lon", "direccion", "zona_id", "ventana_inicio", "ventana_fin",
                       "tiempo_fijo_arribo_seg", "tags_requeridos", "clase_carga", "rango_termico",
                       "tiempo_max_en_transito_min", "prioridad"}
    CAMPOS_LINEA: ClassVar[set[str]] = {"tipo_contenedor_id", "cantidad", "peso_neto_kg"}

    @model_validator(mode="after")
    def _validar(self) -> "MapeoEmpresa":
        desconocidos = set(self.campos) - self.CAMPOS_CABECERA
        if desconocidos:
            raise ValueError(f"Campos de cabecera desconocidos: {sorted(desconocidos)}")
        desconocidos = set(self.lineas) - self.CAMPOS_LINEA
        if desconocidos:
            raise ValueError(f"Campos de línea desconocidos: {sorted(desconocidos)}")
        for obligatorio in ("id", "cliente_id"):
            if obligatorio not in self.campos:
                raise ValueError(f"El mapeo debe definir el campo '{obligatorio}'")
        if not ({"lat", "lon"} <= set(self.campos) or "direccion" in self.campos):
            raise ValueError("El mapeo debe definir lat+lon o direccion (para geocodificar)")
        for obligatorio in ("tipo_contenedor_id", "cantidad"):
            if obligatorio not in self.lineas:
                raise ValueError(f"El mapeo debe definir la línea '{obligatorio}'")
        if self.formato == FormatoFuente.ANCHO_FIJO and not self.lector.columnas:
            raise ValueError("Formato ancho_fijo requiere lector.columnas")
        if self.formato == FormatoFuente.XML and not self.lector.registro:
            raise ValueError("Formato xml requiere lector.registro")
        return self


# ---------------------------------------------------------------------------- resultado
class MotivoCuarentena(str, Enum):
    FORMATO_ARCHIVO_INVALIDO = "FORMATO_ARCHIVO_INVALIDO"
    CAMPO_REQUERIDO_FALTANTE = "CAMPO_REQUERIDO_FALTANTE"
    VALOR_INVALIDO = "VALOR_INVALIDO"
    VALOR_NO_MAPEADO = "VALOR_NO_MAPEADO"
    ATRIBUTOS_INCONSISTENTES = "ATRIBUTOS_INCONSISTENTES"
    VALIDACION_CDM = "VALIDACION_CDM"
    SIN_COORDENADAS = "SIN_COORDENADAS"
    GEOCODIFICACION_FALLIDA = "GEOCODIFICACION_FALLIDA"
    CONFLICTO_VERSION = "CONFLICTO_VERSION"


class FilaCuarentena(BaseModel):
    fila: Optional[int] = Field(None, description="Número de fila/registro en el origen (1-based)")
    clave_externa: Optional[str] = None
    motivo: MotivoCuarentena
    detalle: str
    datos: dict[str, Any] = Field(default_factory=dict, description="Registro crudo, para corregir y reenviar")


class Consolidacion(BaseModel):
    pedido_id: str
    remitos: list[str]


class EstadisticasGeocodificacion(BaseModel):
    con_coordenadas: int = 0
    cache: int = 0
    consultas: int = 0
    fallidas: int = 0


class ResultadoIngesta(BaseModel):
    lote_id: str
    empresa_id: str
    mapeo_id: str
    formato: FormatoFuente
    fecha_operacion: date
    recibido: datetime
    registros_leidos: int
    remitos_validos: int
    pedidos: list[Pedido] = Field(description="Pedidos CDM listos para optimizar (ya consolidados)")
    consolidaciones: list[Consolidacion] = Field(default_factory=list)
    duplicados_omitidos: list[str] = Field(default_factory=list)
    reemplazados: list[str] = Field(default_factory=list)
    cuarentena: list[FilaCuarentena] = Field(default_factory=list)
    geocodificacion: EstadisticasGeocodificacion = Field(default_factory=EstadisticasGeocodificacion)
    advertencias: list[str] = Field(default_factory=list)
