"""Ejecuta el JSON de estrés contra el motor y muestra un reporte legible.

Uso:
    python scripts/run_stress_test.py                       # motor en proceso
    python scripts/run_stress_test.py --url http://localhost:8000   # contra la API levantada con uvicorn
    python scripts/run_stress_test.py --url http://localhost:8000 --asincrono   # vía /api/v1/trabajos (202 + polling)
    python scripts/run_stress_test.py --json salida.json    # además guarda la respuesta completa
    python scripts/run_stress_test.py --mapa plan.html --geojson plan.geojson   # visualización (Fase 2)
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.request
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ))

DATOS = RAIZ / "tests" / "datos" / "stress_test.json"


def _http(metodo: str, url: str, cuerpo: dict | None = None, headers: dict | None = None) -> dict:
    req = urllib.request.Request(url, method=metodo, data=json.dumps(cuerpo).encode() if cuerpo else None,
                                 headers={"Content-Type": "application/json", **(headers or {})})
    with urllib.request.urlopen(req, timeout=600) as r:
        return json.loads(r.read())


def ejecutar_asincrono(url: str, datos: dict) -> dict:
    h = {"X-Empresa-Id": datos["empresa_id"]}
    t = _http("POST", f"{url.rstrip('/')}/api/v1/trabajos", {"solicitud": datos}, h)
    print(f"Trabajo {t['trabajo_id']} encolado ({t['estado']}); consultando {t['url_estado']}")
    while True:
        t = _http("GET", t["url_estado"], headers=h)
        if t["estado"] in ("COMPLETADO", "ERROR", "CANCELADO"):
            break
        print(f"   ... {t['estado']}")
        time.sleep(1)
    if t["estado"] != "COMPLETADO":
        raise SystemExit(f"Trabajo {t['estado']}: {t.get('error')}")
    return t["resultado"]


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
    print(f"Vehículos: {s['vehiculos_utilizados']}/{s['vehiculos_disponibles']} ({s['viajes']} viajes) | "
          f"{s['distancia_total_km']} km | costo {s['costo_total']:,.0f} | cómputo {s['tiempo_computo_seg']} s")
    if res.get("estrategia_inicial_usada"):
        print(f"Estrategia inicial usada: {res['estrategia_inicial_usada']}")
    print("\nJornadas:")
    for j in res["jornadas"]:
        pausas = ", ".join(f"{p['nombre']} {p['inicio']}-{p['fin']} [{p['lugar']}]" for p in j["pausas"]) or "-"
        print(f"   {j['vehiculo_id']:<15} {j['inicio']}→{j['fin']} ({j['duracion_min']:.0f} min) "
              f"{j['viajes']} viaje(s), {j['pedidos']} pedidos | pausas: {pausas}")
    for r in res["rutas"]:
        u = r["uso_capacidad"]
        print(f"\n[{r['vehiculo_id']} · viaje {r['viaje']}] {r['salida']}→{r['regreso']}  {r['distancia_km']} km  "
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
            for lim, sug in zip(r.get("restricciones_limitantes", []), r.get("sugerencias", [])):
                print(f"          ↳ {lim}: {sug}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", help="URL base de la API (si se omite, se usa el motor en proceso)")
    ap.add_argument("--datos", default=str(DATOS))
    ap.add_argument("--json", help="Ruta donde guardar la respuesta completa")
    ap.add_argument("--asincrono", action="store_true", help="Usar /api/v1/trabajos (requiere --url)")
    ap.add_argument("--mapa", help="Ruta del mapa HTML a generar (activa el trazado por calle)")
    ap.add_argument("--geojson", help="Ruta del GeoJSON a generar (activa el trazado por calle)")
    a = ap.parse_args()
    datos = json.loads(Path(a.datos).read_text(encoding="utf-8"))
    if a.mapa or a.geojson:
        datos["configuracion"]["incluir_geometria"] = True
    res = ejecutar_asincrono(a.url, datos) if a.asincrono and a.url else ejecutar(a.url, datos)
    imprimir(res)
    if a.json:
        Path(a.json).write_text(json.dumps(res, indent=2, ensure_ascii=False), encoding="utf-8")
    if a.mapa or a.geojson:
        from app.cdm import ResultadoOptimizacion
        from app.mapa import resultado_a_geojson, resultado_a_html

        r = ResultadoOptimizacion.model_validate(res)
        if a.mapa:
            Path(a.mapa).write_text(resultado_a_html(r, f"Plan de ruteo · {r.empresa_id}"), encoding="utf-8")
            print(f"\nMapa: {a.mapa}")
        if a.geojson:
            Path(a.geojson).write_text(json.dumps(resultado_a_geojson(r), ensure_ascii=False), encoding="utf-8")
            print(f"GeoJSON: {a.geojson}")


if __name__ == "__main__":
    main()
