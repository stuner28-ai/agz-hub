"""Esquema relacional (SQLAlchemy Core). La migración Alembic 0001 lo crea explícitamente; un test verifica que
la base migrada y este metadata no difieran.

Tablas por empresa (con Row-Level Security en PostgreSQL): configuraciones, remitos, lotes_ingesta,
geocorrecciones, trabajos, entregas. Globales: empresas, api_keys, geocache.
"""
from __future__ import annotations

from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB

metadata = MetaData(naming_convention={
    "pk": "pk_%(table_name)s", "fk": "fk_%(table_name)s_%(column_0_name)s",
    "ix": "ix_%(table_name)s_%(column_0_name)s", "uq": "uq_%(table_name)s_%(column_0_name)s",
})
Json = JSON().with_variant(JSONB(), "postgresql")
Ts = DateTime(timezone=True)


def _empresa_fk(pk: bool = False) -> Column:
    return Column("empresa_id", String(64), ForeignKey("empresas.id", ondelete="CASCADE"), nullable=False,
                  primary_key=pk)


empresas = Table(
    "empresas", metadata,
    Column("id", String(64), primary_key=True),
    Column("nombre", String(200), nullable=False),
    Column("activa", Boolean, nullable=False, default=True),
    Column("zona_horaria", String(64), nullable=False, default="America/Argentina/Buenos_Aires"),
    # Límites del plan contratado
    Column("max_trabajos_concurrentes", Integer, nullable=False, default=2),
    Column("max_pedidos_por_solicitud", Integer, nullable=False, default=2000),
    Column("max_tiempo_limite_seg", Integer, nullable=False, default=120),
    Column("creada", Ts, nullable=False),
)

api_keys = Table(
    "api_keys", metadata,
    Column("id", String(32), primary_key=True),
    _empresa_fk(),
    Column("nombre", String(200), nullable=False),
    Column("prefijo", String(16), nullable=False, unique=True),
    Column("hash", String(64), nullable=False),         # sha256 de la clave completa (la clave nunca se guarda)
    Column("roles", Json, nullable=False),
    Column("creada", Ts, nullable=False),
    Column("revocada", Ts),
    Column("ultimo_uso", Ts),
)

configuraciones = Table(  # versionadas: nunca se pisa una versión, se agrega otra
    "configuraciones", metadata,
    _empresa_fk(pk=True),
    Column("tipo", String(16), primary_key=True),        # operacion | mapeo
    Column("clave", String(64), primary_key=True),       # 'operacion' o el id del mapeo
    Column("version", Integer, primary_key=True),
    Column("contenido", Json, nullable=False),
    Column("creada", Ts, nullable=False),
    Column("creada_por", String(64)),
)

remitos = Table(
    "remitos", metadata,
    _empresa_fk(pk=True),
    Column("fecha", Date, primary_key=True),
    Column("clave", String(128), primary_key=True),
    Column("huella", String(64), nullable=False),
    Column("pedido", Json, nullable=False),
    Column("lote_id", String(32), nullable=False),
    Column("actualizado", Ts, nullable=False),
)

lotes_ingesta = Table(
    "lotes_ingesta", metadata,
    Column("id", String(32), primary_key=True),
    _empresa_fk(),
    Column("mapeo_id", String(64), nullable=False),
    Column("fecha", Date, nullable=False),
    Column("recibido", Ts, nullable=False),
    Column("resumen", Json, nullable=False),
    Column("cuarentena", Json, nullable=False),
    Index("ix_lotes_ingesta_empresa_fecha", "empresa_id", "fecha"),
)

geocache = Table(  # global: dirección pública -> coordenadas
    "geocache", metadata,
    Column("clave", String(500), primary_key=True),
    Column("direccion", Text),
    Column("lat", Float),
    Column("lon", Float),
    Column("fuente", String(32)),
    Column("precision", String(32)),
    Column("actualizado", Ts, nullable=False),
)

geocorrecciones = Table(
    "geocorrecciones", metadata,
    _empresa_fk(pk=True),
    Column("clave", String(500), primary_key=True),
    Column("direccion", Text),
    Column("lat", Float, nullable=False),
    Column("lon", Float, nullable=False),
    Column("actualizado", Ts, nullable=False),
)

trabajos = Table(
    "trabajos", metadata,
    Column("id", String(32), primary_key=True),
    _empresa_fk(),
    Column("estado", String(16), nullable=False),
    Column("creado", Ts, nullable=False),
    Column("iniciado", Ts),
    Column("finalizado", Ts),
    Column("tiempo_limite_seg", Float, nullable=False),
    Column("url_estado", Text, nullable=False),
    Column("webhook_url", Text),
    Column("webhook_entregado", Boolean),
    Column("error", Text),
    Column("solicitud", Json, nullable=False),
    Column("resultado", Json),
    # Cola distribuida: qué instancia lo tiene y hasta cuándo (si vence, otra instancia lo retoma)
    Column("instancia", String(64)),
    Column("lease_hasta", Ts),
    Column("intentos", Integer, nullable=False, default=0),
    Index("ix_trabajos_estado_creado", "estado", "creado"),
    Index("ix_trabajos_empresa_creado", "empresa_id", "creado"),
)

entregas = Table(  # Resultados reales de entrega: materia prima del aprendizaje (Fase 5, ROADMAP.md)
    "entregas", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    _empresa_fk(),
    Column("fecha", Date, nullable=False),
    Column("pedido_id", String(128), nullable=False),
    Column("cliente_id", String(128)),
    Column("trabajo_id", String(32)),
    Column("vehiculo_id", String(64)),
    Column("chofer_id", String(64)),
    Column("secuencia_real", Integer),
    Column("llegada_real", Ts),
    Column("inicio_descarga_real", Ts),
    Column("fin_descarga_real", Ts),
    Column("resultado", String(16), nullable=False),
    Column("motivo", Text),
    Column("lat_real", Float),
    Column("lon_real", Float),
    # Comparación contra el plan (si se informó trabajo_id): base para medir y aprender
    Column("inicio_planificado", String(5)),
    Column("ventana_planificada", String(11)),
    Column("dentro_ventana", Boolean),
    Column("desvio_inicio_min", Float),
    Column("descarga_planificada_min", Float),
    Column("descarga_real_min", Float),
    Column("registrado", Ts, nullable=False),
    UniqueConstraint("empresa_id", "fecha", "pedido_id", name="uq_entregas_empresa_fecha_pedido"),
)

TABLAS_POR_EMPRESA = ["configuraciones", "remitos", "lotes_ingesta", "geocorrecciones", "trabajos", "entregas"]
