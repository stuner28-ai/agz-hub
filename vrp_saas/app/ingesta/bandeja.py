"""Bandeja de entrada por carpetas: el punto de integración para SFTP y sistemas legacy (InfoLog, SAP, WMS).

El servidor SFTP (p.ej. OpenSSH con chroot por empresa) deposita archivos; este proceso los toma:

    {raiz}/entrada/{empresa_id}/{mapeo_id}/remitos_2026-12-02.txt      <- deja el sistema origen
    {raiz}/procesados/{empresa_id}/{fecha}/remitos_...txt (+ .resultado.json)
    {raiz}/errores/{empresa_id}/remitos_...txt (+ .error.txt)          <- mapeo inexistente, archivo ilegible

  * Sólo se toman archivos "estables" (sin modificar hace `estabilidad_seg`) y no temporales (.part, .tmp,
    ocultos): un SFTP puede estar escribiendo todavía.
  * Fecha de operación: la primera AAAA-MM-DD del nombre del archivo; si no tiene, la fecha local de hoy.
"""
from __future__ import annotations

import json
import logging
import re
import shutil
import time
from datetime import date
from pathlib import Path
from typing import Optional

from .configuracion import AlmacenConfiguracion, ConfiguracionInexistente
from .modelos import MotivoCuarentena
from .pipeline import ServiciosIngesta, procesar_lote

log = logging.getLogger(__name__)
_FECHA = re.compile(r"(\d{4}-\d{2}-\d{2})")
_TEMPORALES = (".part", ".tmp", ".filepart", ".crdownload")


def _fecha(nombre: str) -> date:
    m = _FECHA.search(nombre)
    if m:
        try:
            return date.fromisoformat(m.group(1))
        except ValueError:
            pass
    return date.today()


def _destino_libre(carpeta: Path, nombre: str) -> Path:
    carpeta.mkdir(parents=True, exist_ok=True)
    d = carpeta / nombre
    n = 1
    while d.exists():
        d = carpeta / f"{Path(nombre).stem}.{n}{Path(nombre).suffix}"
        n += 1
    return d


def procesar_bandeja(raiz: str | Path, servicios: ServiciosIngesta, almacen: AlmacenConfiguracion,
                     estabilidad_seg: float = 5.0, ahora: Optional[float] = None) -> list[dict]:
    """Procesa los archivos listos. Devuelve un resumen por archivo (para logs / monitoreo)."""
    raiz = Path(raiz)
    ahora = time.time() if ahora is None else ahora
    resumen = []
    entrada = raiz / "entrada"
    for archivo in sorted(entrada.glob("*/*/*")):
        if (not archivo.is_file() or archivo.name.startswith(".") or archivo.suffix.lower() in _TEMPORALES
                or ahora - archivo.stat().st_mtime < estabilidad_seg):
            continue
        empresa_id, mapeo_id = archivo.parent.parent.name, archivo.parent.name
        fecha = _fecha(archivo.name)
        try:
            mapeo = almacen.mapeo(empresa_id, mapeo_id)
            res = procesar_lote(archivo.read_bytes(), mapeo, empresa_id, fecha, servicios)
        except (ConfiguracionInexistente, PermissionError, OSError) as e:
            destino = _destino_libre(raiz / "errores" / empresa_id, archivo.name)
            shutil.move(str(archivo), destino)
            destino.with_name(destino.name + ".error.txt").write_text(str(e), encoding="utf-8")
            resumen.append({"archivo": archivo.name, "empresa_id": empresa_id, "estado": "ERROR", "detalle": str(e)})
            log.warning("Bandeja: %s -> errores (%s)", archivo, e)
            continue
        ilegible = any(q.motivo == MotivoCuarentena.FORMATO_ARCHIVO_INVALIDO for q in res.cuarentena)
        carpeta = (raiz / "errores" / empresa_id) if ilegible else (raiz / "procesados" / empresa_id / fecha.isoformat())
        destino = _destino_libre(carpeta, archivo.name)
        shutil.move(str(archivo), destino)
        destino.with_name(destino.name + ".resultado.json").write_text(
            json.dumps(res.model_dump(mode="json"), ensure_ascii=False, indent=2), encoding="utf-8")
        resumen.append({"archivo": archivo.name, "empresa_id": empresa_id, "lote_id": res.lote_id,
                        "estado": "ERROR" if ilegible else "PROCESADO", "fecha_operacion": fecha.isoformat(),
                        "remitos_validos": res.remitos_validos, "cuarentena": len(res.cuarentena),
                        "duplicados": len(res.duplicados_omitidos)})
    return resumen
