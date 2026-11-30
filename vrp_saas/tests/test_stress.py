"""Prueba de estrés end-to-end vía API REST + verificación independiente de TODAS las reglas duras."""
from fastapi.testclient import TestClient

from app.cdm import SolicitudOptimizacion, hhmm_a_seg
from app.main import app

cliente = TestClient(app)


def _optimizar(data: dict) -> dict:
    r = cliente.post("/api/v1/optimizar", json=data)
    assert r.status_code == 200, r.text
    return r.json()


def test_health():
    assert cliente.get("/health").json() == {"estado": "ok"}


def test_casos_esperados(stress_dict):
    res = _optimizar(stress_dict)
    rech = {r["pedido_id"]: r for r in res["rechazados"]}
    ruta_de = {p["pedido_id"]: r for r in res["rutas"] for p in r["paradas"]}

    assert res["estado_solver"] in ("ROUTING_SUCCESS", "ROUTING_OPTIMAL", "ROUTING_PARTIAL_SUCCESS_LOCAL_OPTIMUM_NOT_REACHED")
    # Conflicto horario municipal -> rechazado ANTES del solver.
    assert rech["P-009"]["codigo"] == "CONFLICTO_VENTANA_ZONA"
    assert rech["P-009"]["etapa"] == "PREPROCESAMIENTO"
    # Sin habilitación CUSTODIA y roll containers en zona de utilitarios sin rampa.
    assert rech["P-014"]["codigo"] == "SIN_VEHICULO_HABILITADO_TAGS"
    assert rech["P-017"]["codigo"] == "SIN_VEHICULO_CON_RAMPA"
    # Farmacéutico refrigerado: bi-temperatura, dentro del tiempo máximo en tránsito.
    assert ruta_de["P-006"]["vehiculo_id"] == "FRIO_BITEMP_01"
    # Químicos: sólo el semi con chofer habilitado.
    assert ruta_de["P-007"]["vehiculo_id"] == "SEMI_01"
    # Abasto: sólo el utilitario (PBT, altura, largo y PERMISO_ABASTO).
    assert ruta_de["P-008"]["vehiculo_id"] == "UTILITARIO_01"
    # Todo lo factible se rutea.
    assert set(rech) == {"P-009", "P-014", "P-017"}


def test_invariantes_reglas_duras(stress_dict):
    res = _optimizar(stress_dict)
    sol = SolicitudOptimizacion.model_validate(stress_dict)
    flota = {v.id: v for v in sol.flota}
    pedidos = {p.id: p for p in sol.pedidos}
    zonas = {z.id: z for z in sol.zonas}
    pares = {frozenset((r.clase_a, r.clase_b)): r for r in sol.reglas_incompatibilidad}
    factor = sol.configuracion.factor_seguridad_piso
    eps = 1e-6

    assert len(res["rutas"]) + 0 <= len(flota)
    for ruta in res["rutas"]:
        v = flota[ruta["vehiculo_id"]]
        u = ruta["uso_capacidad"]
        # Capacidades universales (piso con factor de seguridad 85 %).
        assert u["peso_kg"] <= v.capacidad_peso_kg + eps
        assert u["volumen_m3"] <= v.volumen_total_m3 + eps
        assert u["piso_m2"] <= v.piso_total_m2 * factor + eps
        # Bi-temperatura: capacidades independientes por compartimento.
        for rango, ur in u["por_rango_termico"].items():
            comp = v.compartimento(rango)
            assert comp is not None
            assert ur["volumen_m3"] <= comp.volumen_m3 + eps
            assert ur["piso_m2"] <= comp.superficie_piso_util_m2 * factor + eps
        # Matriz de incompatibilidad.
        clases = ruta["clases_carga"]
        for i, a in enumerate(clases):
            for b in clases[i + 1:]:
                regla = pares.get(frozenset((a, b)))
                if regla:
                    assert regla.permite_con_separacion_estanca and v.separacion_estanca, (ruta["vehiculo_id"], a, b)
        # Turno.
        assert hhmm_a_seg(ruta["salida"]) >= v.turno.inicio_seg
        assert hhmm_a_seg(ruta["regreso"]) <= v.turno.fin_seg

        for parada in ruta["paradas"]:
            p = pedidos[parada["pedido_id"]]
            zona = zonas.get(p.zona_id)
            # Tags (pedido ∪ zona) ⊆ (vehículo ∪ chofer).
            req = set(p.tags_requeridos) | (zona.tags_requeridos if zona else set())
            assert req <= v.tags_efectivos
            # Límites físicos de zona.
            if zona and zona.peso_bruto_max_vehiculo_kg:
                assert v.peso_bruto_total_kg <= zona.peso_bruto_max_vehiculo_kg
            if zona and zona.altura_max_m:
                assert v.altura_m <= zona.altura_max_m
            if zona and zona.largo_max_m:
                assert v.largo_m <= zona.largo_max_m
            # Ventana efectiva (cliente ∩ municipal) y descarga terminada dentro de la ventana municipal.
            ini, fin = parada["ventana_efectiva"].split("-")
            assert hhmm_a_seg(ini) <= hhmm_a_seg(parada["inicio_servicio"]) <= hhmm_a_seg(fin)
            if zona and zona.ventana_circulacion_municipal:
                assert hhmm_a_seg(parada["fin_servicio"]) <= zona.ventana_circulacion_municipal.fin_seg
            # Rango térmico y cadena de frío.
            assert p.rango_termico in v.rangos_termicos
            if p.tiempo_max_en_transito_min:
                assert parada["tiempo_en_transito_min"] <= p.tiempo_max_en_transito_min


def test_preprocesar_dry_run(stress_dict):
    r = cliente.post("/api/v1/preprocesar", json=stress_dict)
    assert r.status_code == 200
    body = r.json()
    elegibles = {a["pedido_id"]: a["vehiculos_permitidos"] for a in body["aceptados"]}
    assert elegibles["P-006"] == ["FRIO_BITEMP_01"]
    assert elegibles["P-007"] == ["SEMI_01"]
    assert elegibles["P-008"] == ["UTILITARIO_01"]
    # El semi (18,5 m) no puede entrar al microcentro.
    assert "SEMI_01" not in elegibles["P-010"]


def test_solicitud_invalida_devuelve_422(stress_dict):
    stress_dict["flota"][0]["deposito_inicio_id"] = "NO_EXISTE"
    assert cliente.post("/api/v1/optimizar", json=stress_dict).status_code == 422
