import copy
import json
import sys
from pathlib import Path

import pytest

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ))

RUTA_STRESS = RAIZ / "tests" / "datos" / "stress_test.json"


@pytest.fixture
def stress_dict() -> dict:
    data = json.loads(RUTA_STRESS.read_text(encoding="utf-8"))
    data["configuracion"]["tiempo_limite_seg"] = 3
    return data


def solicitud_minima(**overrides) -> dict:
    """Escenario base pequeño para tests unitarios de reglas individuales."""
    base = {
        "empresa_id": "T_TEST",
        "catalogo_contenedores": [
            {"id": "PALLET", "nombre": "Pallet", "largo_cm": 120, "ancho_cm": 100, "alto_cm": 150,
             "peso_tara_kg": 25, "tiempo_servicio_por_unidad_seg": 60},
            {"id": "CAJA", "nombre": "Caja", "largo_cm": 40, "ancho_cm": 30, "alto_cm": 30,
             "peso_tara_kg": 0.5, "apilable": True, "factor_apilabilidad": 5},
        ],
        "depositos": [{"id": "D1", "nombre": "CD", "ubicacion": {"lat": -34.65, "lon": -58.42}}],
        "flota": [vehiculo("V1")],
        "pedidos": [],
        "configuracion": {"tiempo_limite_seg": 1, "velocidad_promedio_kmh": 30, "factor_circuidad": 1.3},
    }
    base.update(copy.deepcopy(overrides))
    return base


def vehiculo(vid: str, **kw) -> dict:
    v = {
        "id": vid, "deposito_inicio_id": "D1", "capacidad_peso_kg": 10000,
        "compartimentos": [{"id": "C", "rango_termico": "AMBIENTE", "volumen_m3": 40, "superficie_piso_util_m2": 15}],
        "peso_bruto_total_kg": 15000, "altura_m": 3.5, "largo_m": 9,
        "turno": {"inicio": "06:00", "fin": "20:00"},
        "costo_fijo": 1000, "costo_por_km": 100, "costo_por_hora": 0,
    }
    v.update(kw)
    return v


def pedido(pid: str, lat: float = -34.60, lon: float = -58.40, **kw) -> dict:
    p = {
        "id": pid, "cliente_id": f"CLI_{pid}", "ubicacion": {"lat": lat, "lon": lon},
        "lineas": [{"tipo_contenedor_id": "PALLET", "cantidad": 1, "peso_neto_kg": 100}],
    }
    p.update(kw)
    return p


# ------------------------------------------------------------------ PostgreSQL (Fase 4)
import os  # noqa: E402
import subprocess  # noqa: E402
import uuid  # noqa: E402

PG_ADMIN = os.getenv("VRP_TEST_PG_ADMIN_URL", "postgresql+psycopg://postgres@/postgres?host=/tmp&port=5433")


def _pg_admin():
    from sqlalchemy import create_engine
    return create_engine(PG_ADMIN, isolation_level="AUTOCOMMIT")


@pytest.fixture(scope="session")
def pg_url():
    """Base temporal migrada con Alembic; la app se conecta como `vrp_app` (sin superusuario: RLS aplica)."""
    from sqlalchemy import text
    try:
        admin = _pg_admin()
        with admin.connect() as c:
            c.execute(text("SELECT 1"))
    except Exception as e:
        pytest.skip(f"PostgreSQL no disponible ({type(e).__name__}); definir VRP_TEST_PG_ADMIN_URL")
    nombre = f"vrp_test_{uuid.uuid4().hex[:8]}"
    with admin.connect() as c:
        c.execute(text(f"CREATE DATABASE {nombre}"))
        c.execute(text("DO $$BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='vrp_app') THEN "
                       "CREATE ROLE vrp_app LOGIN PASSWORD 'vrp_app' NOSUPERUSER; END IF; END$$"))
    from sqlalchemy.engine import make_url
    u = make_url(PG_ADMIN).set(database=nombre)
    url_duenio = u.render_as_string(hide_password=False)
    url_app = u.set(username="vrp_app", password="vrp_app").render_as_string(hide_password=False)
    r = subprocess.run(["alembic", "-x", f"url={url_duenio}", "upgrade", "head"], cwd=RAIZ, capture_output=True,
                       text=True)
    assert r.returncode == 0, r.stderr
    yield {"app": url_app, "duenio": url_duenio, "nombre": nombre}
    with admin.connect() as c:
        c.execute(text(f"DROP DATABASE IF EXISTS {nombre} WITH (FORCE)"))


@pytest.fixture
def pg_limpia(pg_url):
    """Vacía todas las tablas antes de cada test (como dueño, que puede TRUNCATE)."""
    from sqlalchemy import create_engine, text
    e = create_engine(pg_url["duenio"])
    with e.begin() as c:
        c.execute(text("TRUNCATE empresas, api_keys, configuraciones, remitos, lotes_ingesta, geocache, "
                       "geocorrecciones, trabajos, entregas RESTART IDENTITY CASCADE"))
    e.dispose()
    return pg_url
