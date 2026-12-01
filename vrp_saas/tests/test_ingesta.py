"""Fase 3: ingesta multi-fuente -> CDM (lectores, mapeo, cuarentena, idempotencia, geocodificación, consolidación,
bandeja SFTP y API)."""
import io
import json
import os
import shutil
import time
from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.cdm import Pedido
from app.ingesta import (
    AlmacenConfiguracion,
    CacheGeocodificacion,
    GeocodificadorNominatim,
    MapeoEmpresa,
    MotivoCuarentena,
    RegistroRemitos,
    ServicioGeocodificacion,
    ServiciosIngesta,
    consolidar,
    pedidos_del_dia,
    procesar_bandeja,
    procesar_lote,
)
from app.ingesta.modelos import Campo, ConsolidacionConfig
from app.ingesta.transformador import ErrorCampo, valor

from .nominatim_simulado import NominatimSimulado

EJ = Path(__file__).resolve().parents[1] / "ejemplos"
E = "TENANT_LOGISTICA_DEMO"
DIA = date(2026, 12, 2)
ARCH = {"wms_legacy": "remitos_wms_2026-12-02.txt", "sap_xml": "remitos_sap_2026-12-02.xml",
        "ventas_csv": "remitos_ventas_2026-12-02.csv", "planilla_xlsx": "remitos_planilla_2026-12-02.xlsx"}
GEO = {"Av. del Libertador 1500, Vicente López": (-34.526, -58.475),
       "Av. Centenario 800, San Isidro": (-34.472, -58.512)}


@pytest.fixture
def almacen():
    return AlmacenConfiguracion(EJ / "config")


def _servicios(tmp_path, proveedor=None) -> ServiciosIngesta:
    return ServiciosIngesta(ServicioGeocodificacion(CacheGeocodificacion(tmp_path / "geo.sqlite"), proveedor),
                            RegistroRemitos(tmp_path / "remitos.sqlite"))


@pytest.fixture
def servicios(tmp_path):
    return _servicios(tmp_path)


def lote(almacen, servicios, mapeo_id, contenido=None, fecha=DIA):
    contenido = contenido if contenido is not None else (EJ / "archivos" / ARCH[mapeo_id]).read_bytes()
    return procesar_lote(contenido, almacen.mapeo(E, mapeo_id), E, fecha, servicios)


def motivos(res) -> dict:
    return {q.clave_externa: q.motivo for q in res.cuarentena}


# ------------------------------------------------------------------ transformación de valores
@pytest.mark.parametrize("campo,crudo,esperado", [
    (Campo(columna="x", tipo="decimal", separador_decimal=","), "1.234,5", 1234.5),
    (Campo(columna="x", tipo="decimal"), "1,234.5", 1234.5),
    (Campo(columna="x", tipo="entero"), "12", 12),
    (Campo(columna="x", tipo="entero"), 12.0, 12),
    (Campo(columna="x", tipo="hora"), "0730", "07:30"),
    (Campo(columna="x", tipo="hora"), "7:30", "07:30"),
    (Campo(columna="x", tipo="hora"), 0.375, "09:00"),           # fracción de día (Excel)
    (Campo(columna="x", tipo="hora"), 930, "09:30"),             # número sin ceros a la izquierda
    (Campo(columna="x", tipo="lista", separador_lista="|"), "A| B||C", ["A", "B", "C"]),
    (Campo(columna="x", tipo="booleano"), "Sí", True),
    (Campo(columna="x", valores={"Ali": "ALIMENTO"}), "ALI", "ALIMENTO"),  # traducción sin distinguir mayúsculas
    (Campo(columna="x", valores={"A": "1"}, estricto=False), "Z", "Z"),
    (Campo(columna="x", mayusculas=True), " abc ", "ABC"),
    (Campo(columna="x", defecto="GENERAL"), "  ", "GENERAL"),
    (Campo(columna="x"), 1234.0, "1234"),                        # códigos numéricos leídos de Excel
    (Campo(plantilla="{c} {n}, {l}"), None, "Calle 12, Loc"),
    (Campo(constante="FIJO"), None, "FIJO"),
])
def test_valor(campo, crudo, esperado):
    assert valor(campo, "x", {"x": crudo, "c": "Calle", "n": "12", "l": "Loc"}) == esperado


@pytest.mark.parametrize("campo,crudo,motivo", [
    (Campo(columna="x", tipo="entero"), "1.5", MotivoCuarentena.VALOR_INVALIDO),
    (Campo(columna="x", tipo="hora"), "25:99", MotivoCuarentena.VALOR_INVALIDO),
    (Campo(columna="x", requerido=True), "", MotivoCuarentena.CAMPO_REQUERIDO_FALTANTE),
    (Campo(columna="x", valores={"A": "1"}), "Z", MotivoCuarentena.VALOR_NO_MAPEADO),
])
def test_valor_errores(campo, crudo, motivo):
    with pytest.raises(ErrorCampo) as e:
        valor(campo, "x", {"x": crudo})
    assert e.value.motivo == motivo


def test_mapeo_valida_su_propia_estructura():
    base = {"id": "m", "empresa_id": E, "formato": "csv", "campos": {"id": {"columna": "a"}, "cliente_id":
            {"columna": "b"}, "lat": {"columna": "c"}, "lon": {"columna": "d"}},
            "lineas": {"tipo_contenedor_id": {"columna": "e"}, "cantidad": {"columna": "f"}}}
    MapeoEmpresa.model_validate(base)
    for roto in ({"campos": {**base["campos"], "inventado": {"columna": "x"}}},
                 {"campos": {"id": {"columna": "a"}, "cliente_id": {"columna": "b"}}},  # sin lat/lon ni dirección
                 {"formato": "ancho_fijo"},                                             # sin columnas
                 {"id": "../../etc"}):
        with pytest.raises(ValueError):
            MapeoEmpresa.model_validate({**base, **roto})


# ------------------------------------------------------------------ cada fuente de ejemplo
def test_wms_ancho_fijo(almacen, servicios):
    r = lote(almacen, servicios, "wms_legacy")
    assert (r.registros_leidos, r.remitos_validos) == (12, 8)
    assert motivos(r) == {"R-1090": MotivoCuarentena.VALOR_NO_MAPEADO,
                          "R-1091": MotivoCuarentena.ATRIBUTOS_INCONSISTENTES}
    # Dos remitos del mismo cliente/punto/ventana -> un nodo; el remito de 2 filas -> 2 líneas sumadas.
    assert [c.remitos for c in r.consolidaciones] == [["R-1001", "R-1002"]]
    p = {x.id: x for x in r.pedidos}
    lanus = p["R-1006"]
    assert sum(ln.cantidad for ln in lanus.lineas) == 10 and sum(ln.peso_neto_kg for ln in lanus.lineas) == 5000
    farma = p["R-1007"]
    assert (farma.rango_termico, farma.clase_carga, farma.tiempo_max_en_transito_min, farma.prioridad,
            farma.tags_requeridos, farma.ventana.inicio) == ("REFRIGERADO_2_8", "FARMA", 45, 10, {"ANMAT_GDP"}, "07:00")


def test_sap_xml_sin_geocodificador(almacen, servicios):
    r = lote(almacen, servicios, "sap_xml")
    assert r.remitos_validos == 4
    assert motivos(r) == {"S-2004": MotivoCuarentena.SIN_COORDENADAS, "S-2005": MotivoCuarentena.SIN_COORDENADAS}
    q = next(q for q in r.cuarentena if q.clave_externa == "S-2004")
    assert "Av. del Libertador 1500, Vicente López" in q.detalle and q.datos  # registro crudo para corregir


def test_csv_latin1_y_xlsx(almacen, servicios):
    r = lote(almacen, servicios, "ventas_csv")
    assert r.remitos_validos == 5 and motivos(r) == {"C-3006": MotivoCuarentena.VALOR_INVALIDO}
    p = {x.id: x for x in r.pedidos}
    assert p["C-3001"].cliente_id == "JOYERÍA_PUERTO_MADERO"           # latin-1 + mayúsculas
    assert p["C-3002"].rango_termico == "REFRIGERADO_2_8"               # "Sí" con tilde
    assert p["C-3004"].ubicacion.lat == pytest.approx(-34.6035)        # coma decimal
    r = lote(almacen, servicios, "planilla_xlsx")
    assert r.remitos_validos == 1 and motivos(r) == {"X-4002": MotivoCuarentena.CAMPO_REQUERIDO_FALTANTE}
    x = r.pedidos[0]
    assert (x.id, x.ventana.inicio, x.ventana.fin, x.clase_carga) == ("X-4001", "09:00", "13:00", "ALIMENTO")


def test_json_api(almacen, servicios):
    cuerpo = {"remitos": [
        {"numero": "J-1", "cliente": "C1", "destino": {"lat": -34.6, "lon": -58.4}, "ventana": {"desde": "8:00",
         "hasta": "12:00"}, "habilitaciones": ["SENASA"], "items": [
            {"contenedor": "CAJA_ESTANDAR", "cantidad": 3, "kg": 12.5},
            {"contenedor": "PALLET_ARLOG", "cantidad": 1, "kg": 300}]},
        {"numero": "J-2", "cliente": "C2", "destino": {"lat": -34.61, "lon": -58.41}, "items": [{"contenedor": "X"}]},
    ]}
    r = lote(almacen, servicios, "api_json", cuerpo)
    assert r.remitos_validos == 1 and motivos(r) == {"J-2": MotivoCuarentena.CAMPO_REQUERIDO_FALTANTE}
    j1 = r.pedidos[0]
    assert j1.tags_requeridos == {"SENASA"} and len(j1.lineas) == 2 and j1.ventana.inicio == "08:00"


def test_archivo_ilegible_no_rompe(almacen, servicios):
    r = lote(almacen, servicios, "planilla_xlsx", b"esto no es un xlsx")
    assert r.remitos_validos == 0 and r.cuarentena[0].motivo == MotivoCuarentena.FORMATO_ARCHIVO_INVALIDO


@pytest.mark.parametrize("xml", [
    b'<?xml version="1.0"?><!DOCTYPE r [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;">]>'
    b'<Remitos><Remito numero="&b;"/></Remitos>',                                                   # bomba de entidades
    b'<?xml version="1.0"?><!DOCTYPE r [<!ENTITY x SYSTEM "file:///etc/passwd">]><Remitos><Remito numero="&x;"/>'
    b'</Remitos>',                                                                                    # XXE
])
def test_xml_malicioso_se_rechaza(almacen, servicios, xml):
    r = lote(almacen, servicios, "sap_xml", xml)
    assert r.cuarentena[0].motivo == MotivoCuarentena.FORMATO_ARCHIVO_INVALIDO and r.remitos_validos == 0
    assert "Forbidden" in r.cuarentena[0].detalle  # lo bloqueó defusedxml, no un error de parseo cualquiera


# ------------------------------------------------------------------ idempotencia por clave externa
def test_reenvio_identico_no_duplica(almacen, servicios):
    primero = lote(almacen, servicios, "wms_legacy")
    segundo = lote(almacen, servicios, "wms_legacy")
    assert segundo.remitos_validos == 0 and sorted(segundo.duplicados_omitidos) == sorted(
        {p for p in ["R-1001", "R-1002", "R-1003", "R-1004", "R-1005", "R-1006", "R-1007", "R-1008"]})
    dia, _ = pedidos_del_dia(E, DIA, servicios)
    assert len(dia) == len(primero.pedidos)
    # Otra fecha de operación: no colisiona.
    assert lote(almacen, servicios, "wms_legacy", fecha=date(2026, 12, 3)).remitos_validos == 8


def _wms_modificado() -> bytes:
    txt = (EJ / "archivos" / ARCH["wms_legacy"]).read_bytes().decode("latin-1")
    return txt.replace("ROL 8    2400,00", "ROL 9    2700,00").encode("latin-1")  # R-1003: 8 -> 9 rolls


def test_politica_reemplazar(almacen, servicios):
    lote(almacen, servicios, "wms_legacy")
    r = lote(almacen, servicios, "wms_legacy", _wms_modificado())
    assert r.reemplazados == ["R-1003"] and len(r.duplicados_omitidos) == 7
    dia = {p.id: p for p in pedidos_del_dia(E, DIA, servicios)[0]}
    assert dia["R-1003"].lineas[0].cantidad == 9


def test_politicas_cuarentena_e_ignorar(almacen, servicios):
    lote(almacen, servicios, "sap_xml")
    xml = (EJ / "archivos" / ARCH["sap_xml"]).read_text().replace("<Cantidad>30</Cantidad>", "<Cantidad>31</Cantidad>")
    r = lote(almacen, servicios, "sap_xml", xml.encode())
    assert motivos(r)["S-2003"] == MotivoCuarentena.CONFLICTO_VERSION           # sap_xml: CUARENTENA
    lote(almacen, servicios, "ventas_csv")
    csv_mod = (EJ / "archivos" / ARCH["ventas_csv"]).read_bytes().replace(b";Caja;25;250", b";Caja;26;260")
    r = lote(almacen, servicios, "ventas_csv", csv_mod)
    assert "C-3002" in r.duplicados_omitidos and not r.reemplazados             # ventas_csv: IGNORAR (defecto)


def test_remito_en_cuarentena_puede_reenviarse_corregido(almacen, servicios):
    lote(almacen, servicios, "wms_legacy")
    txt = (EJ / "archivos" / ARCH["wms_legacy"]).read_bytes().replace(b"XYZ ", b"CJA ")
    r = lote(almacen, servicios, "wms_legacy", txt)
    assert r.remitos_validos == 1 and r.pedidos[0].id == "R-1090"


# ------------------------------------------------------------------ geocodificación
def test_geocodificacion_con_cache_negativa_y_correcciones(almacen, tmp_path):
    with NominatimSimulado(GEO) as nom:
        serv = _servicios(tmp_path, GeocodificadorNominatim(nom.url, intervalo_seg=0))
        r = lote(almacen, serv, "sap_xml")
        assert r.remitos_validos == 6 and not r.cuarentena
        assert (r.geocodificacion.consultas, r.geocodificacion.con_coordenadas) == (2, 4)
        p = {x.id: x for x in r.pedidos}
        assert (p["S-2004"].ubicacion.lat, p["S-2004"].ubicacion.lon) == GEO["Av. del Libertador 1500, Vicente López"]
        assert nom.consultas[0]["countrycodes"] == "ar" and nom.consultas[0]["_ua"] == "vrp-saas-geocoder/1.0"

        # Otro día, mismas direcciones: caché, ninguna consulta nueva.
        r = lote(almacen, serv, "sap_xml", fecha=date(2026, 12, 3))
        assert (r.geocodificacion.cache, r.geocodificacion.consultas, len(nom.consultas)) == (2, 0, 2)

        # Dirección inexistente: GEOCODIFICACION_FALLIDA y caché negativa (no se reconsulta).
        xml = (EJ / "archivos" / ARCH["sap_xml"]).read_text().replace("Av. Centenario", "Calle Inexistente")
        for f in (date(2026, 12, 4), date(2026, 12, 5)):
            r = lote(almacen, serv, "sap_xml", xml.encode(), fecha=f)
            assert motivos(r) == {"S-2005": MotivoCuarentena.GEOCODIFICACION_FALLIDA}
        assert len(nom.consultas) == 3

        # Corrección manual: prevalece sobre la caché, sólo para esa empresa.
        serv.geocodificacion.cache.corregir(E, "Av. del Libertador 1500, Vicente López, Buenos Aires, Argentina",
                                            -34.5, -58.5)
        r = lote(almacen, serv, "sap_xml", fecha=date(2026, 12, 6))
        assert {x.id: x for x in r.pedidos}["S-2004"].ubicacion.lat == -34.5
        punto, _ = serv.geocodificacion.resolver("OTRA", "Av. del Libertador 1500, Vicente López, Buenos Aires, "
                                                 "Argentina", "ar")
        assert punto.fuente == "CACHE" and punto.lat == -34.526


def test_geocodificador_caido_no_frena_ni_insiste(almacen, tmp_path):
    with NominatimSimulado(GEO) as nom:
        nom.caido = True
        r = lote(almacen, _servicios(tmp_path, GeocodificadorNominatim(nom.url, intervalo_seg=0)), "sap_xml")
        assert r.remitos_validos == 4
        assert motivos(r) == {"S-2004": MotivoCuarentena.GEOCODIFICACION_FALLIDA,
                              "S-2005": MotivoCuarentena.GEOCODIFICACION_FALLIDA}
        assert len(nom.consultas) == 1 and r.advertencias  # tras la primera falla no consulta por cada fila


# ------------------------------------------------------------------ consolidación
def _p(pid, **kw) -> Pedido:
    base = {"id": pid, "cliente_id": "C", "ubicacion": {"lat": -34.6, "lon": -58.4},
            "lineas": [{"tipo_contenedor_id": "CAJA", "cantidad": 2, "peso_neto_kg": 10}],
            "ventana": {"inicio": "08:00", "fin": "12:00"}}
    return Pedido.model_validate({**base, **kw})


def test_reglas_de_consolidacion():
    pedidos = [_p("A", prioridad=3, tags_requeridos=["SENASA"], tiempo_max_en_transito_min=90),
               _p("B", tags_requeridos=["X"], tiempo_max_en_transito_min=40,
                  lineas=[{"tipo_contenedor_id": "CAJA", "cantidad": 3, "peso_neto_kg": 5},
                          {"tipo_contenedor_id": "PALLET", "cantidad": 1, "peso_neto_kg": 100}]),
               _p("C", clase_carga="QUIMICO"),                                   # otra clase: no se junta
               _p("D", ventana={"inicio": "13:00", "fin": "15:00"}),            # otra ventana
               _p("E", ubicacion={"lat": -34.600004, "lon": -58.400004})]       # mismo punto a 5 decimales
    salida, cons = consolidar(pedidos, ConsolidacionConfig())
    assert len(salida) == 3 and cons[0].remitos == ["A", "B", "E"]
    c = salida[0]
    assert c.id.startswith("C-C-") and c.remitos_origen == ["A", "B", "E"]
    assert {ln.tipo_contenedor_id: (ln.cantidad, ln.peso_neto_kg) for ln in c.lineas} == {
        "CAJA": (7, 25), "PALLET": (1, 100)}
    assert (c.prioridad, c.tiempo_max_en_transito_min, c.tags_requeridos) == (3, 40, {"SENASA", "X"})
    assert consolidar(pedidos, ConsolidacionConfig(activa=False))[0] == pedidos


# ------------------------------------------------------------------ bandeja SFTP
def test_bandeja(almacen, servicios, tmp_path):
    raiz = tmp_path / "sftp"
    for mid in ("wms_legacy", "sap_xml"):
        d = raiz / "entrada" / E / mid
        d.mkdir(parents=True)
        shutil.copy(EJ / "archivos" / ARCH[mid], d)
    (raiz / "entrada" / E / "wms_legacy" / "subiendo.txt.part").write_text("x")
    (raiz / "entrada" / E / "no_existe").mkdir()
    (raiz / "entrada" / E / "no_existe" / "a.csv").write_text("x")
    reciente = raiz / "entrada" / E / "sap_xml" / "nuevo_2026-12-02.xml"
    reciente.write_bytes((EJ / "archivos" / ARCH["sap_xml"]).read_bytes())
    t = time.time()
    for f in raiz.rglob("*"):
        if f.is_file() and f != reciente:
            os.utime(f, (t - 60, t - 60))

    res = procesar_bandeja(raiz, servicios, almacen, estabilidad_seg=10, ahora=t)
    estados = {r["archivo"]: r["estado"] for r in res}
    assert estados == {"a.csv": "ERROR", ARCH["wms_legacy"]: "PROCESADO", ARCH["sap_xml"]: "PROCESADO"}
    assert (raiz / "entrada" / E / "wms_legacy" / "subiendo.txt.part").exists()   # temporal: no se toca
    assert reciente.exists()                                                        # todavía se está escribiendo
    hecho = raiz / "procesados" / E / "2026-12-02" / ARCH["wms_legacy"]
    assert hecho.exists() and json.loads(Path(str(hecho) + ".resultado.json").read_text())["remitos_validos"] == 8
    assert "No existe el mapeo" in (raiz / "errores" / E / "a.csv.error.txt").read_text()


# ------------------------------------------------------------------ extremo a extremo + API
@pytest.fixture
def cliente(tmp_path, almacen):
    from app.main import app
    with NominatimSimulado(GEO) as nom, TestClient(app) as c:
        app.state.almacen_config = almacen
        app.state.servicios_ingesta = _servicios(tmp_path, GeocodificadorNominatim(nom.url, intervalo_seg=0))
        yield c
        del app.state.almacen_config, app.state.servicios_ingesta


H = {"X-Empresa-Id": E}


def test_api_dia_completo_hasta_el_plan(cliente):
    for mid, arch in ARCH.items():
        with open(EJ / "archivos" / arch, "rb") as f:
            r = cliente.post("/api/v1/ingesta/archivo", headers=H, files={"archivo": (arch, f)},
                             data={"mapeo_id": mid, "fecha_operacion": "2026-12-02"})
        assert r.status_code == 200, r.text
    dia = cliente.get("/api/v1/ingesta/pedidos", params={"fecha": "2026-12-02"}, headers=H).json()
    assert len(dia["pedidos"]) == 18  # 20 remitos válidos -> 18 nodos
    assert sorted(map(tuple, (c["remitos"] for c in dia["consolidaciones"]))) == [
        ("R-1001", "R-1002"), ("R-1004", "X-4001")]

    t = cliente.post("/api/v1/ingesta/optimizar", params={"fecha": "2026-12-02"}, headers=H).json()
    fin = time.time() + 90
    while (t := cliente.get(t["url_estado"], headers=H).json())["estado"] not in ("COMPLETADO", "ERROR"):
        assert time.time() < fin
        time.sleep(0.3)
    res = t["resultado"]
    paradas = {p["pedido_id"]: p for r in res["rutas"] for p in r["paradas"]}
    rech = {r["pedido_id"]: r["codigo"] for r in res["rechazados"]}
    assert rech == {"S-2002": "CONFLICTO_VENTANA_ZONA", "C-3001": "SIN_VEHICULO_HABILITADO_TAGS",
                    "C-3004": "SIN_VEHICULO_CON_RAMPA"}
    cons = next(p for k, p in paradas.items() if k.startswith("C-ALMACEN_CABALLITO"))
    assert cons["remitos_origen"] == ["R-1004", "X-4001"]


def test_api_validaciones(cliente, almacen):
    f = {"archivo": ("a.txt", io.BytesIO(b"x"))}
    assert cliente.post("/api/v1/ingesta/archivo", headers=H, files=f).status_code == 400          # sin mapeo
    assert cliente.post("/api/v1/ingesta/archivo", headers=H, files=f,
                        data={"mapeo_id": "../../secreto"}).status_code == 404
    otro = almacen.mapeo(E, "ventas_csv").model_copy(update={"empresa_id": "OTRA"})
    assert cliente.post("/api/v1/ingesta/archivo", headers=H, files=f,
                        data={"mapeo": otro.model_dump_json()}).status_code == 403
    r = cliente.post("/api/v1/ingesta/registros", headers=H, json={"mapeo_id": "ventas_csv", "registros": []})
    assert r.status_code == 422                                                                     # no es json
    r = cliente.post("/api/v1/ingesta/registros", headers=H, json={
        "mapeo_id": "api_json", "fecha_operacion": "2026-12-09", "registros": {"remitos": [
            {"numero": "W-1", "cliente": "C", "destino": {"lat": -34.6, "lon": -58.4},
             "items": [{"contenedor": "CAJA_ESTANDAR", "cantidad": 1}]}]}})
    assert r.status_code == 200 and r.json()["remitos_validos"] == 1
    assert set(cliente.get("/api/v1/ingesta/mapeos", headers=H).json()) == set(ARCH) | {"api_json"}
    assert cliente.post("/api/v1/ingesta/optimizar", params={"fecha": "2030-01-01"}, headers=H).status_code == 409
    r = cliente.put("/api/v1/ingesta/geocodificacion", headers=H,
                    json={"direccion": "Calle Falsa 123", "lat": -34.6, "lon": -58.4})
    assert r.status_code == 204


def test_api_limite_de_tamano(cliente, monkeypatch):
    monkeypatch.setenv("VRP_INGESTA_MAX_MB", "0.001")
    r = cliente.post("/api/v1/ingesta/archivo", headers=H, files={"archivo": ("a.csv", io.BytesIO(b"x" * 5000))},
                     data={"mapeo_id": "ventas_csv"})
    assert r.status_code == 413
