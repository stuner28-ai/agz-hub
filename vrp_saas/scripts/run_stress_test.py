"""Ejecuta el JSON de estrés contra el motor y muestra un reporte legible.

Uso:
    python scripts/run_stress_test.py                       # motor en proceso
    python scripts/run_stress_test.py --url http://localhost:8000   # contra la API levantada con uvicorn
    python scripts/run_stress_test.py --json salida.json    # además guarda la respuesta completa
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.request
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ))

DATOS = RAIZ / "tests" / "datos" / "stress_test.json"


def ejecutar(url: str | None, datos: dict) -> dict:
    if url:
        req = urllib.request.Request(
            f"{url.rstrip('/')}/api/v1/optimizar",
            data=json.dumps(datos).encode(),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=600) as r:
            return json.loads(r.read())
    from app.cdm import SolicitudOptimizacion
    from app.solver import MotorRuteo

    return MotorRuteo().optimizar(SolicitudOptimizacion.model_validate(datos)).model_dump(mode="json")


def imprimir(res: dict) -> None:
    s = res["resumen"]
    print(f"\n=== {res['empresa_id']} | estado solver: {res['estado_solver']} ===")
    print(f"Pedidos: {s['pedidos_recibidos']} recibidos, {s['pedidos_ruteados']} ruteados, "
          f"{s['pedidos_rechazados']} rechazados")
    print(f"Vehículos: {s['vehiculos_utilizados']}/{s['vehiculos_disponibles']} | "
          f"{s['distancia_total_km']} km | costo {s['costo_total']:,.0f} | cómputo {s['tiempo_computo_seg']} s")
    for r in res["rutas"]:
        u = r["uso_capacidad"]
        print(f"\n[{r['vehiculo_id']}] {r['salida']}→{r['regreso']}  {r['distancia_km']} km  "
              f"clases={r['clases_carga']}")
        print(f"   uso: peso {u['peso_pct']}% | volumen {u['volumen_pct']}% | piso {u['piso_pct']}%"
              + "".join(f" | {k}: piso {v['piso_pct']}%" for k, v in u["por_rango_termico"].items()))
        for p in r["paradas"]:
            transito = f"{p['tiempo_en_transito_min']:.0f} min"
            if p["tiempo_max_en_transito_min"]:
                transito += f" (máx {p['tiempo_max_en_transito_min']})"
            print(f"   {p['secuencia']:>2}. {p['pedido_id']:<6} llega {p['llegada']} inicia {p['inicio_servicio']} "
                  f"ventana {p['ventana_efectiva']}  {p['clase_carga']}/{p['rango_termico']}  tránsito {transito}")
    if res["rechazados"]:
        print("\nRechazados:")
        for r in res["rechazados"]:
            print(f"   {r['pedido_id']:<6} {r['codigo']:<30} [{r['etapa']}] {r['detalle']}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", help="URL base de la API (si se omite, se usa el motor en proceso)")
    ap.add_argument("--datos", default=str(DATOS))
    ap.add_argument("--json", help="Ruta donde guardar la respuesta completa")
    a = ap.parse_args()
    res = ejecutar(a.url, json.loads(Path(a.datos).read_text(encoding="utf-8")))
    imprimir(res)
    if a.json:
        Path(a.json).write_text(json.dumps(res, indent=2, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    main()
