"""Resultado de optimización -> GeoJSON FeatureCollection (depósitos, viajes, paradas, pedidos rechazados).

Sirve para el mapa propio y para cualquier visor GIS (QGIS, Kepler.gl, geojson.io).
"""
from __future__ import annotations

from app.cdm import ResultadoOptimizacion, Ruta

# Paleta categórica de alto contraste sobre fondo de mapa claro (un color por vehículo físico).
PALETA = ["#2563eb", "#dc2626", "#059669", "#d97706", "#7c3aed", "#db2777", "#0891b2", "#65a30d",
          "#ea580c", "#4f46e5", "#0d9488", "#b91c1c", "#9333ea", "#ca8a04", "#0284c7", "#be123c"]


def colores_por_vehiculo(res: ResultadoOptimizacion) -> dict[str, str]:
    ids = list(dict.fromkeys([j.vehiculo_id for j in res.jornadas] + [r.vehiculo_id for r in res.rutas]))
    return {v: PALETA[i % len(PALETA)] for i, v in enumerate(ids)}


def _trazado(r: Ruta, deps: dict[str, list[float]]) -> tuple[list[list[float]], str]:
    if r.geometria:
        return r.geometria, r.geometria_fuente or "?"
    puntos = [deps[r.deposito_salida]] if r.deposito_salida in deps else []
    puntos += [[p.lon, p.lat] for p in r.paradas]
    fin = r.deposito_regreso or r.deposito_salida
    if fin in deps:
        puntos.append(deps[fin])
    return puntos, "LINEA_RECTA"


def _punto(lon: float, lat: float, props: dict) -> dict:
    return {"type": "Feature", "geometry": {"type": "Point", "coordinates": [lon, lat]}, "properties": props}


def resultado_a_geojson(res: ResultadoOptimizacion) -> dict:
    colores = colores_por_vehiculo(res)
    deps = {d.id: [d.lon, d.lat] for d in res.depositos}
    features: list[dict] = []
    for d in res.depositos:
        features.append(_punto(d.lon, d.lat, {"tipo": "deposito", "id": d.id, "nombre": d.nombre}))
    for r in res.rutas:
        coords, fuente = _trazado(r, deps)
        u = r.uso_capacidad
        base = {"vehiculo_id": r.vehiculo_id, "viaje": r.viaje, "color": colores[r.vehiculo_id]}
        if len(coords) >= 2:
            features.append({"type": "Feature", "geometry": {"type": "LineString", "coordinates": coords},
                             "properties": {**base, "tipo": "ruta", "chofer_id": r.chofer_id,
                                            "salida": r.salida, "regreso": r.regreso,
                                            "distancia_km": r.distancia_km, "duracion_min": r.duracion_min,
                                            "costo": r.costo, "clases_carga": r.clases_carga,
                                            "peso_pct": u.peso_pct, "volumen_pct": u.volumen_pct,
                                            "piso_pct": u.piso_pct, "paradas": len(r.paradas),
                                            "perfil_ruteo": r.perfil_ruteo, "trazado": fuente}})
        for p in r.paradas:
            features.append(_punto(p.lon, p.lat, {
                **base, "tipo": "parada", "secuencia": p.secuencia, "pedido_id": p.pedido_id,
                "cliente_id": p.cliente_id, "llegada": p.llegada, "inicio_servicio": p.inicio_servicio,
                "fin_servicio": p.fin_servicio, "espera_min": p.espera_min, "ventana": p.ventana_efectiva,
                "clase_carga": p.clase_carga, "rango_termico": p.rango_termico,
                "tiempo_en_transito_min": p.tiempo_en_transito_min,
                "tiempo_max_en_transito_min": p.tiempo_max_en_transito_min,
                "peso_kg": p.peso_kg, "volumen_m3": p.volumen_m3, "piso_m2": p.piso_m2}))
    for x in res.rechazados:
        if x.lat is None or x.lon is None:
            continue
        features.append(_punto(x.lon, x.lat, {
            "tipo": "rechazado", "pedido_id": x.pedido_id, "codigo": x.codigo.value, "etapa": x.etapa.value,
            "detalle": x.detalle, "restricciones_limitantes": x.restricciones_limitantes,
            "sugerencias": x.sugerencias}))
    return {"type": "FeatureCollection", "features": features,
            "properties": {"empresa_id": res.empresa_id, "estado_solver": res.estado_solver,
                           "resumen": res.resumen.model_dump(),
                           "cartografia": res.cartografia.model_dump() if res.cartografia else None,
                           "jornadas": [j.model_dump() for j in res.jornadas], "colores": colores}}
