"""Visualización: GeoJSON, mapa HTML (incluida la protección contra inyección de scripts) y endpoints."""
import json
import re
import time

import pytest
from fastapi.testclient import TestClient

from app.cdm import SolicitudOptimizacion
from app.main import app
from app.mapa import resultado_a_geojson, resultado_a_html
from app.solver import MotorRuteo

from .conftest import pedido, solicitud_minima

H = {"X-Empresa-Id": "TENANT_LOGISTICA_DEMO"}


@pytest.fixture(scope="module")
def resultado_stress():
    import json as _j
    from .conftest import RUTA_STRESS
    d = _j.loads(RUTA_STRESS.read_text(encoding="utf-8"))
    d["configuracion"].update(tiempo_limite_seg=2, incluir_geometria=True)
    return MotorRuteo().optimizar(SolicitudOptimizacion.model_validate(d))


def _por_tipo(gj):
    out = {}
    for f in gj["features"]:
        out.setdefault(f["properties"]["tipo"], []).append(f)
    return out


def test_geojson_completo_y_consistente(resultado_stress):
    res = resultado_stress
    gj = resultado_a_geojson(res)
    assert gj["type"] == "FeatureCollection"
    t = _por_tipo(gj)
    assert len(t["deposito"]) == 1
    assert len(t["ruta"]) == len(res.rutas) == res.resumen.viajes
    assert len(t["parada"]) == res.resumen.pedidos_ruteados
    assert {f["properties"]["pedido_id"] for f in t["rechazado"]} == {"P-009", "P-014", "P-017"}
    # Un color por vehículo físico: los viajes del mismo vehículo comparten color.
    colores = {}
    for f in t["ruta"]:
        colores.setdefault(f["properties"]["vehiculo_id"], set()).add(f["properties"]["color"])
    assert all(len(c) == 1 for c in colores.values())
    assert len({next(iter(c)) for c in colores.values()}) == len(colores)
    # Cada trazado arranca y termina en el depósito; coordenadas en orden GeoJSON [lon, lat].
    dep = t["deposito"][0]["geometry"]["coordinates"]
    for f in t["ruta"]:
        c = f["geometry"]["coordinates"]
        assert c[0] == dep and c[-1] == dep and -59 < c[1][0] < -58 and -35 < c[1][1] < -34
    json.dumps(gj)  # serializable


def test_geojson_sin_geometria_usa_lineas_rectas():
    d = solicitud_minima(pedidos=[pedido("P1"), pedido("P2", lat=-34.62)])
    res = MotorRuteo().optimizar(SolicitudOptimizacion.model_validate(d))
    assert res.rutas[0].geometria is None
    ruta = _por_tipo(resultado_a_geojson(res))["ruta"][0]
    assert ruta["properties"]["trazado"] == "LINEA_RECTA"
    assert len(ruta["geometry"]["coordinates"]) == len(res.rutas[0].paradas) + 2


def test_html_no_permite_inyeccion_de_scripts():
    malicioso = '</script><script>alert("xss")</script><img src=x onerror=alert(1)>'
    d = solicitud_minima(empresa_id="T<b>", pedidos=[
        pedido(malicioso, cliente_id=malicioso),
        pedido("RECH" + malicioso, lineas=[{"tipo_contenedor_id": "NO_EXISTE", "cantidad": 1}]),
    ])
    html = resultado_a_html(MotorRuteo().optimizar(SolicitudOptimizacion.model_validate(d)), titulo=malicioso)
    assert "<script>alert" not in html and "<img src=x" not in html and "</script><script>" not in html
    assert len(re.findall(r"<script", html)) == 4  # 2 JSON + leaflet + app: ninguno inyectado
    # El contenido sigue presente (escapado) y es JSON válido al decodificar.
    datos = re.search(r'<script type="application/json" id="datos">(.*?)</script>', html, re.S).group(1)
    gj = json.loads(datos)
    assert any(f["properties"].get("pedido_id") == malicioso for f in gj["features"])


def test_html_estructura(resultado_stress):
    html = resultado_a_html(resultado_stress, "Plan demo")
    assert html.startswith("<!doctype html>") and "<title>Plan demo</title>" in html
    assert "cdnjs.cloudflare.com/ajax/libs/leaflet/1.9.4/leaflet.min.js" in html
    assert 'name="viewport"' in html


def test_tiles_configurables(monkeypatch, resultado_stress):
    monkeypatch.setenv("VRP_MAPA_TILES_URL", "https://tiles.empresa.local/{z}/{x}/{y}.png")
    assert "tiles.empresa.local" in resultado_a_html(resultado_stress)


# ------------------------------------------------------------------ endpoints
@pytest.fixture(scope="module")
def cliente():
    with TestClient(app) as c:
        yield c


def test_endpoints_sincronos(cliente, stress_dict):
    stress_dict["configuracion"]["tiempo_limite_seg"] = 1
    r = cliente.post("/api/v1/mapa", json=stress_dict)
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    assert "leaflet" in r.text
    gj = cliente.post("/api/v1/geojson", json=stress_dict).json()
    assert all(f["properties"].get("trazado") for f in gj["features"] if f["properties"]["tipo"] == "ruta")


def test_endpoints_de_trabajo(cliente, stress_dict):
    stress_dict["configuracion"]["tiempo_limite_seg"] = 1
    t = cliente.post("/api/v1/trabajos", json={"solicitud": stress_dict}, headers=H).json()
    url = t["url_estado"]
    pronto = cliente.get(url + "/mapa", params={"empresa_id": "TENANT_LOGISTICA_DEMO"})
    assert pronto.status_code in (409, 200)  # 409 mientras no está COMPLETADO
    fin = time.time() + 60
    while cliente.get(url, headers=H).json()["estado"] != "COMPLETADO" and time.time() < fin:
        time.sleep(0.25)
    # El navegador no puede enviar headers: el mapa acepta ?empresa_id=.
    r = cliente.get(url + "/mapa", params={"empresa_id": "TENANT_LOGISTICA_DEMO"})
    assert r.status_code == 200 and "leaflet" in r.text
    assert cliente.get(url + "/geojson", headers=H).json()["type"] == "FeatureCollection"
    assert cliente.get(url + "/mapa", params={"empresa_id": "OTRA"}).status_code == 404
    assert cliente.get(url + "/geojson").status_code == 422
