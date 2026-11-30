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
