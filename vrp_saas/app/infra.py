"""Punto de composición: arma la infraestructura según el entorno.

  * Sin VRP_DB_URL (desarrollo local): configuración en archivos, SQLite para ingesta, cola en memoria,
    autenticación `cabecera_dev`. Es el modo de las fases 1 a 3.
  * Con VRP_DB_URL (producción): todo en PostgreSQL (RLS por empresa), cola distribuida, API keys, límites por
    plan, links de mapa firmados.

Otras variables: VRP_AUTH (api_key | cabecera_dev), VRP_SECRETO_ENLACES, VRP_SINCRONO_MAX_PEDIDOS.
"""
from __future__ import annotations

import logging
import os
import secrets
from dataclasses import dataclass
from typing import Optional

from fastapi import HTTPException

from app.cdm import SolicitudOptimizacion
from app.ingesta.configuracion import AlmacenConfiguracion
from app.ingesta.geocodificacion import GeocodificadorNominatim, ServicioGeocodificacion
from app.ingesta.pipeline import ServiciosIngesta
from app.seguridad import AutenticadorApiKey, AutenticadorDev, EnlacesFirmados
from app.trabajos.cola import ColaMemoria

log = logging.getLogger(__name__)


@dataclass
class Infra:
    modo: str                                   # local | base_de_datos
    almacen: AlmacenConfiguracion
    servicios_ingesta: Optional[ServiciosIngesta]  # None = se crean al primer uso (modo local)
    cola: object
    autenticador: object
    enlaces: EnlacesFirmados
    db: object = None
    empresas: object = None
    api_keys: object = None
    entregas: object = None

    def cerrar(self) -> None:
        if self.db is not None:
            self.db.cerrar()


def construir_infra(db_url: Optional[str] = None) -> Infra:
    url = db_url or os.getenv("VRP_DB_URL")
    modo_auth = os.getenv("VRP_AUTH", "api_key" if url else "cabecera_dev")
    secreto = os.getenv("VRP_SECRETO_ENLACES")
    if not secreto:
        secreto = secrets.token_urlsafe(32)
        if url:
            log.warning("VRP_SECRETO_ENLACES no definido: los links de mapa sólo valen en esta instancia")
    enlaces = EnlacesFirmados(secreto.encode())

    if not url:
        if modo_auth == "api_key":
            raise RuntimeError("VRP_AUTH=api_key requiere base de datos (VRP_DB_URL)")
        log.warning("Modo desarrollo: sin base de datos y autenticación por X-Empresa-Id. No usar en producción.")
        return Infra("local", AlmacenConfiguracion(), None, ColaMemoria(), AutenticadorDev(), enlaces)

    from app.persistencia.db import BaseDatos
    from app.persistencia.repos import (
        AlmacenConfiguracionDB,
        CacheGeocodificacionDB,
        ColaTrabajosDB,
        RegistroRemitosDB,
        RepoApiKeys,
        RepoEmpresas,
        RepoEntregas,
    )

    db = BaseDatos(url, pool_size=int(os.getenv("VRP_DB_POOL", "10")))
    geo_url = os.getenv("VRP_GEOCODER_URL")
    proveedor = GeocodificadorNominatim(geo_url, float(os.getenv("VRP_GEOCODER_INTERVALO_SEG", "1"))) if geo_url else None
    cola = ColaTrabajosDB(db)
    empresas = RepoEmpresas(db)
    api_keys = RepoApiKeys(db)
    if modo_auth == "cabecera_dev":
        log.warning("Base de datos con autenticación por X-Empresa-Id (cabecera_dev). No usar en producción.")
    autenticador = AutenticadorApiKey(api_keys) if modo_auth == "api_key" else AutenticadorDev()
    return Infra(
        "base_de_datos", AlmacenConfiguracionDB(db),
        ServiciosIngesta(ServicioGeocodificacion(CacheGeocodificacionDB(db), proveedor), RegistroRemitosDB(db)),
        cola, autenticador, enlaces, db=db, empresas=empresas, api_keys=api_keys,
        entregas=RepoEntregas(db, cola, empresas))


def validar_limites(infra: Optional[Infra], solicitud: SolicitudOptimizacion, sincrono: bool) -> None:
    """Límites del plan de la empresa (modo base de datos) + tope del endpoint síncrono (siempre)."""
    if sincrono:
        tope = int(os.getenv("VRP_SINCRONO_MAX_PEDIDOS", "300"))
        if len(solicitud.pedidos) > tope:
            raise HTTPException(413, f"{len(solicitud.pedidos)} pedidos superan el máximo síncrono ({tope}): "
                                     f"usar POST /api/v1/trabajos")
    if infra is None or infra.empresas is None:
        return
    emp = infra.empresas.obtener(solicitud.empresa_id)
    if emp is None or not emp["activa"]:
        raise HTTPException(403, "Empresa inexistente o inactiva")
    if len(solicitud.pedidos) > emp["max_pedidos_por_solicitud"]:
        raise HTTPException(422, f"{len(solicitud.pedidos)} pedidos superan el límite del plan "
                                 f"({emp['max_pedidos_por_solicitud']})")
    if solicitud.configuracion.tiempo_limite_seg > emp["max_tiempo_limite_seg"]:
        raise HTTPException(422, f"tiempo_limite_seg {solicitud.configuracion.tiempo_limite_seg} supera el límite "
                                 f"del plan ({emp['max_tiempo_limite_seg']} s)")
