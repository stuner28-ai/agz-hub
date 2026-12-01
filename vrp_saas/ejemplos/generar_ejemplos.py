"""Genera la configuración y los archivos de ejemplo de la Fase 3 a partir de una única especificación.

    python ejemplos/generar_ejemplos.py

Produce, para la empresa TENANT_LOGISTICA_DEMO:
  config/empresas/TENANT_LOGISTICA_DEMO/operacion.json        (flota, catálogo, zonas... del test de estrés)
  config/empresas/TENANT_LOGISTICA_DEMO/mapeos/*.json         (un mapeo por fuente)
  archivos/remitos_wms_2026-12-02.txt    ancho fijo, layout de EJEMPLO tipo WMS legacy (no es el layout real de
                                         InfoLog: cada empresa declara el suyo en el mapeo)
  archivos/remitos_sap_2026-12-02.xml    XML con remitos anidados; dos sólo con dirección (se geocodifican)
  archivos/remitos_ventas_2026-12-02.csv CSV latin-1, ';' y coma decimal
  archivos/remitos_planilla_2026-12-02.xlsx  planilla Excel con horas como celdas de hora

Las filas con errores son intencionales (cuarentena) y están marcadas en los comentarios.
"""
from __future__ import annotations

import csv
import io
import json
from datetime import time
from pathlib import Path

AQUI = Path(__file__).resolve().parent
EMPRESA = "TENANT_LOGISTICA_DEMO"
CONFIG = AQUI / "config" / "empresas" / EMPRESA
ARCHIVOS = AQUI / "archivos"
STRESS = AQUI.parent / "tests" / "datos" / "stress_test.json"

# ---------------------------------------------------------------------------- 1. WMS legacy (ancho fijo)
COLUMNAS = [("NRO_REMITO", 12), ("COD_CLIENTE", 26), ("LAT", 11), ("LON", 11), ("ZONA", 6), ("HDESDE", 4),
            ("HHASTA", 4), ("RUBRO", 3), ("TEMP", 3), ("TMAX", 3), ("HABIL", 40), ("BULTO", 4), ("CANT", 5),
            ("KILOS", 10), ("PRIO", 2)]
WMS = [  # NRO, CLIENTE, LAT, LON, ZONA, DESDE, HASTA, RUBRO, TEMP, TMAX, HABIL, BULTO, CANT, KILOS, PRIO
    ("R-1001", "SUPER_PALERMO", "-34.580000", "-58.425000", "CABA", "0700", "1100", "ALI", "AMB", "", "", "ROL", "6", "1800,00", "1"),
    ("R-1002", "SUPER_PALERMO", "-34.580000", "-58.425000", "CABA", "0700", "1100", "ALI", "AMB", "", "", "CJA", "20", "160,00", "1"),  # se consolida con R-1001
    ("R-1003", "SUPER_BELGRANO", "-34.562000", "-58.456000", "CABA", "0800", "1200", "ALI", "AMB", "", "", "ROL", "8", "2400,00", "1"),
    ("R-1004", "ALMACEN_CABALLITO", "-34.618000", "-58.440000", "CABA", "0900", "1300", "ALI", "AMB", "", "", "CJA", "60", "480,00", "1"),
    ("R-1005", "FERRETERIA_AVELLANEDA", "-34.662000", "-58.365000", "GBA", "0800", "1600", "GEN", "AMB", "", "", "PAL", "4", "1600,00", "1"),
    ("R-1006", "DISTRIBUIDORA_LANUS", "-34.706000", "-58.392000", "GBA", "0700", "1500", "ALI", "AMB", "", "", "PAL", "6", "3000,00", "1"),
    ("R-1006", "DISTRIBUIDORA_LANUS", "-34.706000", "-58.392000", "GBA", "0700", "1500", "ALI", "AMB", "", "", "PAL", "4", "2000,00", "1"),  # 2.ª línea
    ("R-1007", "HOSPITAL_ITALIANO_FARMACIA", "-34.606500", "-58.425500", "CABA", "0700", "1000", "FAR", "REF", "45", "ANMAT_GDP", "CJA", "40", "200,00", "10"),
    ("R-1008", "QUIMICA_DOCK_SUD", "-34.645000", "-58.340000", "GBA", "0800", "1400", "QUI", "AMB", "", "CARGA_PELIGROSA_CLASE_3", "PAL", "6", "3600,00", "5"),
    ("R-1090", "CLIENTE_ERROR", "-34.600000", "-58.400000", "CABA", "0800", "1200", "ALI", "AMB", "", "", "XYZ", "3", "30,00", "1"),  # CUARENTENA: bulto sin traducción
    ("R-1091", "CLIENTE_ERROR", "-34.600000", "-58.400000", "CABA", "0800", "1200", "ALI", "AMB", "", "", "CJA", "3", "30,00", "1"),
    ("R-1091", "CLIENTE_ERROR", "-34.600000", "-58.400000", "CABA", "0900", "1200", "ALI", "AMB", "", "", "CJA", "2", "20,00", "1"),  # CUARENTENA: ventana distinta en el mismo remito
]

# ---------------------------------------------------------------------------- 2. SAP (XML)
SAP = [  # numero, cliente, zona, desde, hasta, rubro, temp, habil, lineas, (lat, lon) | (calle, altura, localidad)
    ("S-2001", "PUESTO_MERCADO_ABASTO", "Z_MERCADO_ABASTO", "05:30", "09:00", "ALIMENTO", "AMBIENTE", "SENASA",
     [("CAJA_ESTANDAR", 50, 500)], (-34.604, -58.411)),
    ("S-2002", "OFICINA_MICROCENTRO", "Z_MICROCENTRO", "14:00", "18:00", "GENERAL", "AMBIENTE", "",
     [("CAJA_ESTANDAR", 15, 90)], (-34.604, -58.375)),
    ("S-2003", "KIOSCO_MICROCENTRO", "Z_MICROCENTRO", "07:00", "12:00", "ALIMENTO", "AMBIENTE", "",
     [("CAJA_ESTANDAR", 30, 210)], (-34.607, -58.377)),
    ("S-2004", "SUPER_VICENTE_LOPEZ", "Z_GBA", "10:00", "14:00", "ALIMENTO", "AMBIENTE", "",
     [("ROLL_CONTAINER", 5, 1500)], ("Av. del Libertador", "1500", "Vicente López")),       # se geocodifica
    ("S-2005", "CORRALON_SAN_ISIDRO", "Z_GBA", "09:00", "17:00", "GENERAL", "AMBIENTE", "",
     [("PALLET_ARLOG", 3, 2100)], ("Av. Centenario", "800", "San Isidro")),                 # se geocodifica
    ("S-2006", "PINTURERIA_QUILMES", "Z_GBA", "09:00", "15:00", "QUIMICO_PELIGROSO", "AMBIENTE",
     "CARGA_PELIGROSA_CLASE_3", [("PALLET_ARLOG", 3, 1800)], (-34.724, -58.254)),
]

# ---------------------------------------------------------------------------- 3. Ventas (CSV latin-1)
CSV_FILAS = [  # Remito;Cliente;Latitud;Longitud;Zona;Desde;Hasta;Rubro;Frío;Habilitaciones;Bulto;Cantidad;Kg
    ("C-3001", "JOYERÍA_PUERTO_MADERO", "-34,611", "-58,363", "Z_CABA", "10:00", "16:00", "Valores", "No", "CUSTODIA", "Caja", "2", "10"),
    ("C-3002", "RESTAURANTE_RECOLETA", "-34,588", "-58,393", "Z_CABA", "08:00", "11:30", "Alimentos", "Sí", "SENASA", "Caja", "25", "250"),
    ("C-3003", "DROGUERÍA_SAAVEDRA", "-34,553", "-58,485", "Z_CABA", "09:00", "15:00", "Farmacia", "No", "ANMAT_GDP", "Caja", "30", "150"),
    ("C-3004", "PUESTO_ABASTO_ROLLS", "-34,6035", "-58,4105", "Z_MERCADO_ABASTO", "06:00", "10:00", "Alimentos", "No", "", "Roll", "2", "300"),
    ("C-3005", "PUESTO_ABASTO_VERDURAS", "-34,6045", "-58,412", "Z_MERCADO_ABASTO", "08:30", "10:30", "Alimentos", "No", "SENASA", "Caja", "80", "800"),
    ("C-3006", "CLIENTE_ERROR", "abc", "-58,4", "Z_CABA", "08:00", "12:00", "Alimentos", "No", "", "Caja", "1", "5"),  # CUARENTENA: latitud inválida
]

# ---------------------------------------------------------------------------- 4. Planilla (XLSX)
XLSX_FILAS = [  # Remito, Cliente, Latitud, Longitud, Zona, Desde, Hasta, Tipo, Cantidad, Kg
    (4001, "ALMACEN_CABALLITO", -34.618, -58.44, "Z_CABA", time(9, 0), time(13, 0), "CJA", 20, 160.0),  # se consolida con R-1004 (otro archivo)
    (4002, None, -34.62, -58.43, "Z_CABA", time(9, 0), time(13, 0), "CJA", 5, 40.0),  # CUARENTENA: sin cliente
]

MAPEOS = {
    "wms_legacy": {
        "descripcion": "WMS legacy, archivo de ancho fijo (layout de ejemplo), una fila por línea de remito",
        "formato": "ancho_fijo",
        "lector": {"encoding": "latin-1", "lineas_a_omitir": 1, "columnas": []},  # columnas: se completan abajo
        "campos": {
            "id": {"columna": "NRO_REMITO"},
            "cliente_id": {"columna": "COD_CLIENTE", "requerido": True},
            "lat": {"columna": "LAT", "tipo": "decimal"},
            "lon": {"columna": "LON", "tipo": "decimal"},
            "zona_id": {"columna": "ZONA", "valores": {"CABA": "Z_CABA", "GBA": "Z_GBA", "MCEN": "Z_MICROCENTRO",
                                                       "ABAS": "Z_MERCADO_ABASTO"}},
            "ventana_inicio": {"columna": "HDESDE", "tipo": "hora"},
            "ventana_fin": {"columna": "HHASTA", "tipo": "hora"},
            "clase_carga": {"columna": "RUBRO", "defecto": "GEN", "valores": {
                "ALI": "ALIMENTO", "FAR": "FARMA", "QUI": "QUIMICO_PELIGROSO", "GEN": "GENERAL"}},
            "rango_termico": {"columna": "TEMP", "defecto": "AMB",
                              "valores": {"AMB": "AMBIENTE", "REF": "REFRIGERADO_2_8"}},
            "tiempo_max_en_transito_min": {"columna": "TMAX", "tipo": "entero"},
            "tags_requeridos": {"columna": "HABIL", "tipo": "lista", "separador_lista": "|"},
            "prioridad": {"columna": "PRIO", "tipo": "entero", "defecto": 1},
        },
        "lineas": {
            "tipo_contenedor_id": {"columna": "BULTO", "valores": {
                "PAL": "PALLET_ARLOG", "ROL": "ROLL_CONTAINER", "CJA": "CAJA_ESTANDAR"}},
            "cantidad": {"columna": "CANT", "tipo": "entero"},
            "peso_neto_kg": {"columna": "KILOS", "tipo": "decimal", "separador_decimal": ","},
        },
        "politica_duplicados": "REEMPLAZAR",
    },
    "sap_xml": {
        "descripcion": "Exportación XML de remitos con líneas anidadas",
        "formato": "xml",
        "lector": {"registro": ".//Remito", "lineas": "Lineas/Linea"},
        "campos": {
            "id": {"columna": "@numero"},
            "cliente_id": {"columna": "Destinatario/@codigo", "requerido": True},
            "lat": {"columna": "Destinatario/Geo/@lat", "tipo": "decimal"},
            "lon": {"columna": "Destinatario/Geo/@lon", "tipo": "decimal"},
            "direccion": {"plantilla": "{Destinatario/Direccion/Calle} {Destinatario/Direccion/Altura}, "
                                       "{Destinatario/Direccion/Localidad}, Buenos Aires, Argentina"},
            "zona_id": {"columna": "Zona"},
            "ventana_inicio": {"columna": "Ventana/@desde", "tipo": "hora"},
            "ventana_fin": {"columna": "Ventana/@hasta", "tipo": "hora"},
            "clase_carga": {"columna": "Rubro", "defecto": "GENERAL"},
            "rango_termico": {"columna": "Temperatura", "defecto": "AMBIENTE"},
            "tags_requeridos": {"columna": "Habilitaciones", "tipo": "lista", "separador_lista": "|"},
        },
        "lineas": {
            "tipo_contenedor_id": {"columna": "linea/@tipo"},
            "cantidad": {"columna": "linea/Cantidad", "tipo": "entero"},
            "peso_neto_kg": {"columna": "linea/Kg", "tipo": "decimal"},
        },
        "politica_duplicados": "CUARENTENA",
    },
    "ventas_csv": {
        "descripcion": "Planilla de ventas exportada a CSV (latin-1, ';' y coma decimal)",
        "formato": "csv",
        "lector": {"encoding": "latin-1", "delimitador": ";"},
        "campos": {
            "id": {"columna": "Remito"},
            "cliente_id": {"columna": "Cliente", "requerido": True, "mayusculas": True},
            "lat": {"columna": "Latitud", "tipo": "decimal", "separador_decimal": ","},
            "lon": {"columna": "Longitud", "tipo": "decimal", "separador_decimal": ","},
            "zona_id": {"columna": "Zona"},
            "ventana_inicio": {"columna": "Desde", "tipo": "hora"},
            "ventana_fin": {"columna": "Hasta", "tipo": "hora"},
            "clase_carga": {"columna": "Rubro", "valores": {
                "Alimentos": "ALIMENTO", "Farmacia": "FARMA", "Valores": "VALORES", "Químicos": "QUIMICO_PELIGROSO"}},
            "rango_termico": {"columna": "Frío", "valores": {"Sí": "REFRIGERADO_2_8", "No": "AMBIENTE"}},
            "tags_requeridos": {"columna": "Habilitaciones", "tipo": "lista", "separador_lista": "+"},
        },
        "lineas": {
            "tipo_contenedor_id": {"columna": "Bulto", "valores": {
                "Pallet": "PALLET_ARLOG", "Roll": "ROLL_CONTAINER", "Caja": "CAJA_ESTANDAR"}},
            "cantidad": {"columna": "Cantidad", "tipo": "entero"},
            "peso_neto_kg": {"columna": "Kg", "tipo": "decimal", "separador_decimal": ","},
        },
    },
    "planilla_xlsx": {
        "descripcion": "Planilla Excel cargada a mano por el área comercial",
        "formato": "xlsx",
        "lector": {"hoja": "Pedidos", "fila_encabezado": 2},
        "campos": {
            "id": {"plantilla": "X-{Remito}"},
            "cliente_id": {"columna": "Cliente", "requerido": True},
            "lat": {"columna": "Latitud", "tipo": "decimal"},
            "lon": {"columna": "Longitud", "tipo": "decimal"},
            "zona_id": {"columna": "Zona"},
            "ventana_inicio": {"columna": "Desde", "tipo": "hora"},
            "ventana_fin": {"columna": "Hasta", "tipo": "hora"},
            "clase_carga": {"constante": "ALIMENTO"},
        },
        "lineas": {
            "tipo_contenedor_id": {"columna": "Tipo", "valores": {
                "PAL": "PALLET_ARLOG", "ROL": "ROLL_CONTAINER", "CJA": "CAJA_ESTANDAR"}},
            "cantidad": {"columna": "Cantidad", "tipo": "entero"},
            "peso_neto_kg": {"columna": "Kg", "tipo": "decimal"},
        },
    },
    "api_json": {
        "descripcion": "Webhook / API REST: un objeto por remito con destino y líneas anidadas",
        "formato": "json",
        "lector": {"registro": "remitos", "lineas": "items"},
        "campos": {
            "id": {"columna": "numero"},
            "cliente_id": {"columna": "cliente", "requerido": True},
            "lat": {"columna": "destino/lat", "tipo": "decimal"},
            "lon": {"columna": "destino/lon", "tipo": "decimal"},
            "direccion": {"columna": "destino/direccion"},
            "zona_id": {"columna": "zona"},
            "ventana_inicio": {"columna": "ventana/desde", "tipo": "hora"},
            "ventana_fin": {"columna": "ventana/hasta", "tipo": "hora"},
            "clase_carga": {"columna": "clase", "defecto": "GENERAL"},
            "rango_termico": {"columna": "temperatura", "defecto": "AMBIENTE"},
            "tags_requeridos": {"columna": "habilitaciones", "tipo": "lista"},
            "prioridad": {"columna": "prioridad", "tipo": "entero", "defecto": 1},
        },
        "lineas": {
            "tipo_contenedor_id": {"columna": "linea/contenedor"},
            "cantidad": {"columna": "linea/cantidad", "tipo": "entero"},
            "peso_neto_kg": {"columna": "linea/kg", "tipo": "decimal"},
        },
    },
}


def _ancho_fijo() -> tuple[str, list[dict]]:
    columnas, pos = [], 1
    for nombre, largo in COLUMNAS:
        columnas.append({"nombre": nombre, "inicio": pos, "largo": largo})
        pos += largo
    lineas = ["# EXPORTACION WMS - REMITOS PARA DISTRIBUCION - LAYOUT DE EJEMPLO"]
    for fila in WMS:
        lineas.append("".join(v.ljust(largo)[:largo] for v, (_, largo) in zip(fila, COLUMNAS)))
    return "\n".join(lineas) + "\n", columnas


def _xml() -> str:
    from xml.sax.saxutils import quoteattr, escape
    partes = ['<?xml version="1.0" encoding="UTF-8"?>', "<Remitos>"]
    for num, cli, zona, desde, hasta, rubro, temp, habil, lineas, lugar in SAP:
        partes.append(f"  <Remito numero={quoteattr(num)}>")
        partes.append(f"    <Destinatario codigo={quoteattr(cli)}>")
        if isinstance(lugar[0], float):
            partes.append(f'      <Geo lat="{lugar[0]}" lon="{lugar[1]}"/>')
        else:
            partes.append(f"      <Direccion><Calle>{escape(lugar[0])}</Calle><Altura>{lugar[1]}</Altura>"
                          f"<Localidad>{escape(lugar[2])}</Localidad></Direccion>")
        partes.append("    </Destinatario>")
        partes.append(f"    <Zona>{zona}</Zona><Ventana desde=\"{desde}\" hasta=\"{hasta}\"/>")
        partes.append(f"    <Rubro>{rubro}</Rubro><Temperatura>{temp}</Temperatura>")
        if habil:
            partes.append(f"    <Habilitaciones>{habil}</Habilitaciones>")
        partes.append("    <Lineas>")
        for tipo, cant, kg in lineas:
            partes.append(f'      <Linea tipo="{tipo}"><Cantidad>{cant}</Cantidad><Kg>{kg}</Kg></Linea>')
        partes.append("    </Lineas>")
        partes.append("  </Remito>")
    partes.append("</Remitos>")
    return "\n".join(partes) + "\n"


def _csv() -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";", lineterminator="\r\n")
    w.writerow(["Remito", "Cliente", "Latitud", "Longitud", "Zona", "Desde", "Hasta", "Rubro", "Frío",
                "Habilitaciones", "Bulto", "Cantidad", "Kg"])
    w.writerows(CSV_FILAS)
    return buf.getvalue().encode("latin-1")


def xlsx_bytes() -> bytes:
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.title = "Pedidos"
    ws.append(["Pedidos para distribución (área comercial)"])
    ws.append(["Remito", "Cliente", "Latitud", "Longitud", "Zona", "Desde", "Hasta", "Tipo", "Cantidad", "Kg"])
    for fila in XLSX_FILAS:
        ws.append(list(fila))
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def generar() -> None:
    (CONFIG / "mapeos").mkdir(parents=True, exist_ok=True)
    ARCHIVOS.mkdir(parents=True, exist_ok=True)
    stress = json.loads(STRESS.read_text(encoding="utf-8"))
    operacion = {k: stress[k] for k in ("catalogo_contenedores", "depositos", "flota", "zonas",
                                        "reglas_incompatibilidad", "configuracion")}
    operacion["consolidacion"] = {"activa": True, "precision_coordenadas": 5}
    (CONFIG / "operacion.json").write_text(json.dumps(operacion, ensure_ascii=False, indent=2) + "\n", "utf-8")

    txt, columnas = _ancho_fijo()
    MAPEOS["wms_legacy"]["lector"]["columnas"] = columnas
    for mid, m in MAPEOS.items():
        (CONFIG / "mapeos" / f"{mid}.json").write_text(
            json.dumps({"id": mid, "empresa_id": EMPRESA, **m}, ensure_ascii=False, indent=2) + "\n", "utf-8")
    (ARCHIVOS / "remitos_wms_2026-12-02.txt").write_bytes(txt.encode("latin-1"))
    (ARCHIVOS / "remitos_sap_2026-12-02.xml").write_text(_xml(), "utf-8")
    (ARCHIVOS / "remitos_ventas_2026-12-02.csv").write_bytes(_csv())
    (ARCHIVOS / "remitos_planilla_2026-12-02.xlsx").write_bytes(xlsx_bytes())
    print(f"Ejemplos generados en {AQUI}")


if __name__ == "__main__":
    generar()
