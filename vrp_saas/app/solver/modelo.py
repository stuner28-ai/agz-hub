"""Construcción del modelo OR-Tools: CVRP + VRPTW + flota heterogénea + reglas duras.

Decisiones de modelado:
  * Capacidad: 3 dimensiones universales (Peso, Volumen, Piso) — nunca una por tipo de contenedor.
    Sólo si existe algún vehículo multi-compartimento se agregan (Volumen, Piso) por rango térmico.
  * Elegibilidad (tags, zona, rampa, frío): ya resuelta por el pre-procesador -> SetAllowedVehiclesForIndex.
  * Incompatibilidad: una dimensión de "familia" por regla, con tránsito 0 y slack 0 => el valor
    acumulado es constante en toda la ruta y actúa como la familia elegida por el vehículo:
        0 = sólo clase A   1 = mixto (sólo vehículos estancos)   2 = sólo clase B
    Son restricciones de rango sobre cumuls: los filtros de búsqueda local las ven, por lo que no
    degradan el cómputo como lo harían restricciones par-a-par entre nodos (O(n²)).
  * Cadena de frío: Tiempo(nodo) - Tiempo(salida del vehículo que lo visita) <= máx. en tránsito.
  * Resiliencia: AddDisjunction con penalización (x prioridad) => el solver nunca colapsa por infactibilidad.
"""
from __future__ import annotations

from dataclasses import dataclass

from ortools.constraint_solver import pywrapcp, routing_enums_pb2

from app.preprocesamiento import ProblemaPreprocesado

ESCALA_COSTO = 1000  # 1 unidad monetaria = 1000 unidades enteras de costo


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


@dataclass
class ModeloRuteo:
    manager: pywrapcp.RoutingIndexManager
    routing: pywrapcp.RoutingModel
    parametros: object
    n_depositos: int
    depositos: list[str]           # nodo local -> deposito_id (sólo los primeros n_depositos nodos)
    distancia: list[list[int]]     # matriz local (nodos de ruteo)
    tiempo: list[list[int]]
    servicio: list[int]
    dimensiones_rango: list[str]


def construir_modelo(prob: ProblemaPreprocesado) -> ModeloRuteo:
    sol, cfg, flota, nodos = prob.solicitud, prob.solicitud.configuracion, prob.solicitud.flota, prob.nodos
    nv = len(flota)

    # ---- Nodos locales: sólo depósitos usados por la flota (un depósito no usado sería un nodo obligatorio) ----
    deps = list(dict.fromkeys([v.deposito_inicio_id for v in flota] + [v.deposito_fin_id for v in flota]))
    pos_dep = {d: i for i, d in enumerate(deps)}
    n_dep = len(deps)
    a_matriz = [prob.idx_deposito[d] for d in deps] + [n.idx_matriz for n in nodos]
    D = [[prob.matrices.distancia_m[a][b] for b in a_matriz] for a in a_matriz]
    T = [[prob.matrices.tiempo_seg[a][b] for b in a_matriz] for a in a_matriz]
    servicio = [0] * n_dep + [n.consumo.tiempo_servicio_seg for n in nodos]
    N = len(a_matriz)

    manager = pywrapcp.RoutingIndexManager(
        N, nv, [pos_dep[v.deposito_inicio_id] for v in flota], [pos_dep[v.deposito_fin_id] for v in flota]
    )
    routing = pywrapcp.RoutingModel(manager)
    solver = routing.solver()

    def idx_nodo(k: int) -> int:  # k = posición en prob.nodos
        return manager.NodeToIndex(n_dep + k)

    # ---- Costos de arco por vehículo (agrupados por costo/km para compartir callbacks) ----
    cache_costos: dict[float, int] = {}
    for v, veh in enumerate(flota):
        if veh.costo_por_km not in cache_costos:
            m = [[int(round(D[a][b] * veh.costo_por_km * ESCALA_COSTO / 1000)) for b in range(N)] for a in range(N)]
            cache_costos[veh.costo_por_km] = routing.RegisterTransitMatrix(m)
        routing.SetArcCostEvaluatorOfVehicle(cache_costos[veh.costo_por_km], v)
        routing.SetFixedCostOfVehicle(int(round(veh.costo_fijo * ESCALA_COSTO)), v)

    # ---- Dimensión Tiempo (VRPTW) ----
    t_cb = routing.RegisterTransitMatrix([[T[a][b] + servicio[a] for b in range(N)] for a in range(N)])
    routing.AddDimension(t_cb, prob.horizonte, prob.horizonte, False, "Tiempo")
    dim_t = routing.GetDimensionOrDie("Tiempo")
    for k, n in enumerate(nodos):
        dim_t.CumulVar(idx_nodo(k)).SetRange(n.ventana_ini, n.ventana_fin)
    for v, veh in enumerate(flota):
        ini, fin = routing.Start(v), routing.End(v)
        dim_t.CumulVar(ini).SetRange(veh.turno.inicio_seg, veh.turno.fin_seg)
        dim_t.CumulVar(fin).SetRange(veh.turno.inicio_seg, veh.turno.fin_seg)
        if veh.duracion_max_jornada_min:
            dim_t.SetSpanUpperBoundForVehicle(veh.duracion_max_jornada_min * 60, v)
        coef = int(round(veh.costo_por_hora * ESCALA_COSTO / 3600))
        if coef:
            dim_t.SetSpanCostCoefficientForVehicle(coef, v)
        # Salir lo más tarde posible y volver lo antes posible (minimiza esperas y tiempo en tránsito).
        routing.AddVariableMaximizedByFinalizer(dim_t.CumulVar(ini))
        routing.AddVariableMinimizedByFinalizer(dim_t.CumulVar(fin))

    # ---- Capacidades: 3 consumos universales ----
    def dim_capacidad(nombre: str, demandas: list[int], capacidades: list[int]) -> None:
        cb = routing.RegisterUnaryTransitVector(demandas)
        routing.AddDimensionWithVehicleCapacity(cb, 0, capacidades, True, nombre)

    caps = prob.capacidades
    dim_capacidad("Peso", [0] * n_dep + [n.consumo.peso_int for n in nodos], [c.peso for c in caps])
    dim_capacidad("Volumen", [0] * n_dep + [n.consumo.volumen_int for n in nodos], [c.volumen for c in caps])
    dim_capacidad("Piso", [0] * n_dep + [n.consumo.piso_int for n in nodos], [c.piso for c in caps])

    # ---- Bi-temperatura: capacidades independientes por rango térmico ----
    dims_rango: list[str] = []
    if any(len(v.compartimentos) > 1 for v in flota):
        for rango in sorted({n.pedido.rango_termico for n in nodos}):
            for etiqueta, pos, attr in (("Volumen", 0, "volumen_int"), ("Piso", 1, "piso_int")):
                nombre = f"{etiqueta}[{rango}]"
                dem = [0] * n_dep + [getattr(n.consumo, attr) if n.pedido.rango_termico == rango else 0 for n in nodos]
                dim_capacidad(nombre, dem, [c.por_rango.get(rango, (0, 0))[pos] for c in caps])
                dims_rango.append(nombre)

    # ---- Matriz de incompatibilidad: agrupación por familia en el vehículo ----
    clases = {n.pedido.clase_carga for n in nodos}
    cero = routing.RegisterUnaryTransitVector([0] * N)
    for r, regla in enumerate(sol.reglas_incompatibilidad):
        if regla.clase_a not in clases or regla.clase_b not in clases:
            continue
        nombre = f"Familia[{regla.clase_a}|{regla.clase_b}]"
        routing.AddDimensionWithVehicleCapacity(cero, 0, [2] * nv, False, nombre)
        dim = routing.GetDimensionOrDie(nombre)
        for v, veh in enumerate(flota):
            if not (regla.permite_con_separacion_estanca and veh.separacion_estanca):
                dim.CumulVar(routing.Start(v)).RemoveValue(1)  # vehículo no estanco: no puede ser "mixto"
        for k, n in enumerate(nodos):
            if n.pedido.clase_carga == regla.clase_a:
                dim.CumulVar(idx_nodo(k)).SetRange(0, 1)
            elif n.pedido.clase_carga == regla.clase_b:
                dim.CumulVar(idx_nodo(k)).SetRange(1, 2)

    # ---- Cadena de frío: tiempo máximo en tránsito desde la salida del depósito ----
    salidas = [dim_t.CumulVar(routing.Start(v)) for v in range(nv)]
    centinela = solver.IntVar(prob.horizonte, prob.horizonte, "salida_no_asignado")
    for k, n in enumerate(nodos):
        lim = n.pedido.tiempo_max_en_transito_min
        if lim is None:
            continue
        idx = idx_nodo(k)
        # VehicleVar = -1 si el pedido queda sin asignar -> el centinela vuelve trivial la restricción.
        salida = solver.Element([centinela] + salidas, (routing.VehicleVar(idx) + 1).Var())
        solver.Add(dim_t.CumulVar(idx) - salida <= lim * 60)

    # ---- Elegibilidad + resiliencia (penalizaciones blandas) ----
    for k, n in enumerate(nodos):
        idx = idx_nodo(k)
        if len(n.vehiculos_permitidos) < nv:
            _restringir_vehiculos(routing, idx, n.vehiculos_permitidos, nv)
        routing.AddDisjunction([idx], int(cfg.penalizacion_no_asignado * ESCALA_COSTO * n.pedido.prioridad))

    params = pywrapcp.DefaultRoutingSearchParameters()
    params.first_solution_strategy = getattr(routing_enums_pb2.FirstSolutionStrategy, cfg.estrategia_inicial.value)
    params.local_search_metaheuristic = getattr(
        routing_enums_pb2.LocalSearchMetaheuristic, cfg.metaheuristica.value
    )
    params.time_limit.FromMilliseconds(int(cfg.tiempo_limite_seg * 1000))

    return ModeloRuteo(manager, routing, params, n_dep, deps, D, T, servicio, dims_rango)
