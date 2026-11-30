"""Optimización asíncrona: 202 + polling, aislamiento por tenant, cancelación y webhook firmado."""
import hashlib
import hmac
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from fastapi.testclient import TestClient

from app.main import app

H = {"X-Empresa-Id": "TENANT_LOGISTICA_DEMO"}


@pytest.fixture(scope="module")
def cliente():
    with TestClient(app) as c:  # dispara el lifespan -> pool de procesos
        yield c


def _esperar(cliente, url: str, headers=H, timeout=90) -> dict:
    fin = time.time() + timeout
    while time.time() < fin:
        t = cliente.get(url, headers=headers).json()
        if t["estado"] in ("COMPLETADO", "ERROR", "CANCELADO"):
            return t
        time.sleep(0.25)
    raise TimeoutError(url)


def test_trabajo_completo(cliente, stress_dict):
    stress_dict["configuracion"]["tiempo_limite_seg"] = 2
    r = cliente.post("/api/v1/trabajos", json={"solicitud": stress_dict}, headers=H)
    assert r.status_code == 202
    t = r.json()
    assert t["estado"] == "PENDIENTE" and t["resultado"] is None
    assert r.headers["Location"] == t["url_estado"]
    final = _esperar(cliente, t["url_estado"])
    assert final["estado"] == "COMPLETADO", final.get("error")
    assert final["iniciado"] <= final["finalizado"]
    assert final["resultado"]["resumen"]["pedidos_ruteados"] == 15
    sin = cliente.get(t["url_estado"], params={"incluir_resultado": False}, headers=H).json()
    assert sin["resultado"] is None
    listado = cliente.get("/api/v1/trabajos", headers=H).json()
    assert t["trabajo_id"] in [x["trabajo_id"] for x in listado]


def test_aislamiento_por_tenant(cliente, stress_dict):
    r = cliente.post("/api/v1/trabajos", json={"solicitud": stress_dict}, headers={"X-Empresa-Id": "OTRA"})
    assert r.status_code == 403
    stress_dict["configuracion"]["tiempo_limite_seg"] = 1
    t = cliente.post("/api/v1/trabajos", json={"solicitud": stress_dict}, headers=H).json()
    otra = {"X-Empresa-Id": "OTRA"}
    assert cliente.get(t["url_estado"], headers=otra).status_code == 404
    assert cliente.delete(t["url_estado"], headers=otra).status_code == 404
    assert t["trabajo_id"] not in [x["trabajo_id"] for x in cliente.get("/api/v1/trabajos", headers=otra).json()]
    assert cliente.get(t["url_estado"]).status_code == 422  # header obligatorio
    _esperar(cliente, t["url_estado"])


def test_cancelacion_de_pendiente_y_409_en_proceso(cliente, stress_dict):
    stress_dict["configuracion"]["tiempo_limite_seg"] = 3
    workers = app.state.gestor_trabajos.workers
    # Saturar el pool para que el último quede PENDIENTE.
    ids = [cliente.post("/api/v1/trabajos", json={"solicitud": stress_dict}, headers=H).json()
           for _ in range(workers + 1)]
    ultimo = ids[-1]
    assert cliente.delete(ultimo["url_estado"], headers=H).status_code == 204
    assert _esperar(cliente, ultimo["url_estado"])["estado"] == "CANCELADO"
    time.sleep(1.5)  # el primero ya está corriendo
    assert cliente.delete(ids[0]["url_estado"], headers=H).status_code == 409
    for t in ids[:-1]:
        assert _esperar(cliente, t["url_estado"])["estado"] == "COMPLETADO"


def test_webhook_firmado(cliente, stress_dict):
    recibidos = []

    class Receptor(BaseHTTPRequestHandler):
        def do_POST(self):
            cuerpo = self.rfile.read(int(self.headers["Content-Length"]))
            recibidos.append((self.headers, cuerpo))  # Message: case-insensitive
            self.send_response(204)
            self.end_headers()

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), Receptor)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    gestor = app.state.gestor_trabajos
    gestor.secreto = "s3creto"
    try:
        stress_dict["configuracion"]["tiempo_limite_seg"] = 1
        t = cliente.post("/api/v1/trabajos", headers=H, json={
            "solicitud": stress_dict, "webhook_url": f"http://127.0.0.1:{srv.server_port}/vrp"}).json()
        _esperar(cliente, t["url_estado"])
        fin = time.time() + 10
        while not recibidos and time.time() < fin:
            time.sleep(0.1)
        headers, cuerpo = recibidos[0]
        firma = "sha256=" + hmac.new(b"s3creto", cuerpo, hashlib.sha256).hexdigest()
        assert headers["X-VRP-Firma"] == firma
        aviso = json.loads(cuerpo)
        assert aviso["trabajo_id"] == t["trabajo_id"] and aviso["estado"] == "COMPLETADO"
        assert aviso["resumen"]["pedidos_ruteados"] == 15
        fin = time.time() + 5
        while time.time() < fin and not cliente.get(t["url_estado"], headers=H).json().get("webhook_entregado"):
            time.sleep(0.1)
        assert cliente.get(t["url_estado"], headers=H).json()["webhook_entregado"] is True
    finally:
        gestor.secreto = None
        srv.shutdown()


def test_webhook_url_invalida_es_422(cliente, stress_dict):
    r = cliente.post("/api/v1/trabajos", headers=H, json={"solicitud": stress_dict, "webhook_url": "ftp://x/y"})
    assert r.status_code == 422


def test_contrato_asincrono_igual_al_sincrono(cliente, stress_dict):
    """El resultado del trabajo debe tener exactamente las mismas claves que /optimizar (incluidos los None)."""
    stress_dict["configuracion"]["tiempo_limite_seg"] = 1
    sinc = cliente.post("/api/v1/optimizar", json=stress_dict).json()
    t = cliente.post("/api/v1/trabajos", json={"solicitud": stress_dict}, headers=H).json()
    asinc = _esperar(cliente, t["url_estado"])["resultado"]

    def claves(o, pref=""):
        if isinstance(o, dict):
            return {f"{pref}.{k}" for k in o} | {c for k, v in o.items() for c in claves(v, f"{pref}.{k}")}
        if isinstance(o, list) and o:
            return claves(o[0], pref + "[]")
        return set()

    assert claves(asinc) == claves(sinc)
