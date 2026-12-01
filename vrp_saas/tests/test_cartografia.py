"""Fase 2: cliente OSRM (contra un OSRM simulado), perfiles por vehículo, respaldo y geometría."""
import pytest

from app.cartografia import ErrorOSRM, ProveedorHaversine, ProveedorOSRM, osrm_desde_entorno
from app.cdm import CodigoRechazo, SolicitudOptimizacion, Ubicacion
from app.solver import MotorRuteo

from .conftest import pedido, solicitud_minima, vehiculo
from .osrm_simulado import OSRMSimulado

PUNTOS = [Ubicacion(lat=-34.65 + 0.01 * (i % 3), lon=-58.42 + 0.013 * (i // 3)) for i in range(9)]


@pytest.fixture
def osrm():
    with OSRMSimulado(velocidades_kmh={"auto": 30, "camion": 15}) as sim:
        yield sim


@pytest.fixture
def entorno_osrm(osrm, monkeypatch):
    monkeypatch.setenv("VRP_OSRM_URL", osrm.url)
    monkeypatch.setenv("VRP_OSRM_TIMEOUT_SEG", "5")
    return osrm


def resolver(d: dict):
    return MotorRuteo().optimizar(SolicitudOptimizacion.model_validate(d))


def codigos(res) -> dict:
    return {r.pedido_id: r.codigo for r in res.rechazados}


# ------------------------------------------------------------------ cliente OSRM
def test_matriz_osrm_por_bloques_es_identica(osrm):
    completo = ProveedorOSRM({}, osrm.url, max_tabla=100).calcular(PUNTOS, "auto")
    assert osrm.consultas["table"] == 1
    osrm.max_tabla = 3
    cli = ProveedorOSRM({}, osrm.url, max_tabla=3)
    troceado = cli.calcular(PUNTOS, "auto")
    assert osrm.consultas["table"] == 1 + 9  # 3 bloques x 3 bloques
    assert troceado.tiempo_seg == completo.tiempo_seg
    assert troceado.distancia_m == completo.distancia_m
    assert troceado.snap_m == completo.snap_m == [3.0] * 9
    # Asimetría preservada (ir al norte cuesta más) y diagonal en cero.
    assert completo.tiempo_seg[0][1] != completo.tiempo_seg[1][0]
    assert all(completo.tiempo_seg[i][i] == 0 for i in range(9))


def test_toobig_es_error_logico_sin_reintentos(osrm):
    osrm.max_tabla = 3
    with pytest.raises(ErrorOSRM) as e:
        ProveedorOSRM({}, osrm.url, max_tabla=100).calcular(PUNTOS, "auto")
    assert e.value.codigo == "TooBig"
    assert osrm.consultas["table"] == 1


def test_reintenta_fallos_transitorios(osrm):
    osrm.fallos_restantes = 2
    ProveedorOSRM({}, osrm.url, reintentos=2).calcular(PUNTOS[:3], "auto")
    assert osrm.consultas["table"] == 3


def test_cache_evita_consultas_repetidas(osrm):
    cli = ProveedorOSRM({}, osrm.url)
    cli.calcular(PUNTOS, "auto")
    cli.calcular(PUNTOS, "auto")
    cli.calcular(PUNTOS, "camion")  # otro perfil = otra matriz
    assert osrm.consultas["table"] == 2


def test_geometria_por_tramos_es_continua(osrm):
    osrm.max_ruta = 3
    geo = ProveedorOSRM({}, osrm.url, max_ruta=3).geometria(PUNTOS[:6], "auto")
    assert osrm.consultas["route"] == 3  # tramos [0-2], [2-4], [4-5]
    geo = [[round(x, 6), round(y, 6)] for x, y in geo]  # el cliente envía 6 decimales (~0,1 m)
    pts = [[round(p.lon, 6), round(p.lat, 6)] for p in PUNTOS[:6]]
    assert geo[0] == pts[0] and geo[-1] == pts[-1]
    assert all(a != b for a, b in zip(geo, geo[1:]))  # sin puntos duplicados en las uniones
    assert all(p in geo for p in pts)


def test_configuracion_por_entorno(monkeypatch, osrm):
    monkeypatch.delenv("VRP_OSRM_URL", raising=False)
    assert osrm_desde_entorno() is None
    monkeypatch.setenv("VRP_OSRM_URL", osrm.url)
    monkeypatch.setenv("VRP_OSRM_URL_CAMION", osrm.url + "/camion-dedicado")
    cli = osrm_desde_entorno()
    assert cli._url("auto") == osrm.url and cli._url("camion") == osrm.url + "/camion-dedicado"
    assert osrm_desde_entorno() is cli  # instancia compartida: la caché sobrevive entre solicitudes


# ------------------------------------------------------------------ integración con el motor
def test_motor_usa_osrm_cuando_esta_configurado(entorno_osrm):
    res = resolver(solicitud_minima(pedidos=[pedido("P1"), pedido("P2", lat=-34.62)]))
    assert res.cartografia.fuente_por_perfil == {"auto": "OSRM"}
    assert not res.rechazados and entorno_osrm.consultas["table"] >= 1


def test_auto_sin_osrm_usa_haversine(monkeypatch):
    monkeypatch.delenv("VRP_OSRM_URL", raising=False)
    res = resolver(solicitud_minima(pedidos=[pedido("P1")]))
    assert res.cartografia.fuente_por_perfil == {"auto": "HAVERSINE"}
    assert not res.cartografia.advertencias


def test_osrm_caido_respaldo_haversine_o_error(entorno_osrm):
    entorno_osrm.fallos_restantes = 100
    d = solicitud_minima(pedidos=[pedido("P1")])
    d["configuracion"]["proveedor_cartografico"] = "OSRM"
    res = resolver(d)
    assert not res.rechazados
    assert res.cartografia.fuente_por_perfil == {"auto": "HAVERSINE (respaldo)"}
    assert "Haversine como respaldo" in res.cartografia.advertencias[0]

    d["configuracion"]["ante_falla_cartografia"] = "ERROR"
    res = resolver(d)
    assert codigos(res) == {"P1": CodigoRechazo.CARTOGRAFIA_NO_DISPONIBLE}
    assert res.estado_solver == "SIN_PEDIDOS_RUTEABLES"


def test_sin_ruta_vial(entorno_osrm):
    isla = pedido("ISLA", lat=-34.40, lon=-58.55)
    entorno_osrm.islas.add((-58.55, -34.40))
    res = resolver(solicitud_minima(pedidos=[pedido("P1"), isla]))
    assert codigos(res) == {"ISLA": CodigoRechazo.SIN_RUTA_VIAL}


def test_ubicacion_fuera_de_red(entorno_osrm):
    entorno_osrm.snaps[(-58.5, -34.7)] = 2400.0     # pedido mal geocodificado (p.ej. en el río)
    entorno_osrm.snaps[(-58.42, -34.65)] = 900.0    # depósito: sólo advertencia
    res = resolver(solicitud_minima(pedidos=[pedido("P1"), pedido("RIO", lat=-34.7, lon=-58.5)]))
    rech = res.rechazados[0]
    assert (rech.pedido_id, rech.codigo, rech.etapa.value) == ("RIO", CodigoRechazo.UBICACION_FUERA_DE_RED,
                                                               "VALIDACION")
    assert "2400 m" in rech.detalle
    assert any("Depósito 'D1'" in a for a in res.cartografia.advertencias)


def test_perfiles_por_vehiculo(entorno_osrm):
    # El camión (perfil a 15 km/h) no llega a tiempo a un pedido con ventana ajustada; el auto (30 km/h) sí.
    d = solicitud_minima(
        flota=[vehiculo("CAMION", perfil_ruteo="camion", costo_por_km=1),
               vehiculo("AUTO", perfil_ruteo="auto", costo_por_km=500)],
        pedidos=[pedido("URGENTE", lat=-34.60, ventana={"inicio": "06:00", "fin": "06:20"}),
                 pedido("NORMAL", lat=-34.61)],
    )
    sol = SolicitudOptimizacion.model_validate(d)
    elegibles = {a.pedido_id: a.vehiculos_permitidos for a in MotorRuteo().diagnosticar(sol).aceptados}
    assert elegibles == {"URGENTE": ["AUTO"], "NORMAL": ["CAMION", "AUTO"]}
    res = resolver(d)
    assert res.cartografia.fuente_por_perfil == {"auto": "OSRM", "camion": "OSRM"}
    assert {r.vehiculo_id: r.perfil_ruteo for r in res.rutas}.get("AUTO") == "auto"
    assert next(r.vehiculo_id for r in res.rutas for p in r.paradas if p.pedido_id == "URGENTE") == "AUTO"


def test_factor_tiempo_por_vehiculo(monkeypatch):
    monkeypatch.delenv("VRP_OSRM_URL", raising=False)
    base = solicitud_minima(pedidos=[pedido("P1", lat=-34.60, ventana={"inicio": "06:00", "fin": "06:20"})])
    assert not resolver(base).rechazados  # ~7,6 km a 30 km/h = 15,2 min; x1,5 = 22,8 min > 20
    base["flota"][0]["factor_tiempo"] = 1.5
    assert codigos(resolver(base)) == {"P1": CodigoRechazo.VENTANA_INALCANZABLE}


def test_geometria_osrm_y_respaldo_linea_recta(entorno_osrm, monkeypatch):
    d = solicitud_minima(pedidos=[pedido("P1"), pedido("P2", lat=-34.62)])
    d["configuracion"]["incluir_geometria"] = True
    ruta = resolver(d).rutas[0]
    dep = [-58.42, -34.65]
    assert ruta.geometria_fuente == "OSRM"
    assert ruta.geometria[0] == dep and ruta.geometria[-1] == dep
    assert len(ruta.geometria) > len(ruta.paradas) + 2  # sigue "calles", no sólo vértices

    # Si /route falla, la ruta igual sale con línea recta y advertencia.
    def route_caida(*a, **k):
        from app.cartografia import ErrorCartografia
        raise ErrorCartografia("OSRM no disponible: simulado")
    monkeypatch.setattr(ProveedorOSRM, "geometria", route_caida)
    res = resolver(d)
    ruta = res.rutas[0]
    assert ruta.geometria_fuente == "LINEA_RECTA (respaldo)"
    assert len(ruta.geometria) == len(ruta.paradas) + 2
    assert any("Geometría de V1" in a for a in res.cartografia.advertencias)


def test_geometria_haversine_es_linea_recta(monkeypatch):
    monkeypatch.delenv("VRP_OSRM_URL", raising=False)
    d = solicitud_minima(pedidos=[pedido("P1")])
    d["configuracion"]["incluir_geometria"] = True
    r = resolver(d).rutas[0]
    assert r.geometria == [[-58.42, -34.65], [-58.40, -34.60], [-58.42, -34.65]]
    assert r.geometria_fuente == "HAVERSINE"


def test_proveedor_inyectado_tiene_prioridad(entorno_osrm):
    motor = MotorRuteo(ProveedorHaversine(30, 1.3))
    res = motor.optimizar(SolicitudOptimizacion.model_validate(solicitud_minima(pedidos=[pedido("P1")])))
    assert res.cartografia.fuente_por_perfil == {"auto": "HAVERSINE"}
    assert entorno_osrm.consultas["table"] == 0


def test_stress_completo_con_osrm_troceado(entorno_osrm, monkeypatch, stress_dict):
    entorno_osrm.max_tabla = 5
    monkeypatch.setenv("VRP_OSRM_MAX_TABLA", "5")
    stress_dict["configuracion"].update(tiempo_limite_seg=2, incluir_geometria=True, proveedor_cartografico="OSRM")
    res = resolver(stress_dict)
    assert res.cartografia.fuente_por_perfil == {"auto": "OSRM"}
    assert not res.cartografia.advertencias
    n = 1 + 18 - 1  # depósito + pedidos que pasan la etapa 1 (P-009 sale antes por ventana municipal)
    bloques = -(-n // 5)
    assert entorno_osrm.consultas["table"] == bloques * bloques
    assert entorno_osrm.consultas["route"] == len(res.rutas)
    assert all(r.geometria_fuente == "OSRM" for r in res.rutas)
    assert {r.pedido_id for r in res.rechazados} == {"P-009", "P-014", "P-017"}
    for r in res.rutas:
        for p in r.paradas:
            if p.tiempo_max_en_transito_min:
                assert p.tiempo_en_transito_min <= p.tiempo_max_en_transito_min
