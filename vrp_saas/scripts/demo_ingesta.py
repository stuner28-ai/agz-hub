"""Demo de punta a punta de la Fase 3: 4 archivos heterogéneos -> CDM -> consolidación -> plan -> mapa.

    python scripts/demo_ingesta.py [--mapa plan.html]

Usa ejemplos/config y ejemplos/archivos, y un directorio temporal de datos (no toca ./datos).
Sin VRP_GEOCODER_URL, los remitos que sólo traen dirección quedan en cuarentena (SIN_COORDENADAS).
"""
import argparse
import sys
import tempfile
from collections import Counter
from datetime import date
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ))

from app.ingesta import (  # noqa: E402
    AlmacenConfiguracion,
    CacheGeocodificacion,
    GeocodificadorNominatim,
    RegistroRemitos,
    ServicioGeocodificacion,
    ServiciosIngesta,
    pedidos_del_dia,
    procesar_lote,
)
from app.solver import MotorRuteo  # noqa: E402

EMPRESA, DIA = "TENANT_LOGISTICA_DEMO", date(2026, 12, 2)
FUENTES = [("wms_legacy", "remitos_wms_2026-12-02.txt"), ("sap_xml", "remitos_sap_2026-12-02.xml"),
           ("ventas_csv", "remitos_ventas_2026-12-02.csv"), ("planilla_xlsx", "remitos_planilla_2026-12-02.xlsx")]


def main() -> None:
    import os
    ap = argparse.ArgumentParser()
    ap.add_argument("--mapa", help="Ruta del mapa HTML del plan")
    a = ap.parse_args()
    almacen = AlmacenConfiguracion(RAIZ / "ejemplos" / "config")
    tmp = Path(tempfile.mkdtemp(prefix="vrp_demo_"))
    url = os.getenv("VRP_GEOCODER_URL")
    serv = ServiciosIngesta(
        ServicioGeocodificacion(CacheGeocodificacion(tmp / "geo.sqlite"), GeocodificadorNominatim(url) if url else None),
        RegistroRemitos(tmp / "remitos.sqlite"))

    print("=== INGESTA ===")
    for mapeo_id, archivo in FUENTES:
        r = procesar_lote((RAIZ / "ejemplos" / "archivos" / archivo).read_bytes(), almacen.mapeo(EMPRESA, mapeo_id),
                          EMPRESA, DIA, serv)
        print(f"\n[{mapeo_id}] {archivo}: {r.registros_leidos} registros -> {r.remitos_validos} remitos válidos, "
              f"{len(r.pedidos)} pedidos, {len(r.cuarentena)} en cuarentena")
        for q in r.cuarentena:
            print(f"   ✗ fila {q.fila} {q.clave_externa or '-'}: {q.motivo.value} — {q.detalle}")
        for c in r.consolidaciones:
            print(f"   ⊕ {c.pedido_id} = {' + '.join(c.remitos)}")

    pedidos, cons = pedidos_del_dia(EMPRESA, DIA, serv, almacen.consolidacion(EMPRESA))
    print(f"\n=== DÍA {DIA}: {len(pedidos)} pedidos (nodos) ===")
    for c in cons:
        print(f"   ⊕ {c.pedido_id} = {' + '.join(c.remitos)}")

    res = MotorRuteo().optimizar(almacen.solicitud(EMPRESA, DIA, pedidos))
    s = res.resumen
    print(f"\n=== PLAN: {s.pedidos_ruteados}/{s.pedidos_recibidos} ruteados, {s.vehiculos_utilizados} vehículos, "
          f"{s.viajes} viajes, {s.distancia_total_km} km ===")
    for r in res.rutas:
        paradas = " → ".join(p.pedido_id + (f" ({'+'.join(p.remitos_origen)})" if p.remitos_origen else "")
                             for p in r.paradas)
        print(f"   {r.vehiculo_id} v{r.viaje} {r.salida}-{r.regreso}: {paradas}")
    print("   Rechazados:", dict(Counter(f"{x.pedido_id}:{x.codigo.value}" for x in res.rechazados)))
    if a.mapa:
        from app.mapa import resultado_a_html
        Path(a.mapa).write_text(resultado_a_html(res, "Plan del día (demo ingesta)"), encoding="utf-8")
        print(f"\nMapa: {a.mapa}")


if __name__ == "__main__":
    main()
