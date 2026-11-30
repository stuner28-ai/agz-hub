"""Orquestador: pre-procesa, construye el modelo, resuelve y traduce la solución al contrato de salida."""
from __future__ import annotations

import logging
import time
from typing import Optional

from ortools.constraint_solver import routing_enums_pb2

from app.cartografia import ProveedorMatriz
from app.cdm import (
    CodigoRechazo,
    EtapaRechazo,
    NodoDiagnostico,
    Parada,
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

from .modelo import ModeloRuteo, construir_modelo

log = logging.getLogger(__name__)


def _pct(usado: float, cap: float) -> float:
    return round(100.0 * usado / cap, 1) if cap else 0.0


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
                    piso_m2=round(n.consumo.piso_m2, 3),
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
        estado = "SIN_PEDIDOS_RUTEABLES"

        if prob.nodos:
            try:
                modelo = construir_modelo(prob)
                solucion = modelo.routing.SolveWithParameters(modelo.parametros)
                estado = routing_enums_pb2.RoutingSearchStatus.Value.Name(modelo.routing.status())
            except Exception as exc:  # nunca propagar un fallo del solver al lote completo
                log.exception("Fallo del solver")
                solucion, estado = None, f"ERROR_SOLVER: {exc}"
            if solucion is None:
                rechazados += [
                    PedidoRechazado(pedido_id=n.pedido.id, codigo=CodigoRechazo.SOLVER_SIN_SOLUCION,
                                    etapa=EtapaRechazo.SOLVER,
                                    detalle=f"El solver no encontró solución inicial ({estado})")
                    for n in prob.nodos
                ]
            else:
                rutas, descartados = self._extraer_rutas(prob, modelo, solucion)
                rechazados += [self._diagnosticar_descarte(prob, rutas, n) for n in descartados]

        return ResultadoOptimizacion(
            empresa_id=sol.empresa_id,
            estado_solver=estado,
            resumen=Resumen(
                pedidos_recibidos=len(sol.pedidos),
                pedidos_ruteados=sum(len(r.paradas) for r in rutas),
                pedidos_rechazados=len(rechazados),
                vehiculos_disponibles=len(sol.flota),
                vehiculos_utilizados=len(rutas),
                distancia_total_km=round(sum(r.distancia_km for r in rutas), 2),
                costo_total=round(sum(r.costo for r in rutas), 2),
                tiempo_computo_seg=round(time.perf_counter() - t0, 3),
            ),
            rutas=rutas,
            rechazados=rechazados,
        )

    # ------------------------------------------------------------------ extracción
    def _extraer_rutas(self, prob: ProblemaPreprocesado, m: ModeloRuteo, s) -> tuple[list[Ruta], list[NodoPedido]]:
        routing, manager = m.routing, m.manager
        dim_t = routing.GetDimensionOrDie("Tiempo")
        flota = prob.solicitud.flota
        rutas: list[Ruta] = []
        visitados: set[int] = set()

        for v, veh in enumerate(flota):
            if not routing.IsVehicleUsed(s, v):
                continue
            cap = prob.capacidades[v]
            salida = s.Value(dim_t.CumulVar(routing.Start(v)))
            paradas: list[Parada] = []
            dist_m = 0
            uso = {"peso": 0.0, "vol": 0.0, "piso": 0.0}
            uso_rango: dict[str, dict[str, float]] = {}
            prev = routing.Start(v)
            idx = s.Value(routing.NextVar(prev))
            while True:
                a, b = manager.IndexToNode(prev), manager.IndexToNode(idx)
                dist_m += m.distancia[a][b]
                if routing.IsEnd(idx):
                    break
                k = b - m.n_depositos
                visitados.add(k)
                nodo = prob.nodos[k]
                p, c = nodo.pedido, nodo.consumo
                llegada = s.Value(dim_t.CumulVar(prev)) + m.servicio[a] + m.tiempo[a][b]
                inicio = s.Value(dim_t.CumulVar(idx))
                uso["peso"] += c.peso_kg
                uso["vol"] += c.volumen_m3
                uso["piso"] += c.piso_m2
                ur = uso_rango.setdefault(p.rango_termico, {"volumen_m3": 0.0, "piso_m2": 0.0})
                ur["volumen_m3"] += c.volumen_m3
                ur["piso_m2"] += c.piso_m2
                paradas.append(Parada(
                    secuencia=len(paradas) + 1, pedido_id=p.id, cliente_id=p.cliente_id,
                    lat=p.ubicacion.lat, lon=p.ubicacion.lon,
                    llegada=seg_a_hhmm(llegada), inicio_servicio=seg_a_hhmm(inicio),
                    fin_servicio=seg_a_hhmm(inicio + c.tiempo_servicio_seg),
                    espera_min=round(max(0, inicio - llegada) / 60, 1),
                    ventana_efectiva=f"{seg_a_hhmm(nodo.ventana_ini)}-{seg_a_hhmm(nodo.ventana_fin)}",
                    tiempo_en_transito_min=round((inicio - salida) / 60, 1),
                    tiempo_max_en_transito_min=p.tiempo_max_en_transito_min,
                    clase_carga=p.clase_carga, rango_termico=p.rango_termico,
                    peso_kg=round(c.peso_kg, 2), volumen_m3=round(c.volumen_m3, 3), piso_m2=round(c.piso_m2, 3),
                ))
                prev, idx = idx, s.Value(routing.NextVar(idx))

            regreso = s.Value(dim_t.CumulVar(routing.End(v)))
            duracion_h = (regreso - salida) / 3600
            for rango, u in uso_rango.items():
                vol_cap, piso_cap = cap.por_rango.get(rango, (0, 0))
                u["volumen_pct"] = _pct(u["volumen_m3"] * ESCALA_VOLUMEN, vol_cap)
                u["piso_pct"] = _pct(u["piso_m2"] * ESCALA_PISO, piso_cap)
                u["volumen_m3"], u["piso_m2"] = round(u["volumen_m3"], 3), round(u["piso_m2"], 3)
            rutas.append(Ruta(
                vehiculo_id=veh.id,
                chofer_id=veh.chofer.id if veh.chofer else None,
                deposito_salida=veh.deposito_inicio_id,
                salida=seg_a_hhmm(salida), regreso=seg_a_hhmm(regreso),
                distancia_km=round(dist_m / 1000, 2),
                duracion_min=round(duracion_h * 60, 1),
                costo=round(veh.costo_fijo + dist_m / 1000 * veh.costo_por_km + duracion_h * veh.costo_por_hora, 2),
                clases_carga=sorted({p.clase_carga for p in paradas}),
                uso_capacidad=UsoCapacidad(
                    peso_kg=round(uso["peso"], 2), peso_pct=_pct(uso["peso"] * ESCALA_PESO, cap.peso),
                    volumen_m3=round(uso["vol"], 3), volumen_pct=_pct(uso["vol"] * ESCALA_VOLUMEN, cap.volumen),
                    piso_m2=round(uso["piso"], 3), piso_pct=_pct(uso["piso"] * ESCALA_PISO, cap.piso),
                    por_rango_termico=uso_rango,
                ),
                paradas=paradas,
            ))
        descartados = [n for k, n in enumerate(prob.nodos) if k not in visitados]
        return rutas, descartados

    # ------------------------------------------------------------------ diagnóstico de descartes
    @staticmethod
    def _diagnosticar_descarte(prob: ProblemaPreprocesado, rutas: list[Ruta], n: NodoPedido) -> PedidoRechazado:
        """FLOTA_SATURADA si ningún vehículo permitido tiene capacidad remanente para el pedido;
        si alguno la tiene, el descarte se debe a la combinación de ventanas/incompatibilidades/tránsito."""
        flota = prob.solicitud.flota
        uso = {r.vehiculo_id: r.uso_capacidad for r in rutas}
        con_lugar, sin_lugar = [], []
        for v in n.vehiculos_permitidos:
            cap, u = prob.capacidades[v], uso.get(flota[v].id)
            libre_peso = cap.peso - (u.peso_kg * ESCALA_PESO if u else 0)
            libre_vol = cap.volumen - (u.volumen_m3 * ESCALA_VOLUMEN if u else 0)
            libre_piso = cap.piso - (u.piso_m2 * ESCALA_PISO if u else 0)
            rango = n.pedido.rango_termico
            vol_r, piso_r = cap.por_rango.get(rango, (0, 0))
            ur = u.por_rango_termico.get(rango, {}) if u else {}
            libre_vol_r = vol_r - ur.get("volumen_m3", 0) * ESCALA_VOLUMEN
            libre_piso_r = piso_r - ur.get("piso_m2", 0) * ESCALA_PISO
            ok = (n.consumo.peso_int <= libre_peso and n.consumo.volumen_int <= libre_vol
                  and n.consumo.piso_int <= libre_piso
                  and n.consumo.volumen_int <= libre_vol_r and n.consumo.piso_int <= libre_piso_r)
            (con_lugar if ok else sin_lugar).append(flota[v].id)
        if not con_lugar:
            return PedidoRechazado(
                pedido_id=n.pedido.id, codigo=CodigoRechazo.FLOTA_SATURADA, etapa=EtapaRechazo.SOLVER,
                detalle=f"Ningún vehículo habilitado ({', '.join(sin_lugar)}) tiene capacidad remanente suficiente",
            )
        return PedidoRechazado(
            pedido_id=n.pedido.id, codigo=CodigoRechazo.CONFLICTO_COMBINATORIO, etapa=EtapaRechazo.SOLVER,
            detalle=(f"Vehículos con capacidad remanente ({', '.join(con_lugar)}) no pueden insertarlo sin violar "
                     f"ventanas horarias, tiempo en tránsito, jornada o incompatibilidad de cargas"),
        )
