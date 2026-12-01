"""Aplica un MapeoEmpresa a los registros crudos y arma borradores de pedido CDM (uno por remito).

Reglas:
  * Las filas se agrupan por la clave externa (`campos.id`): un remito con N líneas suele venir en N filas.
  * Los campos de cabecera deben coincidir en todas las filas del remito (si no: ATRIBUTOS_INCONSISTENTES).
  * Un error en CUALQUIER fila manda el remito completo a cuarentena: rutear un remito con líneas faltantes es
    peor que no rutearlo. El resto del lote sigue.
"""
from __future__ import annotations

import string
from dataclasses import dataclass, field
from datetime import datetime, time
from typing import Any, Iterable, Optional

from .lectores import RegistroCrudo
from .modelos import Campo, FilaCuarentena, MapeoEmpresa, MotivoCuarentena, TipoCampo

_VERDADERO = {"si", "sí", "s", "true", "t", "1", "x", "y", "yes", "verdadero"}
_FALSO = {"no", "n", "false", "f", "0", "", "falso"}


class ErrorCampo(Exception):
    def __init__(self, motivo: MotivoCuarentena, detalle: str):
        super().__init__(detalle)
        self.motivo, self.detalle = motivo, detalle


def _crudo(campo: Campo, datos: dict[str, Any]) -> Any:
    if campo.constante is not None:
        return campo.constante
    if campo.plantilla is not None:
        partes = []
        for literal, nombre, _, _ in string.Formatter().parse(campo.plantilla):
            partes.append(literal)
            if nombre is not None:
                v = datos.get(nombre)
                partes.append("" if v is None else str(v).strip())
        texto = " ".join("".join(partes).split()).strip(" ,")
        return texto or None
    return datos.get(campo.columna)


def _numero(v: Any, campo: Campo) -> float:
    if isinstance(v, bool):
        raise ValueError("booleano")
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip().replace(" ", "")
    if campo.separador_decimal == ",":
        s = s.replace(".", "").replace(",", ".")
    else:
        s = s.replace(",", "")
    return float(s)


def _hora(v: Any, campo: Campo) -> str:
    if isinstance(v, datetime):
        return v.strftime("%H:%M")
    if isinstance(v, time):
        return v.strftime("%H:%M")
    if isinstance(v, float) and 0 <= v < 1:  # fracción de día (Excel)
        minutos = round(v * 24 * 60)
        return f"{minutos // 60:02d}:{minutos % 60:02d}"
    s = str(int(v)).zfill(4) if isinstance(v, (int, float)) else str(v).strip()
    for fmt in campo.formatos_hora:
        try:
            return datetime.strptime(s, fmt).strftime("%H:%M")
        except ValueError:
            continue
    raise ValueError(f"no coincide con {campo.formatos_hora}")


def _traducir(campo: Campo, nombre: str, v: Any) -> Any:
    if not campo.valores:
        return v
    clave = str(v).strip()
    if clave in campo.valores:
        return campo.valores[clave]
    por_mayuscula = {k.upper(): x for k, x in campo.valores.items()}
    if clave.upper() in por_mayuscula:
        return por_mayuscula[clave.upper()]
    if campo.estricto:
        raise ErrorCampo(MotivoCuarentena.VALOR_NO_MAPEADO,
                         f"'{nombre}': valor '{clave}' sin traducción (valores conocidos: {sorted(campo.valores)})")
    return v


def valor(campo: Campo, nombre: str, datos: dict[str, Any]) -> Any:
    v = _crudo(campo, datos)
    if isinstance(v, str):
        v = v.strip() or None
    if v is None:
        if campo.defecto is not None:
            v = campo.defecto
        elif campo.requerido:
            origen = campo.columna or campo.plantilla
            raise ErrorCampo(MotivoCuarentena.CAMPO_REQUERIDO_FALTANTE, f"'{nombre}' vacío (origen: {origen})")
        else:
            return None
    if campo.mayusculas and isinstance(v, str):
        v = v.upper()
    try:
        if campo.tipo == TipoCampo.LISTA:
            items = v if isinstance(v, list) else str(v).split(campo.separador_lista)
            items = [str(x).strip() for x in items if str(x).strip()]
            return [_traducir(campo, nombre, x) for x in items]
        v = _traducir(campo, nombre, v)
        if campo.tipo == TipoCampo.ENTERO:
            n = _numero(v, campo)
            if n != int(n):
                raise ValueError("no es entero")
            return int(n)
        if campo.tipo == TipoCampo.DECIMAL:
            return _numero(v, campo)
        if campo.tipo == TipoCampo.HORA:
            return _hora(v, campo)
        if campo.tipo == TipoCampo.BOOLEANO:
            s = str(v).strip().lower()
            if s in _VERDADERO:
                return True
            if s in _FALSO:
                return False
            raise ValueError("no es booleano")
        if isinstance(v, float) and v.is_integer():  # códigos numéricos leídos de Excel (1234.0)
            return str(int(v))
        return v if not isinstance(v, (int, float)) or isinstance(v, bool) else str(v)
    except ErrorCampo:
        raise
    except (ValueError, TypeError) as e:
        raise ErrorCampo(MotivoCuarentena.VALOR_INVALIDO,
                         f"'{nombre}': '{v}' no es {campo.tipo.value} válido ({e})") from e


@dataclass
class Borrador:
    """Remito ya traducido al vocabulario canónico, todavía sin validar contra el CDM (puede faltar geocodificar)."""

    clave: str
    filas: list[int]
    cabecera: dict[str, Any]
    lineas: list[dict[str, Any]] = field(default_factory=list)
    datos: dict[str, Any] = field(default_factory=dict)  # primer registro crudo (para cuarentena)

    def a_pedido_dict(self) -> dict[str, Any]:
        c = self.cabecera
        p: dict[str, Any] = {"id": self.clave, "cliente_id": c["cliente_id"],
                             "ubicacion": {"lat": c.get("lat"), "lon": c.get("lon"), "direccion": c.get("direccion")},
                             "lineas": self.lineas}
        if c.get("ventana_inicio") or c.get("ventana_fin"):
            p["ventana"] = {"inicio": c.get("ventana_inicio"), "fin": c.get("ventana_fin")}
        for k in ("zona_id", "tiempo_fijo_arribo_seg", "clase_carga", "rango_termico", "tiempo_max_en_transito_min",
                  "prioridad"):
            if c.get(k) is not None:
                p[k] = c[k]
        if c.get("tags_requeridos"):
            p["tags_requeridos"] = c["tags_requeridos"]
        return p


def transformar(registros: Iterable[RegistroCrudo], mapeo: MapeoEmpresa
                ) -> tuple[list[Borrador], list[FilaCuarentena], int]:
    """-> (borradores válidos, cuarentena, registros leídos). Mantiene el orden de aparición de los remitos."""
    grupos: dict[str, list[tuple[RegistroCrudo, dict, dict]]] = {}
    errores: dict[str, FilaCuarentena] = {}
    cuarentena: list[FilaCuarentena] = []
    leidos = 0
    campo_id = mapeo.campos["id"]
    for reg in registros:
        leidos += 1
        try:
            clave = valor(campo_id.model_copy(update={"requerido": True}), "id", reg.datos)
            clave = str(clave)
        except ErrorCampo as e:
            cuarentena.append(FilaCuarentena(fila=reg.fila, motivo=e.motivo, detalle=e.detalle, datos=reg.datos))
            continue
        grupos.setdefault(clave, [])
        if clave in errores:
            continue
        try:
            cab = {n: valor(c, n, reg.datos) for n, c in mapeo.campos.items() if n != "id"}
            lin = {n: valor(c, n, reg.datos) for n, c in mapeo.lineas.items()}
            for obligatorio in ("tipo_contenedor_id", "cantidad"):
                if lin.get(obligatorio) is None:
                    raise ErrorCampo(MotivoCuarentena.CAMPO_REQUERIDO_FALTANTE, f"Línea sin '{obligatorio}'")
            grupos[clave].append((reg, cab, lin))
        except ErrorCampo as e:
            errores[clave] = FilaCuarentena(fila=reg.fila, clave_externa=clave, motivo=e.motivo,
                                            detalle=f"Fila {reg.fila}: {e.detalle}", datos=reg.datos)

    borradores: list[Borrador] = []
    for clave, filas in grupos.items():
        if clave in errores:
            cuarentena.append(errores[clave])
            continue
        if not filas:
            continue
        cab0 = filas[0][1]
        distintos = sorted({k for _, cab, _ in filas[1:] for k in cab0 if cab.get(k) != cab0.get(k)})
        if distintos:
            cuarentena.append(FilaCuarentena(
                fila=filas[0][0].fila, clave_externa=clave, motivo=MotivoCuarentena.ATRIBUTOS_INCONSISTENTES,
                detalle=f"Las filas {[r.fila for r, _, _ in filas]} del remito difieren en {distintos}",
                datos=filas[0][0].datos))
            continue
        lineas = [{k: v for k, v in lin.items() if v is not None} for _, _, lin in filas]
        borradores.append(Borrador(clave, [r.fila for r, _, _ in filas], cab0, lineas, filas[0][0].datos))
    return borradores, cuarentena, leidos


def primera_fila(b: Optional[Borrador]) -> Optional[int]:
    return b.filas[0] if b and b.filas else None
