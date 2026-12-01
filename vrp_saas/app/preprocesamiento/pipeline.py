"""Pre-procesador de reglas: calidad de datos, ventanas municipales y elegibilidad de vehículos.

Todo lo que puede decidirse sin combinatoria se resuelve aquí, ANTES del solver:
  * reduce el espacio de búsqueda (SetAllowedVehiclesForIndex recibe listas ya filtradas);
  * cada pedido infactible sale con el código exacto del primer filtro que vació su set de vehículos.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Callable, Optional

from app.cartografia import (
    INALCANZABLE,
    ErrorCartografia,
    Matrices,
    ProveedorHaversine,
    ProveedorMatriz,
    osrm_desde_entorno,
)
from app.cdm import (
    AnteFallaCartografia,
    CodigoRechazo,
    ProveedorCartografico,
    EtapaRechazo,
    Pedido,
    PedidoRechazado,
    SolicitudOptimizacion,
    Vehiculo,
    Zona,
    seg_a_hhmm,
)

from .consumos import (
    ESCALA_PISO,
    CapacidadEfectiva,
    Consumo,
    ContenedorDesconocido,
    a_int,
    calcular_consumo,
    capacidad_efectiva,
)


@dataclass
class NodoPedido:
    pedido: Pedido
    consumo: Consumo
    ventana_ini: int
    ventana_fin: int  # última llegada admisible (seg)
    idx_matriz: int
    vehiculos_permitidos: list[int] = field(default_factory=list)
    # Huella de piso escalada por vehículo (depende del alto interno de su compartimento). 0 si no es elegible.
    piso_int: list[int] = field(default_factory=list)

    def piso_m2(self, v: int) -> float:
        return self.piso_int[v] / ESCALA_PISO


@dataclass
class RedVial:
    """Matrices por perfil de ruteo; los tiempos se escalan por el factor_tiempo de cada vehículo."""

    flota: list[Vehiculo]
    por_perfil: dict[str, Matrices]
    proveedores: dict[str, ProveedorMatriz]  # el que efectivamente produjo cada matriz (para la geometría)
    _escalados: dict[tuple[str, float], list[list[int]]] = field(default_factory=dict)

    def clave(self, v: int) -> tuple[str, float]:
        return self.flota[v].perfil_ruteo, self.flota[v].factor_tiempo

    def tiempo_por_clave(self, clave: tuple[str, float]) -> list[list[int]]:
        if clave not in self._escalados:
            perfil, f = clave
            base = self.por_perfil[perfil].tiempo_seg
            self._escalados[clave] = base if f == 1.0 else [
                [t if t >= INALCANZABLE else int(math.ceil(t * f)) for t in fila] for fila in base]
        return self._escalados[clave]

    def tiempo(self, v: int) -> list[list[int]]:
        return self.tiempo_por_clave(self.clave(v))

    def distancia(self, v: int) -> list[list[int]]:
        return self.por_perfil[self.flota[v].perfil_ruteo].distancia_m


@dataclass
class ProblemaPreprocesado:
    solicitud: SolicitudOptimizacion
    nodos: list[NodoPedido]
    rechazados: list[PedidoRechazado]
    red: Optional[RedVial]
    idx_deposito: dict[str, int]  # deposito_id -> índice en las matrices
    capacidades: list[CapacidadEfectiva]
    horizonte: int
    proveedor_solicitado: str = "HAVERSINE"
    advertencias: list[str] = field(default_factory=list)

    @property
    def fuente_por_perfil(self) -> dict[str, str]:
        return {k: m.fuente for k, m in self.red.por_perfil.items()} if self.red else {}


def _rechazo(pedido_id: str, codigo: CodigoRechazo, detalle: str, etapa=EtapaRechazo.PREPROCESAMIENTO):
    return PedidoRechazado(pedido_id=pedido_id, codigo=codigo, etapa=etapa, detalle=detalle)


def ventana_efectiva(
    pedido: Pedido, zona: Optional[Zona], servicio_seg: int, horizonte: int
) -> tuple[int, int] | PedidoRechazado:
    """Intersecta la ventana del cliente con la ventana de circulación municipal de la zona.

    La ventana municipal exige que la descarga TERMINE dentro de ella: última llegada = fin_municipal - servicio.
    """
    ini = pedido.ventana.inicio_seg if pedido.ventana else 0
    fin = pedido.ventana.fin_seg if pedido.ventana else horizonte
    muni = zona.ventana_circulacion_municipal if zona else None
    if muni is None:
        return ini, fin
    ini_ef = max(ini, muni.inicio_seg)
    fin_ef = min(fin, muni.fin_seg - servicio_seg)
    if ini_ef > fin_ef:
        cliente = f"{pedido.ventana.inicio}-{pedido.ventana.fin}" if pedido.ventana else "sin restricción"
        return _rechazo(
            pedido.id,
            CodigoRechazo.CONFLICTO_VENTANA_ZONA,
            f"Ventana cliente {cliente} no se superpone con la ventana municipal de la zona "
            f"'{zona.id}' {muni.inicio}-{muni.fin} (descarga de {servicio_seg / 60:.0f} min debe "
            f"finalizar dentro de la ventana municipal).",
        )
    return ini_ef, fin_ef


# --------------------------------------------------------------------------------------------
# Cadena de filtros de elegibilidad. Orden = de lo más barato/estructural a lo más costoso.
# --------------------------------------------------------------------------------------------
@dataclass
class _Ctx:
    pedido: Pedido
    zona: Optional[Zona]
    consumo: Consumo
    tags_requeridos: set[str]
    ventana: tuple[int, int]
    idx: int
    flota: list[Vehiculo]
    _piso: dict[int, Optional[int]] = field(default_factory=dict)

    def piso_int(self, v: int) -> Optional[int]:
        """Huella de piso escalada en el compartimento del vehículo v (None = no entra por altura)."""
        if v not in self._piso:
            comp = self.flota[v].compartimento(self.pedido.rango_termico)
            m2 = self.consumo.piso_m2(comp.alto_interno_m if comp else None)
            self._piso[v] = None if m2 is None else a_int(m2, ESCALA_PISO)
        return self._piso[v]


@dataclass
class _Filtro:
    codigo: CodigoRechazo
    pasa: Callable[[_Ctx, int], bool]
    explicar: Callable[[_Ctx], str]


def _construir_filtros(sol: SolicitudOptimizacion, caps: list[CapacidadEfectiva], red: RedVial,
                       idx_dep: dict[str, int]) -> list[_Filtro]:
    flota: list[Vehiculo] = sol.flota

    def con_ruta(c: _Ctx, v: int) -> bool:
        T, veh = red.tiempo(v), flota[v]
        return (T[idx_dep[veh.deposito_inicio_id]][c.idx] < INALCANZABLE
                and T[c.idx][idx_dep[veh.deposito_fin_id]] < INALCANZABLE)

    def fisica_ok(c: _Ctx, v: int) -> bool:
        z, veh = c.zona, flota[v]
        if z is None:
            return True
        return not (
            (z.peso_bruto_max_vehiculo_kg is not None and veh.peso_bruto_total_kg > z.peso_bruto_max_vehiculo_kg)
            or (z.altura_max_m is not None and veh.altura_m > z.altura_max_m)
            or (z.largo_max_m is not None and veh.largo_m > z.largo_max_m)
        )

    def transito_ok(c: _Ctx, v: int) -> bool:
        lim = c.pedido.tiempo_max_en_transito_min
        return lim is None or red.tiempo(v)[idx_dep[flota[v].deposito_inicio_id]][c.idx] <= lim * 60

    def alcanzable(c: _Ctx, v: int) -> bool:
        veh, T = flota[v], red.tiempo(v)
        d_ini, d_fin = idx_dep[veh.deposito_inicio_id], idx_dep[veh.deposito_fin_id]
        ida, vuelta = T[d_ini][c.idx], T[c.idx][d_fin]
        llegada = max(veh.turno.inicio_seg + ida, c.ventana[0])
        if llegada > c.ventana[1]:
            return False
        if llegada + c.consumo.tiempo_servicio_seg + vuelta > veh.turno.fin_seg:
            return False
        if veh.duracion_max_jornada_min is not None:
            return ida + c.consumo.tiempo_servicio_seg + vuelta <= veh.duracion_max_jornada_min * 60
        return True

    def z_txt(c: _Ctx) -> str:
        z = c.zona
        return (f"zona '{z.id}' (PBT≤{z.peso_bruto_max_vehiculo_kg} kg, alto≤{z.altura_max_m} m, "
                f"largo≤{z.largo_max_m} m)") if z else "-"

    return [
        _Filtro(
            CodigoRechazo.SIN_VEHICULO_HABILITADO_TAGS,
            lambda c, v: c.tags_requeridos <= flota[v].tags_efectivos,
            lambda c: f"Ningún vehículo/chofer posee todos los tags requeridos {sorted(c.tags_requeridos)}",
        ),
        _Filtro(
            CodigoRechazo.RESTRICCION_FISICA_ZONA,
            fisica_ok,
            lambda c: f"Ningún vehículo habilitado cumple los límites físicos de la {z_txt(c)}",
        ),
        _Filtro(
            CodigoRechazo.SIN_VEHICULO_CON_RAMPA,
            lambda c, v: (not c.consumo.requiere_rampa) or flota[v].tiene_rampa_hidraulica,
            lambda c: "El pedido incluye contenedores que requieren rampa hidráulica y ningún vehículo elegible la posee",
        ),
        _Filtro(
            CodigoRechazo.SIN_COMPARTIMENTO_TERMICO,
            lambda c, v: c.pedido.rango_termico in flota[v].rangos_termicos,
            lambda c: f"Ningún vehículo elegible posee compartimento '{c.pedido.rango_termico}'",
        ),
        _Filtro(
            CodigoRechazo.EXCEDE_ALTURA_INTERNA,
            lambda c, v: c.piso_int(v) is not None,
            lambda c: "Algún contenedor del pedido es más alto que el alto interno de todos los compartimentos elegibles",
        ),
        _Filtro(
            CodigoRechazo.EXCEDE_CAPACIDAD_VEHICULO,
            lambda c, v: not caps[v].excesos(c.consumo, c.pedido.rango_termico, c.piso_int(v)),
            lambda c: (f"El pedido no entra en ningún vehículo elegible "
                       f"(peso {c.consumo.peso_kg:.1f} kg, vol {c.consumo.volumen_m3:.2f} m3, "
                       f"piso {c.consumo.piso_nominal_m2:.2f} m2)"),
        ),
        _Filtro(
            CodigoRechazo.SIN_RUTA_VIAL,
            con_ruta,
            lambda c: ("El motor de ruteo no encuentra camino por calle entre el depósito y el destino para ningún "
                       "perfil de vehículo elegible (isla, zona peatonal o acceso restringido en el mapa)"),
        ),
        _Filtro(
            CodigoRechazo.TIEMPO_TRANSITO_EXCEDIDO,
            transito_ok,
            lambda c: (f"El viaje directo desde el depósito supera el tiempo máximo en tránsito "
                       f"de {c.pedido.tiempo_max_en_transito_min} min"),
        ),
        _Filtro(
            CodigoRechazo.VENTANA_INALCANZABLE,
            alcanzable,
            lambda c: (f"Ningún vehículo elegible puede llegar dentro de la ventana efectiva "
                       f"{seg_a_hhmm(c.ventana[0])}-{seg_a_hhmm(c.ventana[1])} y volver dentro de su turno"),
        ),
    ]


class CartografiaNoDisponible(Exception):
    pass


def _red_vial(sol: SolicitudOptimizacion, puntos, inyectado: Optional[ProveedorMatriz],
              advertencias: list[str]) -> tuple[RedVial, str]:
    """Calcula una matriz por perfil usado en la flota, con respaldo Haversine según la configuración."""
    cfg = sol.configuracion
    haversine = ProveedorHaversine(cfg.velocidad_promedio_kmh, cfg.factor_circuidad)
    respaldo = cfg.ante_falla_cartografia == AnteFallaCartografia.RESPALDO_HAVERSINE
    if inyectado is not None:
        principal, solicitado = inyectado, getattr(inyectado, "nombre", "INYECTADO")
    elif cfg.proveedor_cartografico == ProveedorCartografico.HAVERSINE:
        principal, solicitado = haversine, "HAVERSINE"
    else:
        osrm = osrm_desde_entorno()
        solicitado = cfg.proveedor_cartografico.value
        if osrm is not None:
            principal = osrm
        elif cfg.proveedor_cartografico == ProveedorCartografico.AUTO:
            principal = haversine
        elif respaldo:
            advertencias.append("Se pidió OSRM pero el servidor no tiene ninguno configurado (VRP_OSRM_URL): "
                                "se usó Haversine")
            principal = haversine
        else:
            raise CartografiaNoDisponible("Se pidió OSRM pero el servidor no tiene ninguno configurado (VRP_OSRM_URL)")

    por_perfil: dict[str, Matrices] = {}
    proveedores: dict[str, ProveedorMatriz] = {}
    cache_haversine: Optional[Matrices] = None
    for perfil in sorted({v.perfil_ruteo for v in sol.flota}):
        try:
            por_perfil[perfil] = principal.calcular(puntos, perfil)
            proveedores[perfil] = principal
        except ErrorCartografia as e:
            if not respaldo:
                raise CartografiaNoDisponible(f"Perfil '{perfil}': {e}") from e
            if cache_haversine is None:
                cache_haversine = haversine.calcular(puntos, perfil)
            por_perfil[perfil] = Matrices(cache_haversine.distancia_m, cache_haversine.tiempo_seg, None,
                                          "HAVERSINE (respaldo)")
            proveedores[perfil] = haversine
            advertencias.append(f"Perfil '{perfil}': {e}. Se usó Haversine como respaldo")
    return RedVial(sol.flota, por_perfil, proveedores), solicitado


def preprocesar(sol: SolicitudOptimizacion, proveedor: Optional[ProveedorMatriz] = None) -> ProblemaPreprocesado:
    """`proveedor` inyectado (tests, integraciones) reemplaza al configurado y se usa para todos los perfiles."""
    cfg = sol.configuracion
    catalogo = {c.id: c for c in sol.catalogo_contenedores}
    zonas = {z.id: z for z in sol.zonas}
    horizonte = max(v.turno.fin_seg for v in sol.flota)
    caps = [capacidad_efectiva(v, cfg.factor_seguridad_piso) for v in sol.flota]
    rechazados: list[PedidoRechazado] = []
    advertencias: list[str] = []

    # ---- Etapa 1: calidad de datos + ventanas (sin matriz) ----
    vistos: set[str] = set()
    candidatos: list[tuple[Pedido, Optional[Zona], Consumo, tuple[int, int]]] = []
    for p in sol.pedidos:
        if p.id in vistos:
            rechazados.append(_rechazo(p.id, CodigoRechazo.PEDIDO_DUPLICADO,
                                       "Clave externa repetida en el lote; se conserva la primera ocurrencia",
                                       EtapaRechazo.VALIDACION))
            continue
        vistos.add(p.id)
        zona = None
        if p.zona_id is not None:
            zona = zonas.get(p.zona_id)
            if zona is None:
                rechazados.append(_rechazo(p.id, CodigoRechazo.ZONA_DESCONOCIDA,
                                           f"Zona '{p.zona_id}' no existe en la configuración",
                                           EtapaRechazo.VALIDACION))
                continue
        try:
            consumo = calcular_consumo(p, catalogo, cfg.tiempo_fijo_arribo_seg, cfg.modo_huella_piso)
        except ContenedorDesconocido as e:
            rechazados.append(_rechazo(p.id, CodigoRechazo.CONTENEDOR_DESCONOCIDO,
                                       f"Tipo de contenedor '{e.tipo_id}' no existe en el catálogo",
                                       EtapaRechazo.VALIDACION))
            continue
        ventana = ventana_efectiva(p, zona, consumo.tiempo_servicio_seg, horizonte)
        if isinstance(ventana, PedidoRechazado):
            rechazados.append(ventana)
            continue
        candidatos.append((p, zona, consumo, ventana))

    # ---- Etapa 2: red vial (depósitos primero, luego pedidos candidatos), una matriz por perfil ----
    idx_dep = {d.id: i for i, d in enumerate(sol.depositos)}
    n_dep = len(sol.depositos)
    red, solicitado = None, (getattr(proveedor, "nombre", "INYECTADO") if proveedor
                             else cfg.proveedor_cartografico.value)
    if candidatos:
        puntos = [d.ubicacion for d in sol.depositos] + [c[0].ubicacion for c in candidatos]
        try:
            red, solicitado = _red_vial(sol, puntos, proveedor, advertencias)
        except CartografiaNoDisponible as e:
            advertencias.append(str(e))
            rechazados += [_rechazo(p.id, CodigoRechazo.CARTOGRAFIA_NO_DISPONIBLE,
                                    f"No se pudo calcular la red vial: {e}") for p, *_ in candidatos]
            return ProblemaPreprocesado(sol, [], rechazados, None, idx_dep, caps, horizonte, solicitado,
                                        advertencias)
        # Calidad de geocodificación: distancia del punto a la calle más cercana (sólo proveedores con red vial).
        snaps = [m.snap_m for m in red.por_perfil.values() if m.snap_m is not None]
        if snaps:
            for d, i in idx_dep.items():
                distancia = min(sn[i] for sn in snaps)
                if distancia > cfg.max_distancia_snap_m:
                    advertencias.append(f"Depósito '{d}' a {distancia:.0f} m de la calle más cercana: revisar sus "
                                        f"coordenadas")
            filtrados = []
            for k, cand in enumerate(candidatos):
                distancia = min(sn[n_dep + k] for sn in snaps)
                if distancia > cfg.max_distancia_snap_m:
                    rechazados.append(_rechazo(
                        cand[0].id, CodigoRechazo.UBICACION_FUERA_DE_RED,
                        f"La ubicación está a {distancia:.0f} m de la calle más cercana (máx "
                        f"{cfg.max_distancia_snap_m:.0f} m): probable error de geocodificación",
                        EtapaRechazo.VALIDACION))
                else:
                    filtrados.append((k, cand))
        else:
            filtrados = list(enumerate(candidatos))
    else:
        filtrados = []

    # ---- Etapa 3: elegibilidad de vehículos ----
    nodos: list[NodoPedido] = []
    if filtrados:
        filtros = _construir_filtros(sol, caps, red, idx_dep)
        for k, (p, zona, consumo, ventana) in filtrados:
            tags = set(p.tags_requeridos) | (zona.tags_requeridos if zona else set())
            ctx = _Ctx(p, zona, consumo, tags, ventana, n_dep + k, sol.flota)
            permitidos = list(range(len(sol.flota)))
            rechazo = None
            for f in filtros:
                permitidos = [v for v in permitidos if f.pasa(ctx, v)]
                if not permitidos:
                    rechazo = _rechazo(p.id, f.codigo, f.explicar(ctx))
                    break
            if rechazo:
                rechazados.append(rechazo)
            else:
                piso = [ctx.piso_int(v) if v in permitidos else 0 for v in range(len(sol.flota))]
                nodos.append(NodoPedido(p, consumo, ventana[0], ventana[1], ctx.idx, permitidos, piso))

    return ProblemaPreprocesado(sol, nodos, rechazados, red, idx_dep, caps, horizonte, solicitado, advertencias)
