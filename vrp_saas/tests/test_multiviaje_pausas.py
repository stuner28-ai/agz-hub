"""Multi-viaje y pausas obligatorias del chofer."""
from app.cdm import CodigoRechazo, SolicitudOptimizacion, hhmm_a_seg
from app.solver import MotorRuteo

from .conftest import pedido, solicitud_minima, vehiculo

PAL6 = [{"tipo_contenedor_id": "PALLET", "cantidad": 6, "peso_neto_kg": 600}]  # 7,2 m2: 2 no entran en 12,75 m2


def resolver(d: dict):
    return MotorRuteo().optimizar(SolicitudOptimizacion.model_validate(d))


def _tres_pedidos_grandes(**kw_veh) -> dict:
    return solicitud_minima(
        flota=[vehiculo("V1", costo_fijo=50_000, **kw_veh)],
        pedidos=[pedido(f"P{i}", lat=-34.60 - 0.01 * i, lineas=PAL6) for i in range(3)],
    )


# ------------------------------------------------------------------ multi-viaje
def test_sin_multiviaje_la_flota_se_satura():
    res = resolver(_tres_pedidos_grandes())
    assert res.resumen.pedidos_ruteados == 1
    rech = res.rechazados[0]
    assert rech.codigo == CodigoRechazo.FLOTA_SATURADA
    assert "multi-viaje" in rech.sugerencias[0]


def test_multiviaje_rutea_todo_con_recarga_entre_viajes():
    res = resolver(_tres_pedidos_grandes(max_viajes=3, tiempo_recarga_min=40, costo_por_viaje_adicional=5_000))
    assert not res.rechazados
    assert res.resumen.vehiculos_utilizados == 1 and res.resumen.viajes == 3
    rutas = sorted(res.rutas, key=lambda r: r.viaje)
    assert [r.viaje for r in rutas] == [1, 2, 3]
    for a, b in zip(rutas, rutas[1:]):
        assert hhmm_a_seg(b.salida) - hhmm_a_seg(a.regreso) >= 40 * 60
    # Costo fijo una sola vez por jornada; los viajes siguientes pagan el adicional.
    fijos = [r.costo - r.distancia_km * 100 for r in rutas]  # costo_por_km=100, costo_por_hora=0
    assert abs(fijos[0] - 50_000) < 1 and all(abs(f - 5_000) < 1 for f in fijos[1:])
    j = res.jornadas[0]
    assert (j.viajes, j.pedidos, j.inicio, j.fin) == (3, 3, rutas[0].salida, rutas[-1].regreso)


def test_multiviaje_respeta_duracion_maxima_de_jornada():
    # 3 viajes de ~40 min + 2 recargas de 40 min ~ 200 min > 150 min: sólo caben 2 viajes.
    res = resolver(_tres_pedidos_grandes(max_viajes=3, tiempo_recarga_min=40, duracion_max_jornada_min=150))
    assert res.resumen.viajes == 2
    j = res.jornadas[0]
    assert j.duracion_min <= 150
    assert res.rechazados[0].codigo in (CodigoRechazo.BLOQUEO_JORNADA, CodigoRechazo.FLOTA_SATURADA)
    assert "JORNADA_TURNO" in res.rechazados[0].restricciones_limitantes


def test_viajes_se_usan_en_orden():
    res = resolver(_tres_pedidos_grandes(max_viajes=5))
    assert sorted(r.viaje for r in res.rutas) == [1, 2, 3]  # nunca "viaje 1 y viaje 4"


# ------------------------------------------------------------------ pausas
ALMUERZO = {"id": "CH", "nombre": "Chofer",
            "pausas": [{"nombre": "ALMUERZO", "ventana": {"inicio": "12:00", "fin": "13:30"}, "duracion_min": 45}]}


def _jornada_que_cruza_el_almuerzo(**kw) -> dict:
    return solicitud_minima(flota=[vehiculo("V1", chofer=ALMUERZO, **kw)], pedidos=[
        pedido("A", lat=-34.55, ventana={"inicio": "11:30", "fin": "11:45"}),
        pedido("B", lat=-34.70, ventana={"inicio": "13:00", "fin": "13:40"}),
    ])


def _solapa(a_ini, a_fin, b_ini, b_fin) -> bool:
    return hhmm_a_seg(a_ini) < hhmm_a_seg(b_fin) and hhmm_a_seg(b_ini) < hhmm_a_seg(a_fin)


def test_pausa_en_ruta_no_se_superpone_con_descargas():
    res = resolver(_jornada_que_cruza_el_almuerzo())
    assert not res.rechazados
    (pausa,) = res.jornadas[0].pausas
    assert pausa.lugar == "EN_RUTA (viaje 1)"
    assert hhmm_a_seg(pausa.fin) - hhmm_a_seg(pausa.inicio) == 45 * 60
    assert hhmm_a_seg("12:00") <= hhmm_a_seg(pausa.inicio) and hhmm_a_seg(pausa.fin) <= hhmm_a_seg("13:30")
    for p in res.rutas[0].paradas:
        assert not _solapa(p.inicio_servicio, p.fin_servicio, pausa.inicio, pausa.fin)


def test_pausa_vuelve_infactible_una_agenda_sin_hueco():
    # B exige atender entre 12:20 y 12:30 lejos de A (11:45): no queda hueco de 45 min dentro de 12:00-13:30
    # sin perder una ventana -> uno de los dos se descarta y el diagnóstico señala la jornada/ventana.
    d = solicitud_minima(flota=[vehiculo("V1", chofer=ALMUERZO)], pedidos=[
        pedido("A", lat=-34.55, ventana={"inicio": "11:40", "fin": "11:45"}, prioridad=3),
        pedido("B", lat=-34.70, ventana={"inicio": "12:50", "fin": "12:55"}),
        pedido("C", lat=-34.60, ventana={"inicio": "13:20", "fin": "13:25"}, prioridad=3),
    ])
    sin_pausa = resolver(solicitud_minima(flota=[vehiculo("V1")], pedidos=d["pedidos"]))
    assert not sin_pausa.rechazados
    res = resolver(d)
    assert [r.pedido_id for r in res.rechazados] == ["B"]
    assert "VENTANA_HORARIA" in res.rechazados[0].restricciones_limitantes


def test_pausa_compartida_entre_viajes_no_se_duplica_ni_se_esconde():
    d = solicitud_minima(
        flota=[vehiculo("V1", chofer=ALMUERZO, max_viajes=3, tiempo_recarga_min=20)],
        pedidos=[pedido(f"P{i}", lat=-34.60 - 0.01 * i, lineas=PAL6,
                        ventana={"inicio": f"{11 + i}:00", "fin": f"{11 + i}:30"}) for i in range(3)],
    )
    res = resolver(d)
    assert not res.rechazados and res.resumen.viajes == 3
    (pausa,) = res.jornadas[0].pausas
    # La pausa no puede caer dentro de un viaje salvo en un traslado: nunca durante una descarga de NINGÚN viaje.
    for r in res.rutas:
        for p in r.paradas:
            assert not _solapa(p.inicio_servicio, p.fin_servicio, pausa.inicio, pausa.fin)
    assert pausa.lugar in ("DEPOSITO_ENTRE_VIAJES",) or pausa.lugar.startswith("EN_RUTA")


def test_regresion_multiviaje_con_incompatibilidad_no_falla_la_construccion():
    """Con costo fijo > costo de viaje adicional, la inserción en paralelo prefería el viaje 2 sin el 1 y fallaba
    (ROUTING_FAIL, 0 ruteados). La cascada de estrategias de respaldo debe encontrar solución."""
    d = solicitud_minima(
        flota=[vehiculo("V1", max_viajes=2, costo_fijo=40_000, costo_por_viaje_adicional=8_000),
               vehiculo("V2", costo_fijo=90_000)],
        reglas_incompatibilidad=[{"clase_a": "QUIMICO", "clase_b": "ALIMENTO"}],
        pedidos=[pedido("Q", clase_carga="QUIMICO", lineas=PAL6),
                 pedido("A1", lat=-34.61, clase_carga="ALIMENTO", lineas=PAL6),
                 pedido("A2", lat=-34.62, clase_carga="ALIMENTO")],
    )
    res = resolver(d)
    assert res.estado_solver != "ROUTING_FAIL"
    assert not res.rechazados
    for r in res.rutas:
        assert not ({"QUIMICO", "ALIMENTO"} <= set(r.clases_carga))
