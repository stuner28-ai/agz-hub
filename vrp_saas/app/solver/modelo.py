"""Construcción del modelo OR-Tools: CVRP + VRPTW + flota heterogénea + multi-viaje + pausas + reglas duras.

Decisiones de modelado:
  * Multi-viaje: cada vehículo físico se replica en `max_viajes` vehículos virtuales encadenados:
        usado(viaje j+1) <= usado(viaje j)
        salida(viaje j+1) >= regreso(viaje j) + recarga * usado(viaje j+1)
        regreso(último) - salida(primero) <= duración máxima de jornada
    El costo fijo se cobra en el viaje 1; los siguientes pagan `costo_por_viaje_adicional`.
  * Pausas del chofer: UN IntervalVar por pausa y vehículo físico, registrado en TODOS sus viajes
    (SetBreakIntervalsOfVehicle). En OR-Tools una pausa puede caer antes/después de la ruta o durante un
    traslado; al compartir el intervalo entre viajes, queda en viaje, en el depósito entre viajes o fuera de la
    jornada, pero nunca "escondida" dentro de otro viaje del mismo chofer.
  * Capacidad: 3 dimensiones universales (Peso, Volumen, Piso). El Piso usa tránsitos por vehículo porque la
    huella depende del alto interno del compartimento. Con vehículos multi-compartimento se agregan
    (Volumen, Piso) por rango térmico.
  * Elegibilidad (tags, zona, rampa, frío, altura): ya resuelta por el pre-procesador.
  * Incompatibilidad: una dimensión de "familia" por regla, sólo con rangos de intervalo: tránsito 0 en vehículos
    no estancos (familia constante => A y B excluyentes) y tránsito "potencial" en estancos (admite mezcla).
  * Cadena de frío: Tiempo(nodo) - Tiempo(salida del viaje que lo visita) <= máx. en tránsito.
  * Resiliencia: AddDisjunction con penalización (x prioridad) => el solver nunca colapsa por infactibilidad.
  * `Relajacion` permite reconstruir el mismo modelo con una restricción aflojada (diagnóstico de descartes).
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Optional

from ortools.constraint_solver import pywrapcp, routing_enums_pb2

from app.cdm import Metaheuristica, PausaObligatoria
from app.preprocesamiento import ProblemaPreprocesado

ESCALA_COSTO = 1000  # 1 unidad monetaria = 1000 unidades enteras de costo
FACTOR_FORZADO = 100  # multiplicador de penalización para pedidos que una prueba de diagnóstico intenta rutear


@dataclass(frozen=True)
class Relajacion:
    nombre: str = "NINGUNA"
    ventana_de: frozenset[int] = frozenset()       # posiciones en prob.nodos
    transito_de: frozenset[int] = frozenset()
    sin_incompatibilidad: bool = False
    factor_capacidad: int = 1
    jornada_extra_seg: int = 0                     # extiende el fin de turno y anula la duración máxima
    forzar: frozenset[int] = frozenset()


@dataclass(frozen=True)
class Viaje:
    fisico: int   # índice en solicitud.flota
    numero: int   # 0-based


@dataclass
class ModeloRuteo:
    manager: pywrapcp.RoutingIndexManager
    routing: pywrapcp.RoutingModel
    parametros: object
    n_depositos: int
    viajes: list[Viaje]
    # Matrices locales (nodos de ruteo) por clave (perfil, factor_tiempo); cada viaje apunta a su clave.
    distancias: dict[str, list[list[int]]]
    tiempos: dict[tuple[str, float], list[list[int]]]
    clave_de_viaje: list[tuple[str, float]]
    servicio: list[int]
    pausas: list[tuple[int, PausaObligatoria, object]] = field(default_factory=list)  # (fisico, pausa, IntervalVar)
    relajacion: Relajacion = Relajacion()
    estrategia_usada: Optional[str] = None

    def idx_nodo(self, k: int) -> int:
        return self.manager.NodeToIndex(self.n_depositos + k)

    def tiempo(self, t: int) -> list[list[int]]:
        return self.tiempos[self.clave_de_viaje[t]]

    def distancia(self, t: int) -> list[list[int]]:
        return self.distancias[self.clave_de_viaje[t][0]]

    def viajes_de_fisico(self, v: int) -> set[int]:
        return {t for t, vj in enumerate(self.viajes) if vj.fisico == v}


def _restringir_vehiculos(routing: pywrapcp.RoutingModel, idx: int, permitidos: list[int], nv: int) -> None:
    """SetAllowedVehiclesForIndex con fallback.

    Algunas builds de OR-Tools (p.ej. 9.15 en Python) no aceptan ninguna secuencia Python para el
    parámetro `absl::Span<const int>`. En ese caso se aplica la restricción equivalente sobre la
    variable de vehículo, conservando el valor -1 para que el pedido pueda quedar sin asignar (disjunction).
    """
    try:
        routing.SetAllowedVehiclesForIndex(permitidos, idx)
    except TypeError:
        prohibidos = sorted(set(range(nv)) - set(permitidos))
        routing.VehicleVar(idx).RemoveValues(prohibidos)


def construir_modelo(
    prob: ProblemaPreprocesado,
    relajacion: Relajacion = Relajacion(),
    tiempo_limite_seg: Optional[float] = None,
    metaheuristica: Optional[Metaheuristica] = None,
) -> ModeloRuteo:
    sol, cfg, flota, nodos = prob.solicitud, prob.solicitud.configuracion, prob.solicitud.flota, prob.nodos
    rel = relajacion
    zonas = {z.id: z for z in sol.zonas}

    viajes = [Viaje(v, j) for v, veh in enumerate(flota) for j in range(veh.max_viajes)]
    viajes_de: dict[int, list[int]] = {}
    for t, vj in enumerate(viajes):
        viajes_de.setdefault(vj.fisico, []).append(t)
    nt = len(viajes)
    horizonte = prob.horizonte + rel.jornada_extra_seg

    # ---- Nodos locales: sólo depósitos usados por la flota (un depósito no usado sería un nodo obligatorio) ----
    deps = list(dict.fromkeys([v.deposito_inicio_id for v in flota] + [v.deposito_fin_id for v in flota]))
    pos_dep = {d: i for i, d in enumerate(deps)}
    n_dep = len(deps)
    a_matriz = [prob.idx_deposito[d] for d in deps] + [n.idx_matriz for n in nodos]
    servicio = [0] * n_dep + [n.consumo.tiempo_servicio_seg for n in nodos]
    N = len(a_matriz)
    red = prob.red
    clave_de_viaje = [red.clave(vj.fisico) for vj in viajes]
    tiempos = {}
    for clave in dict.fromkeys(clave_de_viaje):
        global_t = red.tiempo_por_clave(clave)
        tiempos[clave] = [[global_t[a][b] for b in a_matriz] for a in a_matriz]
    distancias = {}
    for perfil in dict.fromkeys(c[0] for c in clave_de_viaje):
        global_d = red.por_perfil[perfil].distancia_m
        distancias[perfil] = [[global_d[a][b] for b in a_matriz] for a in a_matriz]

    manager = pywrapcp.RoutingIndexManager(
        N, nt,
        [pos_dep[flota[vj.fisico].deposito_inicio_id] for vj in viajes],
        [pos_dep[flota[vj.fisico].deposito_fin_id] for vj in viajes],
    )
    routing = pywrapcp.RoutingModel(manager)
    solver = routing.solver()
    modelo = ModeloRuteo(manager, routing, None, n_dep, viajes, distancias, tiempos, clave_de_viaje, servicio,
                         relajacion=rel)

    # ---- Costos: arco por km según la red del perfil (callbacks compartidos), fijo una vez por jornada ----
    cache_costos: dict[tuple[str, float], int] = {}
    for t, vj in enumerate(viajes):
        veh = flota[vj.fisico]
        ck = (veh.perfil_ruteo, veh.costo_por_km)
        if ck not in cache_costos:
            D = distancias[veh.perfil_ruteo]
            m = [[int(round(D[a][b] * veh.costo_por_km * ESCALA_COSTO / 1000)) for b in range(N)] for a in range(N)]
            cache_costos[ck] = routing.RegisterTransitMatrix(m)
        routing.SetArcCostEvaluatorOfVehicle(cache_costos[ck], t)
        fijo = veh.costo_fijo if vj.numero == 0 else veh.costo_por_viaje_adicional
        routing.SetFixedCostOfVehicle(int(round(fijo * ESCALA_COSTO)), t)

    # ---- Dimensión Tiempo (VRPTW): tránsitos por vehículo (perfil de ruteo x factor_tiempo) ----
    cb_tiempo = {clave: routing.RegisterTransitMatrix([[T[a][b] + servicio[a] for b in range(N)] for a in range(N)])
                 for clave, T in tiempos.items()}
    routing.AddDimensionWithVehicleTransits([cb_tiempo[c] for c in clave_de_viaje], horizonte, horizonte, False,
                                            "Tiempo")
    dim_t = routing.GetDimensionOrDie("Tiempo")
    for k, n in enumerate(nodos):
        ini, fin = n.ventana_ini, n.ventana_fin
        if k in rel.ventana_de:
            zona = zonas.get(n.pedido.zona_id) if n.pedido.zona_id else None
            muni = zona.ventana_circulacion_municipal if zona else None
            # La ventana municipal es legal: no se relaja. Sólo se abre la del cliente.
            ini, fin = (muni.inicio_seg, muni.fin_seg - n.consumo.tiempo_servicio_seg) if muni else (0, horizonte)
        dim_t.CumulVar(modelo.idx_nodo(k)).SetRange(ini, fin)

    for t, vj in enumerate(viajes):
        veh = flota[vj.fisico]
        fin_turno = veh.turno.fin_seg + rel.jornada_extra_seg
        ini_idx, fin_idx = routing.Start(t), routing.End(t)
        dim_t.CumulVar(ini_idx).SetRange(veh.turno.inicio_seg, fin_turno)
        dim_t.CumulVar(fin_idx).SetRange(veh.turno.inicio_seg, fin_turno)
        if veh.duracion_max_jornada_min and not rel.jornada_extra_seg:
            dim_t.SetSpanUpperBoundForVehicle(veh.duracion_max_jornada_min * 60, t)
        coef = int(round(veh.costo_por_hora * ESCALA_COSTO / 3600))
        if coef:
            dim_t.SetSpanCostCoefficientForVehicle(coef, t)
        # Preferencia "lo más temprano posible": con span cost, OR-Tools fija los horarios con su optimizador LP de
        # cumuls (minimiza duración, no posición en el día) e ignora los finalizadores. Un costo ínfimo por segundo
        # de regreso posterior al inicio de turno ancla la jornada temprano sin competir con km/horas.
        dim_t.SetCumulVarSoftUpperBound(fin_idx, veh.turno.inicio_seg, 1)

    # Finalizadores (el orden importa): primero volver lo antes posible en TODOS los viajes y, con eso fijo,
    # salir lo más tarde posible -> horarios tempranos sin esperas innecesarias y mínimo tiempo en tránsito.
    for t in range(nt):
        routing.AddVariableMinimizedByFinalizer(dim_t.CumulVar(routing.End(t)))
    for t in range(nt):
        routing.AddVariableMaximizedByFinalizer(dim_t.CumulVar(routing.Start(t)))

    # ---- Multi-viaje: encadenamiento de viajes del mismo vehículo físico ----
    for v, ts in viajes_de.items():
        veh = flota[v]
        for a, b in zip(ts, ts[1:]):
            usado_a, usado_b = routing.ActiveVehicleVar(a), routing.ActiveVehicleVar(b)
            solver.Add(usado_b <= usado_a)  # rompe simetrías: se usa el viaje 2 sólo si se usó el 1
            solver.Add(dim_t.CumulVar(routing.Start(b))
                       >= dim_t.CumulVar(routing.End(a)) + veh.tiempo_recarga_min * 60 * usado_b)
        if len(ts) > 1 and veh.duracion_max_jornada_min and not rel.jornada_extra_seg:
            solver.Add(dim_t.CumulVar(routing.End(ts[-1])) - dim_t.CumulVar(routing.Start(ts[0]))
                       <= veh.duracion_max_jornada_min * 60)

    # ---- Pausas obligatorias del chofer (compartidas entre los viajes del vehículo físico) ----
    visita = [servicio[manager.IndexToNode(i)] for i in range(routing.Size())]
    for v, ts in viajes_de.items():
        chofer = flota[v].chofer
        if not chofer or not chofer.pausas:
            continue
        intervalos = []
        for p in chofer.pausas:
            dur = p.duracion_min * 60
            iv = solver.FixedDurationIntervalVar(p.ventana.inicio_seg, p.ventana.fin_seg - dur, dur, False,
                                                 f"pausa_{flota[v].id}_{p.nombre}")
            intervalos.append(iv)
            modelo.pausas.append((v, p, iv))
        for t in ts:
            dim_t.SetBreakIntervalsOfVehicle(intervalos, t, visita)

    # ---- Capacidades: 3 consumos universales ----
    fc = rel.factor_capacidad
    caps = [prob.capacidades[vj.fisico] for vj in viajes]

    def dim_uniforme(nombre: str, demandas: list[int], capacidades: list[int]) -> None:
        cb = routing.RegisterUnaryTransitVector(demandas)
        routing.AddDimensionWithVehicleCapacity(cb, 0, [c * fc for c in capacidades], True, nombre)

    cache_dem: dict[tuple, int] = {}

    def dim_por_vehiculo(nombre: str, demanda_de, capacidades: list[int]) -> None:
        """demanda_de(fisico) -> vector de demandas; se comparten callbacks entre vehículos con igual vector."""
        evaluadores = []
        for vj in viajes:
            vec = tuple(demanda_de(vj.fisico))
            if vec not in cache_dem:
                cache_dem[vec] = routing.RegisterUnaryTransitVector(list(vec))
            evaluadores.append(cache_dem[vec])
        routing.AddDimensionWithVehicleTransitAndCapacity(evaluadores, 0, [c * fc for c in capacidades], True, nombre)

    dim_uniforme("Peso", [0] * n_dep + [n.consumo.peso_int for n in nodos], [c.peso for c in caps])
    dim_uniforme("Volumen", [0] * n_dep + [n.consumo.volumen_int for n in nodos], [c.volumen for c in caps])
    dim_por_vehiculo("Piso", lambda v: [0] * n_dep + [n.piso_int[v] for n in nodos], [c.piso for c in caps])

    # ---- Bi-temperatura: capacidades independientes por rango térmico ----
    if any(len(v.compartimentos) > 1 for v in flota):
        for rango in sorted({n.pedido.rango_termico for n in nodos}):
            de_rango = [n.pedido.rango_termico == rango for n in nodos]
            dim_uniforme(f"Volumen[{rango}]",
                         [0] * n_dep + [n.consumo.volumen_int if r else 0 for n, r in zip(nodos, de_rango)],
                         [c.por_rango.get(rango, (0, 0))[0] for c in caps])
            dim_por_vehiculo(f"Piso[{rango}]",
                             lambda v, de_rango=de_rango: [0] * n_dep + [n.piso_int[v] if r else 0
                                                                          for n, r in zip(nodos, de_rango)],
                             [c.por_rango.get(rango, (0, 0))[1] for c in caps])

    # ---- Matriz de incompatibilidad: agrupación por familia en el viaje ----
    # Por regla (A, B): valor de familia val(A)=0, val(B)=1, val(otros)=0, con rangos A=[0,0], B=[1,1], otros=[0,1].
    #   * Viaje NO estanco: tránsito 0 y slack 0 -> la familia es constante en todo el viaje -> A y B excluyentes.
    #   * Viaje estanco (si la regla lo admite): tránsito = val(j) - val(i) (potencial) -> cumul(nodo) = salida + val,
    #     factible con salida=0 para cualquier mezcla.
    # Sólo rangos de intervalo (sin huecos ni restricciones CP): los filtros de búsqueda local los ven completos.
    clases = {n.pedido.clase_carga for n in nodos}
    if not rel.sin_incompatibilidad:
        cero = routing.RegisterTransitMatrix([[0] * N for _ in range(N)])
        for regla in sol.reglas_incompatibilidad:
            if regla.clase_a not in clases or regla.clase_b not in clases:
                continue
            val = [0] * n_dep + [1 if n.pedido.clase_carga == regla.clase_b else 0 for n in nodos]
            potencial = None
            evaluadores = []
            for vj in viajes:
                if regla.permite_con_separacion_estanca and flota[vj.fisico].separacion_estanca:
                    if potencial is None:
                        potencial = routing.RegisterTransitMatrix(
                            [[val[j] - val[i] for j in range(N)] for i in range(N)])
                    evaluadores.append(potencial)
                else:
                    evaluadores.append(cero)
            nombre = f"Familia[{regla.clase_a}|{regla.clase_b}]"
            routing.AddDimensionWithVehicleTransitAndCapacity(evaluadores, 0, [1] * nt, False, nombre)
            dim = routing.GetDimensionOrDie(nombre)
            for k, n in enumerate(nodos):
                if n.pedido.clase_carga == regla.clase_a:
                    dim.CumulVar(modelo.idx_nodo(k)).SetRange(0, 0)
                elif n.pedido.clase_carga == regla.clase_b:
                    dim.CumulVar(modelo.idx_nodo(k)).SetRange(1, 1)

    # ---- Cadena de frío: tiempo máximo en tránsito desde la salida del viaje ----
    salidas = [dim_t.CumulVar(routing.Start(t)) for t in range(nt)]
    centinela = solver.IntVar(horizonte, horizonte, "salida_no_asignado")
    for k, n in enumerate(nodos):
        lim = n.pedido.tiempo_max_en_transito_min
        if lim is None or k in rel.transito_de:
            continue
        idx = modelo.idx_nodo(k)
        # VehicleVar = -1 si el pedido queda sin asignar -> el centinela vuelve trivial la restricción.
        salida = solver.Element([centinela] + salidas, (routing.VehicleVar(idx) + 1).Var())
        solver.Add(dim_t.CumulVar(idx) - salida <= lim * 60)

    # ---- Elegibilidad + resiliencia (penalizaciones blandas) ----
    for k, n in enumerate(nodos):
        idx = modelo.idx_nodo(k)
        permitidos = [t for v in n.vehiculos_permitidos for t in viajes_de[v]]
        if len(permitidos) < nt:
            _restringir_vehiculos(routing, idx, permitidos, nt)
        pen = cfg.penalizacion_no_asignado * ESCALA_COSTO * n.pedido.prioridad
        routing.AddDisjunction([idx], int(pen * (FACTOR_FORZADO if k in rel.forzar else 1)))

    params = pywrapcp.DefaultRoutingSearchParameters()
    params.first_solution_strategy = getattr(routing_enums_pb2.FirstSolutionStrategy, cfg.estrategia_inicial.value)
    params.local_search_metaheuristic = getattr(
        routing_enums_pb2.LocalSearchMetaheuristic, (metaheuristica or cfg.metaheuristica).value
    )
    params.time_limit.FromMilliseconds(int((tiempo_limite_seg or cfg.tiempo_limite_seg) * 1000))
    modelo.parametros = params
    return modelo


# Si la heurística inicial falla (ROUTING_FAIL, no timeout) se reintenta con otras. Caso conocido: con multi-viaje
# y costo fijo > costo de viaje adicional, las inserciones en paralelo prefieren "viaje 2 sin viaje 1" y violan el
# encadenamiento (restricción CP no visible para sus filtros); PATH_CHEAPEST_ARC construye vehículo por vehículo.
ESTRATEGIAS_RESPALDO = ("PARALLEL_CHEAPEST_INSERTION", "PATH_CHEAPEST_ARC", "LOCAL_CHEAPEST_INSERTION", "SAVINGS")


def resolver(modelo: ModeloRuteo, rutas_iniciales: Optional[list[list[int]]] = None):
    """Resuelve; con rutas iniciales (índices por viaje) arranca en caliente. Cascada de estrategias de respaldo."""
    routing, params = modelo.routing, modelo.parametros
    if rutas_iniciales is not None:
        inicial = routing.ReadAssignmentFromRoutes(rutas_iniciales, True)
        if inicial is not None:
            modelo.estrategia_usada = "ARRANQUE_EN_CALIENTE"
            return routing.SolveFromAssignmentWithParameters(inicial, params)
    configurada = routing_enums_pb2.FirstSolutionStrategy.Value.Name(params.first_solution_strategy)
    presupuesto = params.time_limit.ToMilliseconds()
    t0 = time.perf_counter()
    for estrategia in dict.fromkeys((configurada,) + ESTRATEGIAS_RESPALDO):
        restante = presupuesto - int((time.perf_counter() - t0) * 1000)
        if restante <= 0:
            break
        params.first_solution_strategy = getattr(routing_enums_pb2.FirstSolutionStrategy, estrategia)
        params.time_limit.FromMilliseconds(restante)
        s = routing.SolveWithParameters(params)
        modelo.estrategia_usada = estrategia
        if s is not None or routing.status() != routing_enums_pb2.RoutingSearchStatus.ROUTING_FAIL:
            return s
    return None


def rutas_de_solucion(modelo: ModeloRuteo, s) -> list[list[int]]:
    """Índices de routing visitados por cada viaje (sin inicio/fin). Sirve para arranque en caliente."""
    r, out = modelo.routing, []
    for t in range(len(modelo.viajes)):
        idx, ruta = s.Value(r.NextVar(r.Start(t))), []
        while not r.IsEnd(idx):
            ruta.append(idx)
            idx = s.Value(r.NextVar(idx))
        out.append(ruta)
    return out
