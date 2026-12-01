"""Configuración por empresa en disco (Fase 3; en la Fase 4 pasa a la base de datos):

    {VRP_CONFIG_DIR}/empresas/{empresa_id}/operacion.json        catálogo, depósitos, flota, zonas, reglas, config
    {VRP_CONFIG_DIR}/empresas/{empresa_id}/mapeos/{mapeo_id}.json  un mapeo por fuente de datos
"""
from __future__ import annotations

import json
import os
import re
from datetime import date
from pathlib import Path

from app.cdm import Pedido, SolicitudOptimizacion

from .modelos import ID_SEGURO, ConsolidacionConfig, MapeoEmpresa

_ID = re.compile(ID_SEGURO)


class ConfiguracionInexistente(LookupError):
    pass


class AlmacenConfiguracion:
    def __init__(self, raiz: str | Path | None = None):
        self.raiz = Path(raiz or os.getenv("VRP_CONFIG_DIR", "config"))

    def _empresa(self, empresa_id: str) -> Path:
        if not _ID.match(empresa_id):
            raise ConfiguracionInexistente(f"empresa_id inválido: {empresa_id!r}")
        return self.raiz / "empresas" / empresa_id

    def mapeo(self, empresa_id: str, mapeo_id: str) -> MapeoEmpresa:
        if not _ID.match(mapeo_id):
            raise ConfiguracionInexistente(f"mapeo_id inválido: {mapeo_id!r}")
        ruta = self._empresa(empresa_id) / "mapeos" / f"{mapeo_id}.json"
        if not ruta.is_file():
            raise ConfiguracionInexistente(f"No existe el mapeo '{mapeo_id}' para la empresa '{empresa_id}'")
        m = MapeoEmpresa.model_validate_json(ruta.read_text(encoding="utf-8"))
        if m.empresa_id != empresa_id or m.id != mapeo_id:
            raise ConfiguracionInexistente(f"El archivo del mapeo '{mapeo_id}' declara otra empresa o id")
        return m

    def mapeos(self, empresa_id: str) -> list[str]:
        d = self._empresa(empresa_id) / "mapeos"
        return sorted(p.stem for p in d.glob("*.json")) if d.is_dir() else []

    def operacion(self, empresa_id: str) -> dict:
        ruta = self._empresa(empresa_id) / "operacion.json"
        if not ruta.is_file():
            raise ConfiguracionInexistente(f"La empresa '{empresa_id}' no tiene operacion.json")
        return json.loads(ruta.read_text(encoding="utf-8"))

    def consolidacion(self, empresa_id: str) -> ConsolidacionConfig:
        return ConsolidacionConfig.model_validate(self.operacion(empresa_id).get("consolidacion", {}))

    def solicitud(self, empresa_id: str, fecha: date, pedidos: list[Pedido]) -> SolicitudOptimizacion:
        op = {k: v for k, v in self.operacion(empresa_id).items() if k != "consolidacion"}
        return SolicitudOptimizacion.model_validate({
            **op, "empresa_id": empresa_id, "fecha_operacion": fecha,
            "pedidos": [p.model_dump(mode="json") for p in pedidos]})
