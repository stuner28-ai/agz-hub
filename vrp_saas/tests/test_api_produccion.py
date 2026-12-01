"""Fase 4: API en modo producción (PostgreSQL + API keys + RLS + límites + entregas reales)."""
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from app.persistencia.db import BaseDatos
from app.persistencia.repos import RepoApiKeys, RepoEmpresas
from app.seguridad import EnlacesFirmados

from .conftest import RAIZ, pedido, solicitud_minima

EJ = RAIZ / "ejemplos"
A, B = "TENANT_LOGISTICA_DEMO", "OTRA"
TZ = ZoneInfo("America/Argentina/Buenos_Aires")


@pytest.fixture
def entorno(pg_limpia, monkeypatch):
    db = BaseDatos(pg_limpia["app"])
    empresas, keys = RepoEmpresas(db), RepoApiKeys(db)
    empresas.crear(A, "Demo", max_trabajos_concurrentes=2)
    empresas.crear(B, "Otra")
    claves = {
        "admin": keys.crear(A, "admin", ["admin"])[1],
        "operador": keys.crear(A, "op", ["operador"])[1],
        "lectura": keys.crear(A, "ro", ["lectura"])[1],
        "otra": keys.crear(B, "op-b", ["operador"])[1],
    }
    monkeypatch.setenv("VRP_DB_URL", pg_limpia["app"])
    monkeypatch.delenv("VRP_AUTH", raising=False)
    monkeypatch.setenv("VRP_SECRETO_ENLACES", "secreto-de-prueba")
    monkeypatch.setenv("VRP_WORKERS", "2")
    from app.main import app
    with TestClient(app) as c:
        yield {"c": c, "claves": claves, "db": db, "empresas": empresas, "app": app}
    db.cerrar()


def H(clave: str) -> dict:
    return {"Authorization": f"Bearer {clave}"}


def _esperar(c, url, h, timeout=90) -> dict:
    fin = time.time() + timeout
    while time.time() < fin:
        t = c.get(url, headers=h).json()
        if t["estado"] in ("COMPLETADO", "ERROR", "CANCELADO"):
            return t
        time.sleep(0.25)
    raise TimeoutError(url)


def _configurar(c, claves) -> None:
    op = json.loads((EJ / "config" / "empresas" / A / "operacion.json").read_text())
    op["configuracion"].update(tiempo_limite_seg=2, diagnostico_detallado=False)
    r = c.put("/api/v1/config/operacion", headers=H(claves["admin"]), json=op)
    assert r.status_code == 200 and r.json() == {"version": 1}
    mapeo = json.loads((EJ / "config" / "empresas" / A / "mapeos" / "wms_legacy.json").read_text())
    assert c.put("/api/v1/config/mapeos/wms_legacy", headers=H(claves["admin"]), json=mapeo).json() == {"version": 1}


# ------------------------------------------------------------------ autenticación y autorización
def test_autenticacion(entorno):
    c, k = entorno["c"], entorno["claves"]
    r = c.get("/api/v1/trabajos")
    assert r.status_code == 401 and r.headers["www-authenticate"] == "Bearer"
    assert c.get("/api/v1/trabajos", headers=H("vrp_noexiste_xxx")).status_code == 401
    assert c.get("/api/v1/trabajos", headers=H(k["operador"][:-1] + "Z")).status_code == 401  # secreto alterado
    # El header X-Empresa-Id ya no decide nada: la empresa sale de la clave.
    assert c.get("/api/v1/trabajos", headers={**H(k["otra"]), "X-Empresa-Id": A}).json() == []
    assert c.post("/api/v1/optimizar", json=solicitud_minima(empresa_id=A, pedidos=[pedido("P")])).status_code == 401


def test_roles(entorno):
    c, k = entorno["c"], entorno["claves"]
    sol = solicitud_minima(empresa_id=A, pedidos=[pedido("P")])
    assert c.post("/api/v1/trabajos", headers=H(k["lectura"]), json={"solicitud": sol}).status_code == 403
    assert c.put("/api/v1/config/operacion", headers=H(k["operador"]), json={}).status_code == 403
    assert c.get("/api/v1/admin/api-keys", headers=H(k["operador"])).status_code == 403
    assert len(c.get("/api/v1/admin/api-keys", headers=H(k["admin"])).json()) == 3  # sólo las de su empresa
    # Una empresa no puede pedir optimizaciones a nombre de otra.
    assert c.post("/api/v1/trabajos", headers=H(k["otra"]), json={"solicitud": sol}).status_code == 403


def test_revocacion_inmediata(entorno):
    c, k = entorno["c"], entorno["claves"]
    r = c.post("/api/v1/admin/api-keys", headers=H(k["admin"]), json={"nombre": "temporal", "roles": ["lectura"]})
    assert r.status_code == 201
    nueva = r.json()
    assert c.get("/api/v1/trabajos", headers=H(nueva["clave"])).status_code == 200
    assert c.delete(f"/api/v1/admin/api-keys/{nueva['id']}", headers=H(k["admin"])).status_code == 204
    assert c.get("/api/v1/trabajos", headers=H(nueva["clave"])).status_code == 401
    lista = c.get("/api/v1/admin/api-keys", headers=H(k["admin"])).json()
    assert all("clave" not in x and "hash" not in x for x in lista)  # nunca se devuelve el secreto


def test_configuracion_invalida(entorno):
    c, k = entorno["c"], entorno["claves"]
    r = c.put("/api/v1/config/operacion", headers=H(k["admin"]), json={"flota": "no es una lista"})
    assert r.status_code == 422
    mapeo = json.loads((EJ / "config" / "empresas" / A / "mapeos" / "wms_legacy.json").read_text())
    assert c.put("/api/v1/config/mapeos/otro_id", headers=H(k["admin"]), json=mapeo).status_code == 422


# ------------------------------------------------------------------ flujo completo + entregas reales
def test_flujo_produccion_y_entregas(entorno):
    c, k = entorno["c"], entorno["claves"]
    _configurar(c, k)
    with open(EJ / "archivos" / "remitos_wms_2026-12-02.txt", "rb") as f:
        r = c.post("/api/v1/ingesta/archivo", headers=H(k["operador"]), files={"archivo": ("w.txt", f)},
                   data={"mapeo_id": "wms_legacy", "fecha_operacion": "2026-12-02"})
    assert r.status_code == 200 and r.json()["remitos_validos"] == 8
    assert c.get("/api/v1/ingesta/pedidos", params={"fecha": "2026-12-02"}, headers=H(k["otra"])).json()[
        "pedidos"] == []  # aislamiento

    t = c.post("/api/v1/ingesta/optimizar", params={"fecha": "2026-12-02"}, headers=H(k["operador"])).json()
    url = t["url_estado"]
    t = _esperar(c, url, H(k["lectura"]))
    assert t["estado"] == "COMPLETADO", t.get("error")
    assert c.get(url, headers=H(k["otra"])).status_code == 404

    # Link firmado: abre el mapa sin credenciales; alterado o de otro trabajo, no.
    enlace = c.post(url + "/enlace-mapa", headers=H(k["lectura"])).json()
    assert c.get(enlace["url"]).status_code == 200
    assert c.get(enlace["url"][:-2] + "xx").status_code == 403
    assert c.get(url + "/mapa").status_code == 401

    # Entregas reales contra el plan: una a horario, una 30 min tarde, un rechazo.
    paradas = [p for ruta in t["resultado"]["rutas"] for p in ruta["paradas"]][:3]

    def hora(hhmm: str, mas_min: int = 0) -> str:
        h, m = map(int, hhmm.split(":"))
        return (datetime(2026, 12, 2, h, m, tzinfo=TZ) + timedelta(minutes=mas_min)).isoformat()

    entregas = [
        {"fecha": "2026-12-02", "pedido_id": paradas[0]["pedido_id"], "trabajo_id": t["trabajo_id"],
         "resultado": "ENTREGADO", "inicio_descarga_real": hora(paradas[0]["inicio_servicio"]),
         "fin_descarga_real": hora(paradas[0]["inicio_servicio"], 25)},
        {"fecha": "2026-12-02", "pedido_id": paradas[1]["pedido_id"], "trabajo_id": t["trabajo_id"],
         "resultado": "ENTREGADO", "llegada_real": hora(paradas[1]["inicio_servicio"], 30)},
        {"fecha": "2026-12-02", "pedido_id": paradas[2]["pedido_id"], "trabajo_id": t["trabajo_id"],
         "resultado": "RECHAZADO", "motivo": "Cliente cerrado"},
    ]
    r = c.post("/api/v1/entregas", headers=H(k["operador"]), json={"entregas": entregas})
    assert r.status_code == 200, r.text
    e0, e1, _ = r.json()
    assert e0["desvio_inicio_min"] == 0 and e0["dentro_ventana"] is True
    assert e0["descarga_real_min"] == 25 and e0["cliente_id"] == paradas[0]["cliente_id"]
    assert e1["desvio_inicio_min"] == 30
    # Reenviar la misma parada actualiza (idempotente por fecha + pedido), no duplica.
    assert c.post("/api/v1/entregas", headers=H(k["operador"]), json={"entregas": entregas[:1]}).status_code == 200
    res = c.get("/api/v1/entregas/resumen", params={"desde": "2026-12-02"}, headers=H(k["lectura"])).json()
    assert res["paradas"] == 3 and res["por_resultado"] == {"ENTREGADO": 2, "RECHAZADO": 1}
    assert res["desvio_medio_min"] == 15
    assert res["clientes_con_mas_exceso_de_descarga"][0]["cliente_id"] == paradas[0]["cliente_id"]
    otra = c.get("/api/v1/entregas/resumen", params={"desde": "2026-12-02"}, headers=H(k["otra"])).json()
    assert otra["paradas"] == 0

    # Validaciones de entrada
    mal = [{**entregas[2], "motivo": None}, {**entregas[0], "inicio_descarga_real": "2026-12-02T09:00:00"}]
    for e in mal:
        assert c.post("/api/v1/entregas", headers=H(k["operador"]), json={"entregas": [e]}).status_code == 422


# ------------------------------------------------------------------ límites del plan
def test_limites_del_plan(entorno, monkeypatch):
    c, k, emp = entorno["c"], entorno["claves"], entorno["empresas"]
    sol = solicitud_minima(empresa_id=A, pedidos=[pedido("P1"), pedido("P2", lat=-34.61)])
    emp.actualizar(A, max_tiempo_limite_seg=1)
    sol["configuracion"]["tiempo_limite_seg"] = 2
    r = c.post("/api/v1/trabajos", headers=H(k["operador"]), json={"solicitud": sol})
    assert r.status_code == 422 and "límite del plan" in r.json()["detail"]
    emp.actualizar(A, max_tiempo_limite_seg=120, max_pedidos_por_solicitud=1)
    assert c.post("/api/v1/trabajos", headers=H(k["operador"]), json={"solicitud": sol}).status_code == 422
    emp.actualizar(A, max_pedidos_por_solicitud=2000)
    monkeypatch.setenv("VRP_SINCRONO_MAX_PEDIDOS", "1")
    r = c.post("/api/v1/optimizar", headers=H(k["operador"]), json=sol)
    assert r.status_code == 413 and "/api/v1/trabajos" in r.json()["detail"]
    emp.actualizar(A, activa=False)
    entorno["app"].state.autenticador.invalidar()
    assert c.get("/api/v1/trabajos", headers=H(k["operador"])).status_code == 401  # empresa suspendida


# ------------------------------------------------------------------ operación
def test_salud_y_metricas(entorno):
    c = entorno["c"]
    r = c.get("/health/listo")
    assert r.status_code == 200 and r.json()["base_de_datos"] is True and r.json()["modo"] == "base_de_datos"
    assert r.headers["x-request-id"]
    assert c.get("/health", headers={"X-Request-ID": "abc"}).headers["x-request-id"] == "abc"
    m = c.get("/metrics").text
    assert "vrp_trabajos_total" in m and "vrp_ingesta_remitos_total" in m


def test_enlace_firmado_vence():
    e = EnlacesFirmados(b"s")
    token, _ = e.firmar("t1", A, timedelta(seconds=-1))
    assert e.verificar(token, "t1") is None
    token, _ = e.firmar("t1", A, timedelta(minutes=5))
    assert e.verificar(token, "t1") == A and e.verificar(token, "t2") is None
    assert EnlacesFirmados(b"otro").verificar(token, "t1") is None


def test_cli_admin(pg_limpia):
    env = {**os.environ, "VRP_DB_URL": pg_limpia["app"]}
    r = subprocess.run([sys.executable, "scripts/admin.py", "crear-empresa", "ACME", "ACME SA", "--max-concurrentes",
                        "3"], cwd=RAIZ, env=env, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    salida = json.loads(r.stdout)
    assert salida["api_key"].startswith("vrp_")
    r = subprocess.run([sys.executable, "scripts/admin.py", "importar-config", "ACME", "--desde",
                        str(EJ / "config")], cwd=RAIZ, env=env, capture_output=True, text=True)
    assert r.returncode == 0 and json.loads(r.stdout) == {"operacion": None, "mapeos": {}}  # no hay config ACME
    db = BaseDatos(pg_limpia["app"])
    try:
        reg = RepoApiKeys(db).por_prefijo(salida["api_key"].split("_")[1])
        assert reg["empresa_id"] == "ACME" and reg["roles"] == ["admin"]
        assert RepoEmpresas(db).obtener("ACME")["max_trabajos_concurrentes"] == 3
    finally:
        db.cerrar()
