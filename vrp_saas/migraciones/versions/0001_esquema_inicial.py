"""Esquema inicial multi-tenant + Row-Level Security.

Revision ID: 0001
Revises:
"""
import sqlalchemy as sa
from alembic import context, op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

Json = sa.JSON().with_variant(JSONB(), "postgresql")
Ts = sa.DateTime(timezone=True)
TABLAS_POR_EMPRESA = ["configuraciones", "remitos", "lotes_ingesta", "geocorrecciones", "trabajos", "entregas"]


def _empresa(pk: bool = False):
    return sa.Column("empresa_id", sa.String(64), sa.ForeignKey("empresas.id", ondelete="CASCADE",
                     name=None), nullable=False, primary_key=pk)


def upgrade():
    op.create_table(
        "empresas",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("nombre", sa.String(200), nullable=False),
        sa.Column("activa", sa.Boolean, nullable=False),
        sa.Column("zona_horaria", sa.String(64), nullable=False),
        sa.Column("max_trabajos_concurrentes", sa.Integer, nullable=False),
        sa.Column("max_pedidos_por_solicitud", sa.Integer, nullable=False),
        sa.Column("max_tiempo_limite_seg", sa.Integer, nullable=False),
        sa.Column("creada", Ts, nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_empresas"),
    )
    op.create_table(
        "api_keys",
        sa.Column("id", sa.String(32)),
        _empresa(),
        sa.Column("nombre", sa.String(200), nullable=False),
        sa.Column("prefijo", sa.String(16), nullable=False),
        sa.Column("hash", sa.String(64), nullable=False),
        sa.Column("roles", Json, nullable=False),
        sa.Column("creada", Ts, nullable=False),
        sa.Column("revocada", Ts),
        sa.Column("ultimo_uso", Ts),
        sa.PrimaryKeyConstraint("id", name="pk_api_keys"),
        sa.UniqueConstraint("prefijo", name="uq_api_keys_prefijo"),
    )
    op.create_table(
        "configuraciones",
        _empresa(),
        sa.Column("tipo", sa.String(16)),
        sa.Column("clave", sa.String(64)),
        sa.Column("version", sa.Integer),
        sa.Column("contenido", Json, nullable=False),
        sa.Column("creada", Ts, nullable=False),
        sa.Column("creada_por", sa.String(64)),
        sa.PrimaryKeyConstraint("empresa_id", "tipo", "clave", "version", name="pk_configuraciones"),
    )
    op.create_table(
        "remitos",
        _empresa(),
        sa.Column("fecha", sa.Date),
        sa.Column("clave", sa.String(128)),
        sa.Column("huella", sa.String(64), nullable=False),
        sa.Column("pedido", Json, nullable=False),
        sa.Column("lote_id", sa.String(32), nullable=False),
        sa.Column("actualizado", Ts, nullable=False),
        sa.PrimaryKeyConstraint("empresa_id", "fecha", "clave", name="pk_remitos"),
    )
    op.create_table(
        "lotes_ingesta",
        sa.Column("id", sa.String(32)),
        _empresa(),
        sa.Column("mapeo_id", sa.String(64), nullable=False),
        sa.Column("fecha", sa.Date, nullable=False),
        sa.Column("recibido", Ts, nullable=False),
        sa.Column("resumen", Json, nullable=False),
        sa.Column("cuarentena", Json, nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_lotes_ingesta"),
    )
    op.create_index("ix_lotes_ingesta_empresa_fecha", "lotes_ingesta", ["empresa_id", "fecha"])
    op.create_table(
        "geocache",
        sa.Column("clave", sa.String(500)),
        sa.Column("direccion", sa.Text),
        sa.Column("lat", sa.Float),
        sa.Column("lon", sa.Float),
        sa.Column("fuente", sa.String(32)),
        sa.Column("precision", sa.String(32)),
        sa.Column("actualizado", Ts, nullable=False),
        sa.PrimaryKeyConstraint("clave", name="pk_geocache"),
    )
    op.create_table(
        "geocorrecciones",
        _empresa(),
        sa.Column("clave", sa.String(500)),
        sa.Column("direccion", sa.Text),
        sa.Column("lat", sa.Float, nullable=False),
        sa.Column("lon", sa.Float, nullable=False),
        sa.Column("actualizado", Ts, nullable=False),
        sa.PrimaryKeyConstraint("empresa_id", "clave", name="pk_geocorrecciones"),
    )
    op.create_table(
        "trabajos",
        sa.Column("id", sa.String(32)),
        _empresa(),
        sa.Column("estado", sa.String(16), nullable=False),
        sa.Column("creado", Ts, nullable=False),
        sa.Column("iniciado", Ts),
        sa.Column("finalizado", Ts),
        sa.Column("tiempo_limite_seg", sa.Float, nullable=False),
        sa.Column("url_estado", sa.Text, nullable=False),
        sa.Column("webhook_url", sa.Text),
        sa.Column("webhook_entregado", sa.Boolean),
        sa.Column("error", sa.Text),
        sa.Column("solicitud", Json, nullable=False),
        sa.Column("resultado", Json),
        sa.Column("instancia", sa.String(64)),
        sa.Column("lease_hasta", Ts),
        sa.Column("intentos", sa.Integer, nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_trabajos"),
    )
    op.create_index("ix_trabajos_estado_creado", "trabajos", ["estado", "creado"])
    op.create_index("ix_trabajos_empresa_creado", "trabajos", ["empresa_id", "creado"])
    op.create_table(
        "entregas",
        sa.Column("id", sa.Integer, autoincrement=True),
        _empresa(),
        sa.Column("fecha", sa.Date, nullable=False),
        sa.Column("pedido_id", sa.String(128), nullable=False),
        sa.Column("cliente_id", sa.String(128)),
        sa.Column("trabajo_id", sa.String(32)),
        sa.Column("vehiculo_id", sa.String(64)),
        sa.Column("chofer_id", sa.String(64)),
        sa.Column("secuencia_real", sa.Integer),
        sa.Column("llegada_real", Ts),
        sa.Column("inicio_descarga_real", Ts),
        sa.Column("fin_descarga_real", Ts),
        sa.Column("resultado", sa.String(16), nullable=False),
        sa.Column("motivo", sa.Text),
        sa.Column("lat_real", sa.Float),
        sa.Column("lon_real", sa.Float),
        sa.Column("inicio_planificado", sa.String(5)),
        sa.Column("ventana_planificada", sa.String(11)),
        sa.Column("dentro_ventana", sa.Boolean),
        sa.Column("desvio_inicio_min", sa.Float),
        sa.Column("descarga_planificada_min", sa.Float),
        sa.Column("descarga_real_min", sa.Float),
        sa.Column("registrado", Ts, nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_entregas"),
        sa.UniqueConstraint("empresa_id", "fecha", "pedido_id", name="uq_entregas_empresa_fecha_pedido"),
    )

    if op.get_bind().dialect.name != "postgresql":
        return
    for t in TABLAS_POR_EMPRESA:
        op.execute(f"ALTER TABLE {t} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {t} FORCE ROW LEVEL SECURITY")  # también aplica al dueño de la tabla
        op.execute(f"""
            CREATE POLICY aislamiento_empresa ON {t}
            USING (empresa_id = current_setting('app.empresa_id', true)
                   OR current_setting('app.rol', true) = 'sistema')
            WITH CHECK (empresa_id = current_setting('app.empresa_id', true)
                        OR current_setting('app.rol', true) = 'sistema')""")
    rol = context.get_x_argument(as_dictionary=True).get("rol_app", "vrp_app")
    if not rol.replace("_", "").isalnum():
        raise ValueError(f"rol_app inválido: {rol!r}")
    op.execute(f"""
        DO $$ BEGIN
          IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{rol}') THEN
            GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {rol};
            GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {rol};
          END IF;
        END $$""")


def downgrade():
    for t in ["entregas", "trabajos", "geocorrecciones", "geocache", "lotes_ingesta", "remitos",
              "configuraciones", "api_keys", "empresas"]:
        op.drop_table(t)
