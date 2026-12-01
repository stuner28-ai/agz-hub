"""Fase 4: esquema y migraciones, Row-Level Security, repositorios en PostgreSQL y cola distribuida."""
import threading
import time
from datetime import date, datetime, timezone

import pytest
from sqlalchemy import create_engine, insert, select, text
from sqlalchemy.exc import DBAPIError, ProgrammingError

from app.cdm import EstadoTrabajo, SolicitudOptimizacion, Trabajo
from app.ingesta import AlmacenConfiguracion, ServicioGeocodificacion, ServiciosIngesta, pedidos_del_dia, procesar_lote
from app.persistencia import esquema as E
from app.persistencia.db import BaseDatos
from app.persistencia.repos import (
    AlmacenConfiguracionDB,
    CacheGeocodificacionDB,
    ColaTrabajosDB,
    RegistroRemitosDB,
    RepoEmpresas,
)
from app.trabajos import GestorTrabajos

from .conftest import RAIZ, pedido, solicitud_minima

EJ = RAIZ / "ejemplos"
DIA = date(2026, 12, 2)


@pytest.fixture
def db(pg_limpia):
    d = BaseDatos(pg_limpia["app"])
    RepoEmpresas(d).crear("A", "Empresa A", max_trabajos_concurrentes=2)
    RepoEmpresas(d).crear("B", "Empresa B")
    yield d
    d.cerrar()


# ------------------------------------------------------------------ esquema
def test_migracion_coincide_con_el_esquema(pg_url):
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext
    e = create_engine(pg_url["duenio"])
    with e.connect() as c:
        assert compare_metadata(MigrationContext.configure(c, opts={"compare_type": True}), E.metadata) == []
        rls = dict(c.execute(text("SELECT relname, relforcerowsecurity FROM pg_class WHERE relkind='r' "
                                  "AND relnamespace='public'::regnamespace")).all())
    e.dispose()
    assert all(rls[t] for t in E.TABLAS_POR_EMPRESA)


def test_rol_de_la_app_no_es_superusuario(db):
    with db.tx() as c:
        assert c.execute(text("SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname = current_user")).scalar() \
            is False


# ------------------------------------------------------------------ Row-Level Security
def _remito(empresa: str, clave: str) -> dict:
    return {"empresa_id": empresa, "fecha": DIA, "clave": clave, "huella": "h", "pedido": {}, "lote_id": "l",
            "actualizado": datetime.now(timezone.utc)}


def test_rls_aisla_aunque_la_consulta_no_filtre(db):
    with db.tx("A") as c:
        c.execute(insert(E.remitos).values(_remito("A", "R1")))
    with db.tx("B") as c:
        c.execute(insert(E.remitos).values(_remito("B", "R2")))
    with db.tx("A") as c:  # SELECT sin WHERE empresa_id: la base filtra igual
        assert c.execute(select(E.remitos.c.clave)).scalars().all() == ["R1"]
    with db.tx() as c:     # sin empresa fijada: falla cerrada, no ve nada
        assert c.execute(select(E.remitos.c.clave)).scalars().all() == []
    with db.tx(sistema=True) as c:
        assert sorted(c.execute(select(E.remitos.c.clave)).scalars()) == ["R1", "R2"]


def test_rls_impide_escribir_en_otra_empresa(db):
    with pytest.raises((ProgrammingError, DBAPIError), match="row-level security"):
        with db.tx("A") as c:
            c.execute(insert(E.remitos).values(_remito("B", "R9")))
    with db.tx("A") as c:  # tampoco se puede "mover" una fila propia a otra empresa
        c.execute(insert(E.remitos).values(_remito("A", "R1")))
    with pytest.raises((ProgrammingError, DBAPIError), match="row-level security"):
        with db.tx("A") as c:
            c.execute(E.remitos.update().values(empresa_id="B"))


# ------------------------------------------------------------------ paridad de la ingesta
@pytest.fixture
def ingesta_db(db):
    almacen = AlmacenConfiguracionDB(db)
    almacen.importar_desde(AlmacenConfiguracion(EJ / "config"), "TENANT_LOGISTICA_DEMO") if RepoEmpresas(db).obtener(
        "TENANT_LOGISTICA_DEMO") else None
    return almacen


def test_ingesta_en_base_idempotencia_y_lotes(db):
    RepoEmpresas(db).crear("TENANT_LOGISTICA_DEMO", "Demo")
    almacen = AlmacenConfiguracionDB(db)
    hecho = almacen.importar_desde(AlmacenConfiguracion(EJ / "config"), "TENANT_LOGISTICA_DEMO")
    assert hecho["operacion"] == 1 and set(hecho["mapeos"]) == {"wms_legacy", "sap_xml", "ventas_csv",
                                                                "planilla_xlsx", "api_json"}
    serv = ServiciosIngesta(ServicioGeocodificacion(CacheGeocodificacionDB(db), None), RegistroRemitosDB(db))
    archivo = (EJ / "archivos" / "remitos_wms_2026-12-02.txt").read_bytes()
    m = almacen.mapeo("TENANT_LOGISTICA_DEMO", "wms_legacy")
    r1 = procesar_lote(archivo, m, "TENANT_LOGISTICA_DEMO", DIA, serv)
    r2 = procesar_lote(archivo, m, "TENANT_LOGISTICA_DEMO", DIA, serv)
    assert r1.remitos_validos == 8 and r2.remitos_validos == 0 and len(r2.duplicados_omitidos) == 8
    mod = archivo.decode("latin-1").replace("ROL 8    2400,00", "ROL 9    2700,00").encode("latin-1")
    r3 = procesar_lote(mod, m, "TENANT_LOGISTICA_DEMO", DIA, serv)
    assert r3.reemplazados == ["R-1003"]
    dia, cons = pedidos_del_dia("TENANT_LOGISTICA_DEMO", DIA, serv, almacen.consolidacion("TENANT_LOGISTICA_DEMO"))
    assert len(dia) == 7 and {p.id: p for p in dia}["R-1003"].lineas[0].cantidad == 9
    with db.tx("TENANT_LOGISTICA_DEMO") as c:  # cada lote queda archivado con su cuarentena
        lotes = c.execute(select(E.lotes_ingesta.c.id, E.lotes_ingesta.c.cuarentena)).all()
    assert len(lotes) == 3 and len(lotes[0][1]) == 2
    assert pedidos_del_dia("A", DIA, serv)[0] == []  # otra empresa no ve nada


def test_config_versionada(db):
    almacen = AlmacenConfiguracionDB(db)
    assert almacen.guardar_operacion("A", {"flota": []}) == 1
    assert almacen.guardar_operacion("A", {"flota": [1]}) == 2
    assert almacen.operacion("A") == {"flota": [1]} and almacen.version("A", "operacion", "operacion") == 2
    with pytest.raises(Exception):
        almacen.operacion("B")


def test_geocache_en_base(db):
    c = CacheGeocodificacionDB(db)
    c.guardar("av siempre viva 742", "Av. Siempre Viva 742", (-34.6, -58.4, "house"), "NOMINATIM")
    c.guardar("no existe", "No existe", None, "NOMINATIM")
    assert c.obtener("av siempre viva 742")[1].lat == -34.6
    assert c.obtener("no existe") == (True, None)  # caché negativa vigente
    c.corregir("A", "Av. Siempre Viva 742", -34.7, -58.5)
    assert c.correccion("A", "av siempre viva 742").lat == -34.7
    assert c.correccion("B", "av siempre viva 742") is None


# ------------------------------------------------------------------ cola distribuida
def _trabajo(empresa: str, n: int) -> Trabajo:
    return Trabajo(trabajo_id=f"{empresa}{n:03d}", empresa_id=empresa, estado=EstadoTrabajo.PENDIENTE,
                   creado=datetime.now(timezone.utc), tiempo_limite_seg=1, url_estado="u")


def test_cola_concurrente_sin_doble_reclamo_y_con_limite_por_empresa(db):
    cola = ColaTrabajosDB(db)
    for i in range(4):
        cola.encolar(_trabajo("A", i), '{"x": 1}')
        time.sleep(0.002)
    cola.encolar(_trabajo("B", 0), '{"x": 2}')
    reclamados, lock = [], threading.Lock()

    def instancia(n):
        while (r := cola.reclamar(f"inst{n}", 30)) is not None:
            with lock:
                reclamados.append(r[0])

    hilos = [threading.Thread(target=instancia, args=(n,)) for n in range(8)]
    [h.start() for h in hilos]
    [h.join() for h in hilos]
    assert len(reclamados) == len(set(reclamados))          # SKIP LOCKED: nadie reclama dos veces
    assert sorted(reclamados) == ["A000", "A001", "B000"]   # A tiene tope 2 en proceso; B no espera a A
    assert cola.en_proceso("A") == 2


def test_cola_ciclo_de_vida(db):
    cola = ColaTrabajosDB(db)
    for i in range(3):
        cola.encolar(_trabajo("A", i), "{}")
    tid, _ = cola.reclamar("i1", 30)
    assert cola.completar(tid, "otra-instancia", "{}") is None       # sólo el dueño del lease completa
    assert cola.cancelar(tid, "A") is False and cola.cancelar(tid, "B") is None
    assert cola.cancelar("A002", "A") is True
    tid2, _ = cola.reclamar("i2", 0.01)
    time.sleep(0.05)
    assert cola.recuperar_vencidos(max_intentos=2) == [tid2]          # lease vencido -> vuelve a PENDIENTE
    assert cola.obtener(tid2, "A").estado == EstadoTrabajo.PENDIENTE
    cola.reclamar("i3", 0.01)                                         # segundo intento, también se pierde
    time.sleep(0.05)
    cola.recuperar_vencidos(max_intentos=2)
    t = cola.obtener(tid2, "A")
    assert t.estado == EstadoTrabajo.ERROR and "intentos agotados" in t.error
    assert [x.trabajo_id for x in cola.listar("A", EstadoTrabajo.CANCELADO)] == ["A002"]
    assert cola.listar("B") == []


def test_dos_instancias_comparten_la_cola_y_retoman_caidas(db):
    cola = ColaTrabajosDB(db)
    sol = SolicitudOptimizacion.model_validate(solicitud_minima(empresa_id="A", pedidos=[pedido("P1")]))
    # Un trabajo "huérfano": lo reclamó una instancia que murió (nunca renueva ni completa). Se crea ANTES de
    # arrancar las instancias vivas para que ninguna lo reclame primero.
    cola.encolar(_trabajo("A", 99), sol.model_dump_json())
    assert cola.reclamar("api-muerta", 0.5)[0] == "A099"
    g1 = GestorTrabajos(workers=1, cola=cola, lease_seg=1.0, sondeo_seg=0.1, instancia="api-1")
    g2 = GestorTrabajos(workers=1, cola=cola, lease_seg=1.0, sondeo_seg=0.1, instancia="api-2")
    try:
        ids = [g1.enviar(sol, None, "u/{trabajo_id}").trabajo_id for _ in range(4)]
        fin = time.time() + 90
        while time.time() < fin:
            estados = [g2.obtener(i, "A").estado for i in ids + ["A099"]]  # se consulta desde la otra instancia
            if all(e == EstadoTrabajo.COMPLETADO for e in estados):
                break
            time.sleep(0.3)
        assert all(e == EstadoTrabajo.COMPLETADO for e in estados), estados
        with db.tx(sistema=True) as c:
            instancias = set(c.execute(select(E.trabajos.c.instancia)).scalars())
        assert instancias <= {"api-1", "api-2"} and "api-muerta" not in instancias
        assert g2.obtener("A099", "A").resultado.resumen.pedidos_ruteados == 1
    finally:
        g1.cerrar()
        g2.cerrar()
