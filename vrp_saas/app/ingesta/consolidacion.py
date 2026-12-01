"""Consolidación pre-ruteo: varios remitos que se descargan juntos se convierten en UN nodo del solver.

Clave de agrupación: cliente + punto (coordenadas redondeadas) + ventana + rango térmico + clase de carga + zona.
  * La clase de carga entra en la clave: no se juntan en una parada cargas que la matriz de incompatibilidad
    obligaría a separar (el solver decide si pueden ir en el mismo vehículo).
  * Un solo tiempo fijo de arribo por parada (es el beneficio de consolidar) + el variable de todos los bultos.
  * Tags: unión; tiempo máx. en tránsito: el más exigente; prioridad: la mayor.
"""
from __future__ import annotations

import hashlib
from typing import Iterable

from app.cdm import LineaPedido, Pedido

from .modelos import Consolidacion, ConsolidacionConfig


def _clave(p: Pedido, precision: int) -> tuple:
    v = p.ventana
    return (p.cliente_id, round(p.ubicacion.lat, precision), round(p.ubicacion.lon, precision),
            (v.inicio, v.fin) if v else None, p.rango_termico, p.clase_carga, p.zona_id)


def _remitos(p: Pedido) -> list[str]:
    return p.remitos_origen or [p.id]


def consolidar(pedidos: Iterable[Pedido], cfg: ConsolidacionConfig) -> tuple[list[Pedido], list[Consolidacion]]:
    pedidos = list(pedidos)
    if not cfg.activa:
        return pedidos, []
    grupos: dict[tuple, list[Pedido]] = {}
    for p in pedidos:
        grupos.setdefault(_clave(p, cfg.precision_coordenadas), []).append(p)
    salida: list[Pedido] = []
    consolidaciones: list[Consolidacion] = []
    for grupo in grupos.values():
        if len(grupo) == 1:
            salida.append(grupo[0])
            continue
        remitos = sorted({r for p in grupo for r in _remitos(p)})
        base = grupo[0]
        lineas: list[LineaPedido] = [ln for p in grupo for ln in p.lineas]
        if cfg.agrupar_lineas_mismo_contenedor:
            por_tipo: dict[str, LineaPedido] = {}
            for ln in lineas:
                a = por_tipo.get(ln.tipo_contenedor_id)
                por_tipo[ln.tipo_contenedor_id] = ln if a is None else LineaPedido(
                    tipo_contenedor_id=ln.tipo_contenedor_id, cantidad=a.cantidad + ln.cantidad,
                    peso_neto_kg=a.peso_neto_kg + ln.peso_neto_kg)
            lineas = list(por_tipo.values())
        limites = [p.tiempo_max_en_transito_min for p in grupo if p.tiempo_max_en_transito_min]
        fijos = [p.tiempo_fijo_arribo_seg for p in grupo if p.tiempo_fijo_arribo_seg is not None]
        pid = f"C-{base.cliente_id}-{hashlib.sha1('|'.join(remitos).encode()).hexdigest()[:8]}"
        salida.append(base.model_copy(update={
            "id": pid,
            "lineas": lineas,
            "tags_requeridos": set().union(*(p.tags_requeridos for p in grupo)),
            "tiempo_max_en_transito_min": min(limites) if limites else None,
            "tiempo_fijo_arribo_seg": max(fijos) if fijos else None,
            "prioridad": max(p.prioridad for p in grupo),
            "remitos_origen": remitos,
        }))
        consolidaciones.append(Consolidacion(pedido_id=pid, remitos=remitos))
    return salida, consolidaciones
