"""Adaptadores de lectura: cada formato de origen -> secuencia uniforme de RegistroCrudo (dict plano por fila).

El resto del pipeline no sabe de qué formato vino el dato. Un registro con varias líneas (XML/JSON anidado) se
"despliega" en una fila por línea, con los campos de cabecera repetidos, igual que en un CSV de remitos.

Claves de los registros:
  * CSV / XLSX: texto del encabezado de cada columna.
  * Ancho fijo: `nombre` de cada columna del layout.
  * XML: ruta relativa al registro ("Cliente/Codigo"), atributos con "@" ("@numero", "Cliente/@id").
         Los campos de cada línea van con prefijo "linea/" ("linea/@tipo", "linea/Cantidad").
  * JSON: igual que XML, con "/" para objetos anidados y "linea/" para las líneas.
"""
from __future__ import annotations

import csv
import io
import json
from dataclasses import dataclass
from typing import Any, Iterator, Optional

from .modelos import FormatoFuente, MapeoEmpresa, OpcionesLector


class ErrorFormato(Exception):
    """El archivo completo no puede leerse (formato, encoding, hoja o estructura). Va a cuarentena como lote."""


@dataclass
class RegistroCrudo:
    fila: int
    datos: dict[str, Any]


def leer(contenido: bytes | list | dict, mapeo: MapeoEmpresa) -> Iterator[RegistroCrudo]:
    op = mapeo.lector
    f = mapeo.formato
    if f == FormatoFuente.CSV:
        return _csv(_texto(contenido, op), op)
    if f == FormatoFuente.XLSX:
        return _xlsx(contenido, op)
    if f == FormatoFuente.ANCHO_FIJO:
        return _ancho_fijo(_texto(contenido, op), op)
    if f == FormatoFuente.XML:
        return _xml(contenido, op)
    return _json(contenido, op)


def _texto(contenido, op: OpcionesLector) -> str:
    if not isinstance(contenido, (bytes, bytearray)):
        raise ErrorFormato("Se esperaba un archivo")
    try:
        return bytes(contenido).decode(op.encoding)
    except (UnicodeDecodeError, LookupError) as e:
        raise ErrorFormato(f"No se pudo decodificar con encoding '{op.encoding}': {e}") from e


def _vacia(valores) -> bool:
    return all(v is None or (isinstance(v, str) and not v.strip()) for v in valores)


# ---------------------------------------------------------------------------- CSV
def _csv(texto: str, op: OpcionesLector) -> Iterator[RegistroCrudo]:
    delim = op.delimitador
    if delim is None:
        try:
            delim = csv.Sniffer().sniff(texto[:8192], delimiters=",;\t|").delimiter
        except csv.Error:
            delim = ","
    lector = csv.reader(io.StringIO(texto), delimiter=delim)
    encabezado: Optional[list[str]] = None
    for fila in lector:
        n = lector.line_num
        if n < op.fila_encabezado:
            continue
        if encabezado is None:
            encabezado = [c.strip() for c in fila]
            if len(set(encabezado)) != len(encabezado):
                raise ErrorFormato(f"Encabezados duplicados en la fila {n}: {encabezado}")
            continue
        if _vacia(fila):
            continue
        yield RegistroCrudo(n, dict(zip(encabezado, fila)))
    if encabezado is None:
        raise ErrorFormato("El CSV no tiene fila de encabezados")


# ---------------------------------------------------------------------------- XLSX
def _xlsx(contenido, op: OpcionesLector) -> Iterator[RegistroCrudo]:
    from openpyxl import load_workbook

    try:
        wb = load_workbook(io.BytesIO(contenido), read_only=True, data_only=True)
    except Exception as e:
        raise ErrorFormato(f"No es un .xlsx válido: {e}") from e
    try:
        if op.hoja is not None and op.hoja not in wb.sheetnames:
            raise ErrorFormato(f"No existe la hoja '{op.hoja}'. Hojas: {wb.sheetnames}")
        ws = wb[op.hoja] if op.hoja else wb.worksheets[0]
        encabezado: Optional[list[str]] = None
        for n, fila in enumerate(ws.iter_rows(values_only=True), start=1):
            if n < op.fila_encabezado:
                continue
            if encabezado is None:
                encabezado = ["" if c is None else str(c).strip() for c in fila]
                continue
            if _vacia(fila):
                continue
            yield RegistroCrudo(n, {k: v for k, v in zip(encabezado, fila) if k})
        if encabezado is None:
            raise ErrorFormato("La hoja no tiene fila de encabezados")
    finally:
        wb.close()


# ---------------------------------------------------------------------------- ancho fijo
def _ancho_fijo(texto: str, op: OpcionesLector) -> Iterator[RegistroCrudo]:
    for n, linea in enumerate(texto.splitlines(), start=1):
        if n <= op.lineas_a_omitir or not linea.strip():
            continue
        yield RegistroCrudo(n, {c.nombre: linea[c.inicio - 1:c.inicio - 1 + c.largo].strip() for c in op.columnas})


# ---------------------------------------------------------------------------- XML (defusedxml: sin XXE ni bombas)
def _aplanar_xml(elem, prefijo: str, excluir: set[int], salida: dict) -> None:
    for k, v in elem.attrib.items():
        salida[f"{prefijo}@{k}"] = v
    hijos = list(elem)
    if not hijos and elem.text is not None and elem.text.strip():
        salida[prefijo.rstrip("/") or "."] = elem.text.strip()
    for h in hijos:
        if id(h) in excluir:
            continue
        _aplanar_xml(h, f"{prefijo}{h.tag}/", excluir, salida)


def _xml(contenido, op: OpcionesLector) -> Iterator[RegistroCrudo]:
    from defusedxml import ElementTree as ET
    from defusedxml.common import DefusedXmlException

    try:
        raiz = ET.fromstring(contenido)
    except (ET.ParseError, DefusedXmlException) as e:
        raise ErrorFormato(f"XML inválido o inseguro: {e}") from e
    registros = raiz.findall(op.registro)
    if not registros and raiz.tag == op.registro.rsplit("/", 1)[-1]:
        registros = [raiz]  # el documento es un único registro
    if not registros:
        raise ErrorFormato(f"No se encontraron registros '{op.registro}'")
    for n, reg in enumerate(registros, start=1):
        lineas = reg.findall(op.lineas) if op.lineas else []
        cab: dict[str, Any] = {}
        _aplanar_xml(reg, "", {id(x) for x in lineas}, cab)
        if not lineas:
            yield RegistroCrudo(n, cab)
        for ln in lineas:
            datos = dict(cab)
            _aplanar_xml(ln, "linea/", set(), datos)
            yield RegistroCrudo(n, datos)


# ---------------------------------------------------------------------------- JSON (API / webhooks)
def _aplanar_json(obj: dict, prefijo: str, excluir: Optional[str], salida: dict) -> None:
    for k, v in obj.items():
        if prefijo == "" and k == excluir:
            continue
        if isinstance(v, dict):
            _aplanar_json(v, f"{prefijo}{k}/", None, salida)
        else:
            salida[f"{prefijo}{k}"] = v


def _json(contenido, op: OpcionesLector) -> Iterator[RegistroCrudo]:
    if isinstance(contenido, (bytes, bytearray)):
        try:
            contenido = json.loads(contenido)
        except json.JSONDecodeError as e:
            raise ErrorFormato(f"JSON inválido: {e}") from e
    registros = contenido.get(op.registro) if isinstance(contenido, dict) and op.registro else contenido
    if not isinstance(registros, list):
        raise ErrorFormato("Se esperaba una lista de registros" + (f" en '{op.registro}'" if op.registro else ""))
    for n, reg in enumerate(registros, start=1):
        if not isinstance(reg, dict):
            raise ErrorFormato(f"El registro {n} no es un objeto")
        cab: dict[str, Any] = {}
        _aplanar_json(reg, "", op.lineas, cab)
        lineas = reg.get(op.lineas) if op.lineas else None
        if not lineas:
            yield RegistroCrudo(n, cab)
            continue
        for ln in lineas:
            datos = dict(cab)
            _aplanar_json(ln if isinstance(ln, dict) else {"valor": ln}, "linea/", None, datos)
            yield RegistroCrudo(n, datos)
