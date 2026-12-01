"""Orquestación de un lote: leer -> transformar -> idempotencia -> geocodificar -> validar CDM -> registrar -> consolidar.

Nunca frena el lote por una fila: cada problema queda en `cuarentena` con su motivo y el registro crudo.
Sólo un archivo ilegible como un todo (FORMATO_ARCHIVO_INVALIDO) deja el lote sin pedidos.
"""
from __future__ import annotations

import os
import threading
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Optional

from pydantic import ValidationError

from app import observabilidad as obs
from app.cdm import Pedido

from .consolidacion import consolidar
from .geocodificacion import (
    CacheGeocodificacion,
    ErrorGeocodificacion,
    GeocodificadorNominatim,
    ServicioGeocodificacion,
)
from .lectores import ErrorFormato, leer
from .modelos import (
    ConsolidacionConfig,
    FilaCuarentena,
    MapeoEmpresa,
    MotivoCuarentena,
    PoliticaDuplicados,
    ResultadoIngesta,
)
from .registro import Estado, RegistroRemitos, huella
from .transformador import transformar


@dataclass
class ServiciosIngesta:
    geocodificacion: ServicioGeocodificacion
    registro: RegistroRemitos


_servicios: Optional[ServiciosIngesta] = None
_lock = threading.Lock()


def servicios_desde_entorno() -> ServiciosIngesta:
    """Una instancia por proceso. VRP_DATOS_DIR (defecto ./datos), VRP_GEOCODER_URL, VRP_GEOCODER_INTERVALO_SEG."""
    global _servicios
    with _lock:
        if _servicios is None:
            datos = Path(os.getenv("VRP_DATOS_DIR", "datos"))
            url = os.getenv("VRP_GEOCODER_URL")
            proveedor = GeocodificadorNominatim(url, float(os.getenv("VRP_GEOCODER_INTERVALO_SEG", "1"))) if url else None
            _servicios = ServiciosIngesta(
                ServicioGeocodificacion(CacheGeocodificacion(datos / "geocache.sqlite"), proveedor),
                RegistroRemitos(datos / "remitos.sqlite"))
        return _servicios


def _errores_cdm(e: ValidationError) -> str:
    return "; ".join(f"{'.'.join(str(x) for x in err['loc'])}: {err['msg']}" for err in e.errors()[:5])


def procesar_lote(contenido: bytes | list | dict, mapeo: MapeoEmpresa, empresa_id: str, fecha: date,
                  servicios: ServiciosIngesta, lote_id: Optional[str] = None) -> ResultadoIngesta:
    if mapeo.empresa_id != empresa_id:
        raise PermissionError(f"El mapeo '{mapeo.id}' pertenece a otra empresa")
    res = ResultadoIngesta(lote_id=lote_id or uuid.uuid4().hex, empresa_id=empresa_id, mapeo_id=mapeo.id,
                           formato=mapeo.formato, fecha_operacion=fecha, recibido=datetime.now(timezone.utc),
                           registros_leidos=0, remitos_validos=0, pedidos=[])
    try:
        registros = list(leer(contenido, mapeo))
    except ErrorFormato as e:
        res.cuarentena.append(FilaCuarentena(motivo=MotivoCuarentena.FORMATO_ARCHIVO_INVALIDO, detalle=str(e)))
        return res
    borradores, cuarentena, res.registros_leidos = transformar(registros, mapeo)
    res.cuarentena.extend(cuarentena)
    geo, reg, est = servicios.geocodificacion, servicios.registro, res.geocodificacion

    def a_cuarentena(b, motivo: MotivoCuarentena, detalle: str) -> None:
        res.cuarentena.append(FilaCuarentena(fila=b.filas[0], clave_externa=b.clave, motivo=motivo,
                                             detalle=detalle, datos=b.datos))

    aceptados: list[tuple[str, str, Pedido]] = []
    proveedor_caido = False
    for b in borradores:
        pd = b.a_pedido_dict()
        h = huella(pd)
        estado = reg.estado(empresa_id, fecha, b.clave, h)
        if estado == Estado.IGUAL or (estado == Estado.DISTINTO and mapeo.politica_duplicados == PoliticaDuplicados.IGNORAR):
            res.duplicados_omitidos.append(b.clave)
            continue
        if estado == Estado.DISTINTO and mapeo.politica_duplicados == PoliticaDuplicados.CUARENTENA:
            a_cuarentena(b, MotivoCuarentena.CONFLICTO_VERSION,
                         "Ya existe una versión distinta de este remito para la fecha: revisar cuál es la correcta")
            continue

        u = pd["ubicacion"]
        if u.get("lat") is not None and u.get("lon") is not None:
            est.con_coordenadas += 1
        elif not u.get("direccion"):
            a_cuarentena(b, MotivoCuarentena.SIN_COORDENADAS, "El remito no trae coordenadas ni dirección")
            continue
        elif proveedor_caido:
            a_cuarentena(b, MotivoCuarentena.GEOCODIFICACION_FALLIDA,
                         "Geocodificador no disponible en este lote: reenviar más tarde")
            continue
        else:
            try:
                punto, motivo = geo.resolver(empresa_id, u["direccion"], mapeo.pais_geocodificacion)
            except ErrorGeocodificacion as e:
                proveedor_caido = True  # no insistir con cada fila: el resto del lote sigue sin esperas
                res.advertencias.append(str(e))
                a_cuarentena(b, MotivoCuarentena.GEOCODIFICACION_FALLIDA, f"{e}: reenviar más tarde")
                continue
            if punto is None:
                est.fallidas += 1
                motivo_q = (MotivoCuarentena.SIN_COORDENADAS if geo.proveedor is None
                            else MotivoCuarentena.GEOCODIFICACION_FALLIDA)
                a_cuarentena(b, motivo_q, f"{motivo}: '{u['direccion']}'")
                continue
            if punto.fuente in ("CACHE", "CORRECCION"):
                est.cache += 1
            else:
                est.consultas += 1
            u["lat"], u["lon"] = punto.lat, punto.lon
        try:
            pedido = Pedido.model_validate(pd)
        except ValidationError as e:
            a_cuarentena(b, MotivoCuarentena.VALIDACION_CDM, _errores_cdm(e))
            continue
        aceptados.append((b.clave, h, pedido))
        if estado == Estado.DISTINTO:
            res.reemplazados.append(b.clave)

    reg.guardar(empresa_id, fecha, res.lote_id, aceptados)
    res.remitos_validos = len(aceptados)
    res.pedidos, res.consolidaciones = consolidar([p for _, _, p in aceptados], mapeo.consolidacion)
    reg.registrar_lote(res)
    obs.INGESTA.labels("aceptado").inc(len(aceptados) - len(res.reemplazados))
    obs.INGESTA.labels("reemplazado").inc(len(res.reemplazados))
    obs.INGESTA.labels("duplicado").inc(len(res.duplicados_omitidos))
    obs.INGESTA.labels("cuarentena").inc(len(res.cuarentena))
    return res


def pedidos_del_dia(empresa_id: str, fecha: date, servicios: ServiciosIngesta,
                    cfg: Optional[ConsolidacionConfig] = None):
    """Todos los remitos aceptados para la fecha (de cualquier lote), consolidados -> listos para optimizar."""
    return consolidar(servicios.registro.remitos_del_dia(empresa_id, fecha), cfg or ConsolidacionConfig())
