"""Orquestador: pre-procesa, construye el modelo, resuelve y traduce la solución al contrato de salida."""
from __future__ import annotations

import logging
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Optional

from ortools.constraint_solver import routing_enums_pb2

from app.cartografia import ErrorCartografia, ProveedorMatriz, linea_recta
from app.cdm import (
    CodigoRechazo,
    DepositoResultado,
    InfoCartografia,
    EtapaRechazo,
    Jornada,
    Metaheuristica,
    NodoDiagnostico,
    Parada,
    PausaProgramada,
    PedidoRechazado,
    ResultadoOptimizacion,
    ResultadoPreprocesamiento,
    Resumen,
    Ruta,
    SolicitudOptimizacion,
    UsoCapacidad,
    seg_a_hhmm,
)
from app.preprocesamiento import (
    ESCALA_PESO,
    ESCALA_PISO,
    ESCALA_VOLUMEN,
    NodoPedido,
    ProblemaPreprocesado,
    preprocesar,
)

from .modelo import ModeloRuteo, Relajacion, construir_modelo, resolver, rutas_de_solucion

log = logging.getLogger(__name__)

JORNADA_EXTRA_DIAGNOSTICO_SEG = 4 * 3600


def _pct(usado: float, cap: float) -> float:
    return round(100.0 * usado / cap, 1) if cap else 0.0


@dataclass
class _Visita:
    k: int                 # posición en prob.nodos
    inicio: int            # inicio de servicio (seg)
    llegada: int


@dataclass
class _ViajeResuelto:
    t: int                 # índice de viaje virtual
    salida: int
    regreso: int
    dist_m: int
    visitas: list[_Visita] = field(default_factory=list)


def _leer_solucion(m: ModeloRuteo, s) -> list[_ViajeResuelto]:
    routing, manager = m.routing, m.manager
    dim_t = routing.GetDimensionOrDie("Tiempo")
    pausas = [(s.StartValue(iv), s.EndValue(iv), m.viajes_de_fisico(v)) for v, _, iv in m.pausas]
    out = []
    for t in range(len(m.viajes)):
        if not routing.IsVehicleUsed(s, t):
            continue
        vr = _ViajeResuelto(t, s.Value(dim_t.CumulVar(routing.Start(t))), s.Value(dim_t.CumulVar(routing.End(t))), 0)
        prev, idx = routing.Start(t), s.Value(routing.NextVar(routing.Start(t)))
        while True:
            a, b = manager.IndexToNode(prev), manager.IndexToNode(idx)
            vr.dist_m += m.distancia(t)[a][b]
            if routing.IsEnd(idx):
                break
            partida = s.Value(dim_t.CumulVar(prev)) + m.servicio[a]
            inicio = s.Value(dim_t.CumulVar(idx))
            llegada = partida + m.tiempo(t)[a][b]
            # Si una pausa del chofer cae en este tramo, se asume tomada antes de llegar.
            for p_ini, p_fin, ts in pausas:
                if t in ts and partida <= p_ini and p_fin <= inicio:
                    llegada += p_fin - p_ini
            vr.visitas.append(_Visita(b - m.n_depositos, inicio, min(llegada, inicio)))
            prev, idx = idx, s.Value(routing.NextVar(idx))
        out.append(vr)
    return out


class MotorRuteo:
    def __init__(self, proveedor_matriz: Optional[ProveedorMatriz] = None):
        self.proveedor = proveedor_matriz

    # ------------------------------------------------------------------ API pública
    def diagnosticar(self, sol: SolicitudOptimizacion) -> ResultadoPreprocesamiento:
        prob = preprocesar(sol, self.proveedor)
        flota = sol.flota
        return ResultadoPreprocesamiento(
            empresa_id=sol.empresa_id,
            aceptados=[
                NodoDiagnostico(
                    pedido_id=n.pedido.id,
                    vehiculos_permitidos=[flota[v].id for v in n.vehiculos_permitidos],
                    ventana_efectiva=f"{seg_a_hhmm(n.ventana_ini)}-{seg_a_hhmm(n.ventana_fin)}",
                    peso_kg=round(n.consumo.peso_kg, 2),
                    volumen_m3=round(n.consumo.volumen_m3, 3),
                    piso_m2=round(n.consumo.piso_nominal_m2, 3),
                    tiempo_servicio_min=round(n.consumo.tiempo_servicio_seg / 60, 1),
                )
                for n in prob.nodos
            ],
            rechazados=prob.rechazados,
        )

    def optimizar(self, sol: SolicitudOptimizacion) -> ResultadoOptimizacion:
        t0 = time.perf_counter()
        prob = preprocesar(sol, self.proveedor)
        rechazados = list(prob.rechazados)
        rutas: list[Ruta] = []
        jornadas: list[Jornada] = []
        estado = "SIN_PEDIDOS_RUTEABLES"
        estrategia = None

        if prob.nodos:
            modelo, solucion = None, None
            try:
                modelo = construir_modelo(prob)
                solucion = resolver(modelo)
                estado = routing_enums_pb2.RoutingSearchStatus.Value.Name(modelo.routing.status())
                estrategia = modelo.estrategia_usada
            except Exception as exc:  # nunca propagar un fallo del solver al lote completo
                log.exception("Fallo del solver")
                estado = f"ERROR_SOLVER: {exc}"
            if solucion is None:
                rechazados += [
                    PedidoRechazado(pedido_id=n.pedido.id, codigo=CodigoRechazo.SOLVER_SIN_SOLUCION,
                                    etapa=EtapaRechazo.SOLVER,
                                    detalle=f"El solver no encontró solución inicial ({estado})")
                    for n in prob.nodos
                ]
            else:
                viajes = _leer_solucion(modelo, solucion)
                rutas, jornadas = self._armar_rutas(prob, modelo, solucion, viajes)
                servidos = {vis.k for vr in viajes for vis in vr.visitas}
                descartados = [k for k in range(len(prob.nodos)) if k not in servidos]
                diag = _Diagnosticador(prob, rutas_de_solucion(modelo, solucion), servidos, rutas)
                rechazados += [diag.diagnosticar(k, i) for i, k in enumerate(descartados)]
                if sol.configuracion.incluir_geometria:
                    self._agregar_geometria(prob, rutas)

        # Coordenadas en todos los rechazos (para el mapa), cualquiera sea la etapa que los generó.
        ubic = {p.id: p.ubicacion for p in sol.pedidos}
        rechazados = [r if r.lat is not None or r.pedido_id not in ubic else
                      r.model_copy(update={"lat": ubic[r.pedido_id].lat, "lon": ubic[r.pedido_id].lon})
                      for r in rechazados]

        return ResultadoOptimizacion(
            empresa_id=sol.empresa_id,
            estado_solver=estado,
            estrategia_inicial_usada=estrategia,
            resumen=Resumen(
                pedidos_recibidos=len(sol.pedidos),
                pedidos_ruteados=sum(len(r.paradas) for r in rutas),
                pedidos_rechazados=len(rechazados),
                vehiculos_disponibles=len(sol.flota),
                vehiculos_utilizados=len(jornadas),
                viajes=len(rutas),
                distancia_total_km=round(sum(r.distancia_km for r in rutas), 2),
                costo_total=round(sum(r.costo for r in rutas), 2),
                tiempo_computo_seg=round(time.perf_counter() - t0, 3),
            ),
            jornadas=jornadas,
            rutas=rutas,
            rechazados=rechazados,
            depositos=[DepositoResultado(id=d.id, nombre=d.nombre, lat=d.ubicacion.lat, lon=d.ubicacion.lon)
                       for d in sol.depositos],
            cartografia=InfoCartografia(proveedor_solicitado=prob.proveedor_solicitado,
                                        fuente_por_perfil=prob.fuente_por_perfil,
                                        advertencias=prob.advertencias),
        )

    # ------------------------------------------------------------------ geometría
    @staticmethod
    def _agregar_geometria(prob: ProblemaPreprocesado, rutas: list[Ruta]) -> None:
        """Trazado por calle de cada viaje (en paralelo). Si el proveedor falla, línea recta + advertencia."""
        sol = prob.solicitud
        deps = {d.id: d.ubicacion for d in sol.depositos}
        flota = {v.id: v for v in sol.flota}
        ubic = {p.id: p.ubicacion for p in sol.pedidos}

        def trazar(r: Ruta) -> None:
            veh = flota[r.vehiculo_id]
            puntos = [deps[veh.deposito_inicio_id]] + [ubic[p.pedido_id] for p in r.paradas] + \
                     [deps[veh.deposito_fin_id]]
            proveedor = prob.red.proveedores[veh.perfil_ruteo]
            try:
                r.geometria = proveedor.geometria(puntos, veh.perfil_ruteo)
                r.geometria_fuente = proveedor.nombre
            except ErrorCartografia as e:
                r.geometria, r.geometria_fuente = linea_recta(puntos), "LINEA_RECTA (respaldo)"
                prob.advertencias.append(f"Geometría de {r.vehiculo_id} viaje {r.viaje}: {e}")

        with ThreadPoolExecutor(4) as ex:
            list(ex.map(trazar, rutas))

    # ------------------------------------------------------------------ extracción
    @staticmethod
    def _armar_rutas(prob: ProblemaPreprocesado, m: ModeloRuteo, s,
                     viajes: list[_ViajeResuelto]) -> tuple[list[Ruta], list[Jornada]]:
        flota = prob.solicitud.flota
        rutas: list[Ruta] = []
        for vr in viajes:
            vj = m.viajes[vr.t]
            veh, cap = flota[vj.fisico], prob.capacidades[vj.fisico]
            paradas: list[Parada] = []
            uso = {"peso": 0.0, "vol": 0.0, "piso": 0.0}
            uso_rango: dict[str, dict[str, float]] = {}
            for vis in vr.visitas:
                nodo = prob.nodos[vis.k]
                p, c = nodo.pedido, nodo.consumo
                piso = nodo.piso_m2(vj.fisico)
                uso["peso"] += c.peso_kg
                uso["vol"] += c.volumen_m3
                uso["piso"] += piso
                ur = uso_rango.setdefault(p.rango_termico, {"volumen_m3": 0.0, "piso_m2": 0.0})
                ur["volumen_m3"] += c.volumen_m3
                ur["piso_m2"] += piso
                paradas.append(Parada(
                    secuencia=len(paradas) + 1, pedido_id=p.id, cliente_id=p.cliente_id,
                    lat=p.ubicacion.lat, lon=p.ubicacion.lon,
                    llegada=seg_a_hhmm(vis.llegada), inicio_servicio=seg_a_hhmm(vis.inicio),
                    fin_servicio=seg_a_hhmm(vis.inicio + c.tiempo_servicio_seg),
                    espera_min=round(max(0, vis.inicio - vis.llegada) / 60, 1),
                    ventana_efectiva=f"{seg_a_hhmm(nodo.ventana_ini)}-{seg_a_hhmm(nodo.ventana_fin)}",
                    tiempo_en_transito_min=round((vis.inicio - vr.salida) / 60, 1),
                    tiempo_max_en_transito_min=p.tiempo_max_en_transito_min,
                    clase_carga=p.clase_carga, rango_termico=p.rango_termico,
                    peso_kg=round(c.peso_kg, 2), volumen_m3=round(c.volumen_m3, 3), piso_m2=round(piso, 3),
                    remitos_origen=p.remitos_origen,
                ))
            for rango, u in uso_rango.items():
                vol_cap, piso_cap = cap.por_rango.get(rango, (0, 0))
                u["volumen_pct"] = _pct(u["volumen_m3"] * ESCALA_VOLUMEN, vol_cap)
                u["piso_pct"] = _pct(u["piso_m2"] * ESCALA_PISO, piso_cap)
                u["volumen_m3"], u["piso_m2"] = round(u["volumen_m3"], 3), round(u["piso_m2"], 3)
            horas = (vr.regreso - vr.salida) / 3600
            fijo = veh.costo_fijo if vj.numero == 0 else veh.costo_por_viaje_adicional
            rutas.append(Ruta(
                vehiculo_id=veh.id, viaje=vj.numero + 1, perfil_ruteo=veh.perfil_ruteo,
                chofer_id=veh.chofer.id if veh.chofer else None,
                deposito_salida=veh.deposito_inicio_id, deposito_regreso=veh.deposito_fin_id,
                salida=seg_a_hhmm(vr.salida), regreso=seg_a_hhmm(vr.regreso),
                distancia_km=round(vr.dist_m / 1000, 2),
                duracion_min=round(horas * 60, 1),
                costo=round(fijo + vr.dist_m / 1000 * veh.costo_por_km + horas * veh.costo_por_hora, 2),
                clases_carga=sorted({p.clase_carga for p in paradas}),
                uso_capacidad=UsoCapacidad(
                    peso_kg=round(uso["peso"], 2), peso_pct=_pct(uso["peso"] * ESCALA_PESO, cap.peso),
                    volumen_m3=round(uso["vol"], 3), volumen_pct=_pct(uso["vol"] * ESCALA_VOLUMEN, cap.volumen),
                    piso_m2=round(uso["piso"], 3), piso_pct=_pct(uso["piso"] * ESCALA_PISO, cap.piso),
                    por_rango_termico=uso_rango,
                ),
                paradas=paradas,
            ))

        # ---- Jornadas por vehículo físico + ubicación de las pausas ----
        jornadas: list[Jornada] = []
        for v, veh in enumerate(flota):
            propios = [(vr, r) for vr, r in zip(viajes, rutas) if m.viajes[vr.t].fisico == v]
            if not propios:
                continue
            ini, fin = min(vr.salida for vr, _ in propios), max(vr.regreso for vr, _ in propios)
            pausas = []
            for fisico, pausa, iv in m.pausas:
                if fisico != v:
                    continue
                p_ini, p_fin = s.StartValue(iv), s.EndValue(iv)
                en_viaje = next((r.viaje for vr, r in propios if vr.salida <= p_ini and p_fin <= vr.regreso), None)
                if en_viaje is not None:
                    lugar = f"EN_RUTA (viaje {en_viaje})"
                elif ini <= p_ini and p_fin <= fin:
                    lugar = "DEPOSITO_ENTRE_VIAJES"
                else:
                    lugar = "FUERA_DE_JORNADA"
                pausas.append(PausaProgramada(nombre=pausa.nombre, inicio=seg_a_hhmm(p_ini),
                                              fin=seg_a_hhmm(p_fin), lugar=lugar))
            jornadas.append(Jornada(
                vehiculo_id=veh.id, chofer_id=veh.chofer.id if veh.chofer else None,
                inicio=seg_a_hhmm(ini), fin=seg_a_hhmm(fin), duracion_min=round((fin - ini) / 60, 1),
                viajes=len(propios), pedidos=sum(len(r.paradas) for _, r in propios),
                distancia_km=round(sum(r.distancia_km for _, r in propios), 2),
                costo=round(sum(r.costo for _, r in propios), 2),
                pausas=pausas,
            ))
        return rutas, jornadas


# ---------------------------------------------------------------------------- diagnóstico de descartes
class _Diagnosticador:
    """Explica cada pedido descartado por el solver.

    1. Chequeo rápido de capacidad remanente (FLOTA_SATURADA vs. CONFLICTO_COMBINATORIO).
    2. Si `diagnostico_detallado`: re-resuelve el MISMO modelo relajando una restricción por vez, arrancando en
       caliente desde la solución vigente y con descenso greedy (rápido). Una restricción es "limitante" si al
       relajarla SOLA el pedido entra sin desplazar a ningún pedido ya ruteado. La solución relajada se usa
       para cuantificar la sugerencia (minutos de ventana, minutos de turno, % de capacidad, etc.).
    """

    def __init__(self, prob: ProblemaPreprocesado, rutas_ini: list[list[int]], servidos: set[int], rutas: list[Ruta]):
        self.prob, self.rutas_ini, self.servidos, self.rutas = prob, rutas_ini, servidos, rutas
        self.cfg = prob.solicitud.configuracion

    def diagnosticar(self, k: int, orden: int) -> PedidoRechazado:
        base = self._capacidad_remanente(self.prob.nodos[k])
        if not self.cfg.diagnostico_detallado or orden >= self.cfg.max_pedidos_diagnosticados:
            return base
        exitos = []
        for codigo, rel in self._pruebas(k):
            try:
                m = construir_modelo(self.prob, rel, self.cfg.tiempo_por_prueba_diagnostico_seg,
                                     Metaheuristica.GREEDY_DESCENT)
                s = resolver(m, self.rutas_ini)
            except Exception:  # una prueba fallida no invalida el resultado principal
                log.exception("Fallo en prueba de diagnóstico %s", rel.nombre)
                continue
            if s is None:
                continue
            viajes = _leer_solucion(m, s)
            servidos = {vis.k for vr in viajes for vis in vr.visitas}
            if k in servidos and self.servidos <= servidos:
                exitos.append((codigo, rel.nombre, self._sugerencia(codigo, k, m, viajes)))
        if not exitos:
            return base.model_copy(update={
                "detalle": base.detalle + ". Ninguna restricción relajada por separado permite rutearlo: "
                                          "requiere cambios combinados o más flota."})
        return PedidoRechazado(
            pedido_id=self.prob.nodos[k].pedido.id, codigo=exitos[0][0], etapa=EtapaRechazo.SOLVER,
            detalle=("Cualquiera de las restricciones limitantes, relajada sola, permite rutear el pedido sin "
                     "desplazar a otros. El código corresponde a la primera."),
            restricciones_limitantes=[nombre for _, nombre, _ in exitos],
            sugerencias=[sug for _, _, sug in exitos],
        )

    # ---- pruebas aplicables al pedido, en orden de prioridad del código informado ----
    def _pruebas(self, k: int) -> list[tuple[CodigoRechazo, Relajacion]]:
        n, sol = self.prob.nodos[k], self.prob.solicitud
        f = frozenset({k})
        pruebas = [(CodigoRechazo.FLOTA_SATURADA, Relajacion("CAPACIDAD", factor_capacidad=2, forzar=f)),
                   (CodigoRechazo.BLOQUEO_VENTANA_HORARIA, Relajacion("VENTANA_HORARIA", ventana_de=f, forzar=f))]
        if n.pedido.tiempo_max_en_transito_min:
            pruebas.append((CodigoRechazo.BLOQUEO_TIEMPO_TRANSITO,
                            Relajacion("TIEMPO_MAX_TRANSITO", transito_de=f, forzar=f)))
        clases = {x.pedido.clase_carga for x in self.prob.nodos}
        if any(n.pedido.clase_carga in (r.clase_a, r.clase_b) and r.clase_a in clases and r.clase_b in clases
               for r in sol.reglas_incompatibilidad):
            pruebas.append((CodigoRechazo.BLOQUEO_INCOMPATIBILIDAD,
                            Relajacion("INCOMPATIBILIDAD", sin_incompatibilidad=True, forzar=f)))
        pruebas.append((CodigoRechazo.BLOQUEO_JORNADA,
                        Relajacion("JORNADA_TURNO", jornada_extra_seg=JORNADA_EXTRA_DIAGNOSTICO_SEG, forzar=f)))
        return pruebas

    def _sugerencia(self, codigo: CodigoRechazo, k: int, m: ModeloRuteo, viajes: list[_ViajeResuelto]) -> str:
        n, flota = self.prob.nodos[k], self.prob.solicitud.flota
        vr = next(v for v in viajes if any(x.k == k for x in v.visitas))
        vis = next(x for x in vr.visitas if x.k == k)
        vj = m.viajes[vr.t]
        veh = flota[vj.fisico]
        nombre = f"{veh.id} (viaje {vj.numero + 1})"
        if codigo == CodigoRechazo.BLOQUEO_VENTANA_HORARIA:
            ini, fin = n.ventana_ini, n.ventana_fin
            desvio = (ini - vis.inicio) if vis.inicio < ini else (vis.inicio - fin)
            lado = "antes de la apertura" if vis.inicio < ini else "después del cierre"
            return (f"Se atendería a las {seg_a_hhmm(vis.inicio)} en {nombre}, {desvio // 60} min {lado} de la "
                    f"ventana {seg_a_hhmm(ini)}-{seg_a_hhmm(fin)}. Negociar esa ampliación con el cliente.")
        if codigo == CodigoRechazo.BLOQUEO_TIEMPO_TRANSITO:
            transito = (vis.inicio - vr.salida) // 60
            return (f"Entraría en {nombre} con {transito} min de tránsito (máx {n.pedido.tiempo_max_en_transito_min}). "
                    f"Alternativas: vehículo refrigerado adicional o salida dedicada.")
        if codigo == CodigoRechazo.BLOQUEO_INCOMPATIBILIDAD:
            otras = sorted({self.prob.nodos[x.k].pedido.clase_carga for x in vr.visitas} - {n.pedido.clase_carga})
            return (f"Entraría en {nombre} compartiendo viaje con {', '.join(otras)}. Requiere un vehículo con "
                    f"separación estanca (si la regla lo admite) o un vehículo adicional habilitado.")
        if codigo == CodigoRechazo.BLOQUEO_JORNADA:
            regreso = max(v.regreso for v in viajes if m.viajes[v.t].fisico == vj.fisico)
            exceso = max(0, regreso - veh.turno.fin_seg) // 60
            inicio = min(v.salida for v in viajes if m.viajes[v.t].fisico == vj.fisico)
            dur = (regreso - inicio) // 60
            return (f"Entraría en {nombre} extendiendo la jornada hasta {seg_a_hhmm(regreso)} "
                    f"(+{exceso} min sobre el turno {veh.turno.inicio}-{veh.turno.fin}; duración total {dur} min).")
        # Capacidad: % de uso del viaje en la solución relajada sobre la capacidad REAL.
        cap = self.prob.capacidades[vj.fisico]
        peso = sum(self.prob.nodos[x.k].consumo.peso_int for x in vr.visitas)
        vol = sum(self.prob.nodos[x.k].consumo.volumen_int for x in vr.visitas)
        piso = sum(self.prob.nodos[x.k].piso_int[vj.fisico] for x in vr.visitas)
        excesos = [f"{d} {_pct(u, c):.0f}%" for d, u, c in
                   (("peso", peso, cap.peso), ("volumen", vol, cap.volumen), ("piso", piso, cap.piso)) if u > c]
        detalle = ", ".join(excesos) if excesos else "capacidad del compartimento térmico"
        multi = "" if veh.max_viajes > 1 else " o habilitar multi-viaje"
        return f"Entraría en {nombre} con {detalle} de uso. Falta capacidad: sumar un vehículo{multi}."

    # ---- chequeo rápido (sin re-resolver) ----
    def _capacidad_remanente(self, n: NodoPedido) -> PedidoRechazado:
        """FLOTA_SATURADA si ningún vehículo permitido tiene capacidad remanente (incluido el compartimento) en
        alguno de sus viajes posibles; si alguno la tiene, el descarte es por combinación de restricciones."""
        flota = self.prob.solicitud.flota
        usos_por_veh: dict[str, list[UsoCapacidad]] = {}
        for r in self.rutas:
            usos_por_veh.setdefault(r.vehiculo_id, []).append(r.uso_capacidad)
        con_lugar, sin_lugar = [], []
        for v in n.vehiculos_permitidos:
            veh, cap = flota[v], self.prob.capacidades[v]
            usos = usos_por_veh.get(veh.id, [])
            if len(usos) < veh.max_viajes:
                usos = usos + [None]  # queda un viaje sin usar = capacidad completa
            rango = n.pedido.rango_termico
            vol_r, piso_r = cap.por_rango.get(rango, (0, 0))
            ok = False
            for u in usos:
                ur = u.por_rango_termico.get(rango, {}) if u else {}
                ok = ok or (
                    n.consumo.peso_int <= cap.peso - (u.peso_kg * ESCALA_PESO if u else 0)
                    and n.consumo.volumen_int <= cap.volumen - (u.volumen_m3 * ESCALA_VOLUMEN if u else 0)
                    and n.piso_int[v] <= cap.piso - (u.piso_m2 * ESCALA_PISO if u else 0)
                    and n.consumo.volumen_int <= vol_r - ur.get("volumen_m3", 0) * ESCALA_VOLUMEN
                    and n.piso_int[v] <= piso_r - ur.get("piso_m2", 0) * ESCALA_PISO
                )
            (con_lugar if ok else sin_lugar).append(veh.id)
        if not con_lugar:
            return PedidoRechazado(
                pedido_id=n.pedido.id, codigo=CodigoRechazo.FLOTA_SATURADA, etapa=EtapaRechazo.SOLVER,
                detalle=f"Ningún vehículo habilitado ({', '.join(sin_lugar)}) tiene capacidad remanente suficiente",
            )
        return PedidoRechazado(
            pedido_id=n.pedido.id, codigo=CodigoRechazo.CONFLICTO_COMBINATORIO, etapa=EtapaRechazo.SOLVER,
            detalle=(f"Vehículos con capacidad remanente ({', '.join(con_lugar)}) no pueden insertarlo sin violar "
                     f"ventanas horarias, tiempo en tránsito, jornada, pausas o incompatibilidad de cargas"),
        )
