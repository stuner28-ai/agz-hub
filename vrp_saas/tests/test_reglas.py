"""Tests unitarios: cada regla dura se prueba aislada, en un escenario donde DEBE activarse."""
import pytest
from pydantic import ValidationError

from app.cdm import CodigoRechazo, ModoHuellaPiso, SolicitudOptimizacion, TipoContenedor
from app.preprocesamiento import calcular_consumo, preprocesar
from app.solver import MotorRuteo

from .conftest import pedido, solicitud_minima, vehiculo


def resolver(d: dict):
    return MotorRuteo().optimizar(SolicitudOptimizacion.model_validate(d))


def codigos(res) -> dict[str, CodigoRechazo]:
    return {r.pedido_id: r.codigo for r in res.rechazados}


def vehiculo_de(res, pedido_id: str):
    return next((r.vehiculo_id for r in res.rutas for p in r.paradas if p.pedido_id == pedido_id), None)


# ------------------------------------------------------------------ consumos universales
def _consumo_7_cajas_2_pallets(modo: ModoHuellaPiso):
    # 7 cajas en dos líneas del mismo tipo: las posiciones se cuentan por tipo, no por línea.
    sol = SolicitudOptimizacion.model_validate(solicitud_minima(pedidos=[pedido(
        "P1", lineas=[{"tipo_contenedor_id": "CAJA", "cantidad": 4, "peso_neto_kg": 30},
                      {"tipo_contenedor_id": "CAJA", "cantidad": 3, "peso_neto_kg": 20},
                      {"tipo_contenedor_id": "PALLET", "cantidad": 2, "peso_neto_kg": 400}])]))
    cat = {c.id: c for c in sol.catalogo_contenedores}
    return calcular_consumo(sol.pedidos[0], cat, 300, modo)


def test_consumos_universales():
    c = _consumo_7_cajas_2_pallets(ModoHuellaPiso.POSICIONES_ENTERAS)
    assert c.peso_kg == pytest.approx(50 + 7 * 0.5 + 400 + 2 * 25)
    assert c.volumen_m3 == pytest.approx(7 * 0.036 + 2 * 1.8)
    assert c.tiempo_servicio_seg == 300 + 2 * 60


def test_huella_de_piso_posiciones_enteras_vs_fraccional():
    # Cajas apilables x5: 7 cajas = ceil(7/5) = 2 posiciones de 0,12 m2.
    assert _consumo_7_cajas_2_pallets(ModoHuellaPiso.POSICIONES_ENTERAS).piso_nominal_m2 == pytest.approx(
        2 * 0.12 + 2 * 1.2)
    assert _consumo_7_cajas_2_pallets(ModoHuellaPiso.FRACCIONAL).piso_nominal_m2 == pytest.approx(
        7 * 0.12 / 5 + 2 * 1.2)


def test_alto_interno_limita_niveles_de_apilado():
    c = _consumo_7_cajas_2_pallets(ModoHuellaPiso.POSICIONES_ENTERAS)
    # Caja de 30 cm y pallet de 150 cm. Con 0,95 m de alto entran 3 cajas de alto, pero el pallet no.
    assert c.piso_m2(0.95) is None
    # Con 1,60 m: 5 niveles de cajas (tope del factor) y el pallet de pie.
    assert c.piso_m2(1.60) == pytest.approx(2 * 0.12 + 2 * 1.2)


def test_alto_interno_en_el_ruteo():
    # Furgón bajo (1,0 m): las cajas sólo apilan 3 -> 10 cajas ocupan 4 posiciones en vez de 2.
    furgon = vehiculo("FURGON", compartimentos=[
        {"id": "C", "rango_termico": "AMBIENTE", "volumen_m3": 6, "superficie_piso_util_m2": 4, "alto_interno_m": 1.0}])
    d = solicitud_minima(flota=[furgon], pedidos=[
        pedido("CAJAS", lineas=[{"tipo_contenedor_id": "CAJA", "cantidad": 10}]),
        pedido("PALLET", lat=-34.61),
    ])
    res = resolver(d)
    assert codigos(res) == {"PALLET": CodigoRechazo.EXCEDE_ALTURA_INTERNA}
    assert res.rutas[0].paradas[0].piso_m2 == pytest.approx(4 * 0.12)


def test_contenedor_no_apilable_ignora_factor():
    t = TipoContenedor(id="X", nombre="x", largo_cm=100, ancho_cm=100, alto_cm=100,
                       apilable=False, factor_apilabilidad=4)
    assert t.niveles_efectivos == 1


def test_factor_seguridad_piso_85():
    # 15 m2 * 0.85 = 12.75 m2 -> 10 pallets (12 m2) entran, 11 (13.2 m2) no.
    d = solicitud_minima(pedidos=[pedido("P1", lineas=[{"tipo_contenedor_id": "PALLET", "cantidad": 11}])])
    assert codigos(resolver(d))["P1"] == CodigoRechazo.EXCEDE_CAPACIDAD_VEHICULO
    d["pedidos"][0]["lineas"][0]["cantidad"] = 10
    assert not resolver(d).rechazados


# ------------------------------------------------------------------ ventanas y zonas
def test_conflicto_ventana_zona_se_rechaza_antes_del_solver():
    d = solicitud_minima(
        zonas=[{"id": "Z", "nombre": "Centro", "ventana_circulacion_municipal": {"inicio": "06:00", "fin": "10:00"}}],
        pedidos=[pedido("P1", zona_id="Z", ventana={"inicio": "14:00", "fin": "18:00"})],
    )
    prob = preprocesar(SolicitudOptimizacion.model_validate(d))
    assert not prob.nodos
    assert prob.rechazados[0].codigo == CodigoRechazo.CONFLICTO_VENTANA_ZONA


def test_ventana_efectiva_es_la_interseccion():
    d = solicitud_minima(
        zonas=[{"id": "Z", "nombre": "Centro", "ventana_circulacion_municipal": {"inicio": "06:00", "fin": "10:00"}}],
        pedidos=[pedido("P1", zona_id="Z", ventana={"inicio": "08:00", "fin": "18:00"}, tiempo_fijo_arribo_seg=600,
                        lineas=[{"tipo_contenedor_id": "CAJA", "cantidad": 1}])],
    )
    n = preprocesar(SolicitudOptimizacion.model_validate(d)).nodos[0]
    assert (n.ventana_ini, n.ventana_fin) == (8 * 3600, 10 * 3600 - 600)


def test_restriccion_fisica_de_zona():
    d = solicitud_minima(
        flota=[vehiculo("GRANDE", peso_bruto_total_kg=30000)],
        zonas=[{"id": "Z", "nombre": "Restringida", "peso_bruto_max_vehiculo_kg": 3500}],
        pedidos=[pedido("P1", zona_id="Z")],
    )
    assert codigos(resolver(d))["P1"] == CodigoRechazo.RESTRICCION_FISICA_ZONA


def test_tags_de_zona_y_chofer_se_combinan():
    d = solicitud_minima(
        flota=[vehiculo("V1", tags_habilitados=["SENASA"]),
               vehiculo("V2", tags_habilitados=["SENASA"],
                        chofer={"id": "CH", "nombre": "x", "tags_habilitados": ["PERMISO_X"]})],
        zonas=[{"id": "Z", "nombre": "z", "tags_requeridos": ["PERMISO_X"]}],
        pedidos=[pedido("P1", zona_id="Z", tags_requeridos=["SENASA"])],
    )
    prob = preprocesar(SolicitudOptimizacion.model_validate(d))
    assert prob.nodos[0].vehiculos_permitidos == [1]
    assert vehiculo_de(resolver(d), "P1") == "V2"


def test_rampa_hidraulica():
    d = solicitud_minima(
        catalogo_contenedores=[{"id": "ROLL", "nombre": "Roll", "largo_cm": 80, "ancho_cm": 67, "alto_cm": 180,
                                "requiere_rampa_hidraulica": True}],
        flota=[vehiculo("SIN_RAMPA"), vehiculo("CON_RAMPA", tiene_rampa_hidraulica=True)],
        pedidos=[pedido("P1", lineas=[{"tipo_contenedor_id": "ROLL", "cantidad": 2}])],
    )
    assert vehiculo_de(resolver(d), "P1") == "CON_RAMPA"


# ------------------------------------------------------------------ incompatibilidad
REGLA = {"clase_a": "QUIMICO", "clase_b": "ALIMENTO", "permite_con_separacion_estanca": True}


def _escenario_incompat(estanco: bool, permite: bool) -> dict:
    regla = dict(REGLA, permite_con_separacion_estanca=permite)
    return solicitud_minima(
        flota=[vehiculo("UNICO", separacion_estanca=estanco)],
        reglas_incompatibilidad=[regla],
        pedidos=[pedido("Q", clase_carga="QUIMICO", prioridad=2),
                 pedido("A", lat=-34.61, clase_carga="ALIMENTO")],
    )


def test_incompatibles_no_comparten_vehiculo():
    res = resolver(_escenario_incompat(estanco=False, permite=True))
    assert vehiculo_de(res, "Q") == "UNICO"            # mayor prioridad
    rech = res.rechazados[0]
    assert rech.codigo == CodigoRechazo.BLOQUEO_INCOMPATIBILIDAD
    assert rech.restricciones_limitantes == ["INCOMPATIBILIDAD"]
    assert "QUIMICO" in rech.sugerencias[0]


def test_separacion_estanca_habilita_si_la_regla_lo_permite():
    assert not resolver(_escenario_incompat(estanco=True, permite=True)).rechazados


def test_separacion_estanca_no_alcanza_si_la_regla_lo_prohibe():
    res = resolver(_escenario_incompat(estanco=True, permite=False))
    assert codigos(res) == {"A": CodigoRechazo.BLOQUEO_INCOMPATIBILIDAD}


def test_incompatibles_se_separan_en_dos_vehiculos():
    d = _escenario_incompat(estanco=False, permite=True)
    d["flota"].append(vehiculo("OTRO"))
    res = resolver(d)
    assert not res.rechazados
    assert vehiculo_de(res, "Q") != vehiculo_de(res, "A")


# ------------------------------------------------------------------ cadena de frío
def _frio(**kw) -> dict:
    return {"id": "C", "rango_termico": "AMBIENTE", "volumen_m3": 20, "superficie_piso_util_m2": 8, **kw}


def test_bitemperatura_capacidades_independientes():
    # Compartimento frío 2 m2 * 0.85 = 1.7 m2: dos pedidos de 1.2 m2 refrigerados no entran juntos,
    # aunque el piso total (8 + 2) sobre.
    d = solicitud_minima(
        flota=[vehiculo("BITEMP", compartimentos=[
            _frio(id="A"), _frio(id="F", rango_termico="REFRIGERADO", volumen_m3=10, superficie_piso_util_m2=2)])],
        pedidos=[pedido("F1", rango_termico="REFRIGERADO", prioridad=2),
                 pedido("F2", lat=-34.61, rango_termico="REFRIGERADO"),
                 pedido("AMB", lat=-34.62)],
    )
    res = resolver(d)
    assert codigos(res) == {"F2": CodigoRechazo.FLOTA_SATURADA}
    ruta = res.rutas[0]
    assert ruta.uso_capacidad.por_rango_termico["REFRIGERADO"]["piso_pct"] <= 100


def test_sin_compartimento_termico():
    d = solicitud_minima(pedidos=[pedido("F", rango_termico="CONGELADO")])
    assert codigos(resolver(d))["F"] == CodigoRechazo.SIN_COMPARTIMENTO_TERMICO


def test_tiempo_max_en_transito_es_restriccion_dura():
    # Un solo vehículo: el pedido temprano obliga a salir a las 07:00; el farma (ventana 10-11 h) quedaría
    # con >3 h de tránsito. Debe descartarse aunque haya capacidad y ventana de sobra.
    d = solicitud_minima(pedidos=[
        pedido("TEMPRANO", lat=-34.58, ventana={"inicio": "07:00", "fin": "07:30"}, prioridad=5),
        pedido("FARMA", lat=-34.66, lon=-58.43, ventana={"inicio": "10:00", "fin": "11:00"},
               tiempo_max_en_transito_min=30),
    ])
    res = resolver(d)
    rech = res.rechazados[0]
    assert rech.pedido_id == "FARMA"
    # Relajada sola, cualquiera de las dos permite rutearlo: ambas se informan con su sugerencia.
    assert set(rech.restricciones_limitantes) == {"VENTANA_HORARIA", "TIEMPO_MAX_TRANSITO"}
    assert len(rech.sugerencias) == 2
    # Con un segundo vehículo ambos se sirven y el tránsito del farma respeta el límite.
    d["flota"].append(vehiculo("V2"))
    res = resolver(d)
    assert not res.rechazados
    farma = next(p for r in res.rutas for p in r.paradas if p.pedido_id == "FARMA")
    assert farma.tiempo_en_transito_min <= 30


def test_tiempo_transito_inviable_desde_deposito():
    d = solicitud_minima(pedidos=[pedido("LEJOS", lat=-34.30, tiempo_max_en_transito_min=15)])
    assert codigos(resolver(d))["LEJOS"] == CodigoRechazo.TIEMPO_TRANSITO_EXCEDIDO


# ------------------------------------------------------------------ resiliencia y calidad de datos
def test_flota_saturada_no_colapsa():
    pedidos = [pedido(f"P{i}", lat=-34.60 - i * 0.002, lineas=[{"tipo_contenedor_id": "PALLET", "cantidad": 4}])
               for i in range(5)]  # 5 x 4.8 m2 = 24 m2 > 12.75 m2 útiles
    res = resolver(solicitud_minima(pedidos=pedidos))
    assert res.resumen.pedidos_ruteados == 2
    assert all(r.codigo == CodigoRechazo.FLOTA_SATURADA for r in res.rechazados)


def test_cuarentena_de_datos_no_frena_el_lote():
    d = solicitud_minima(pedidos=[
        pedido("OK"),
        pedido("OK"),
        pedido("MAL_CONT", lineas=[{"tipo_contenedor_id": "INEXISTENTE", "cantidad": 1}]),
        pedido("MAL_ZONA", zona_id="NO_EXISTE"),
    ])
    res = resolver(d)
    assert res.resumen.pedidos_ruteados == 1
    assert sorted(c.value for c in codigos(res).values()) == [
        "CONTENEDOR_DESCONOCIDO", "PEDIDO_DUPLICADO", "ZONA_DESCONOCIDA"]


def test_datos_maestros_invalidos_se_rechazan_con_422():
    with pytest.raises(ValidationError):
        SolicitudOptimizacion.model_validate(solicitud_minima(flota=[vehiculo("V", deposito_inicio_id="NOPE")]))
