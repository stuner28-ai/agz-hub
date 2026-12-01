"""Administración de la base (alta de empresas, primera API key, importación de configuración).

    export VRP_DB_URL=postgresql+psycopg://vrp_app:...@db/vrp
    python scripts/admin.py crear-empresa ACME "ACME Logística" --max-concurrentes 3
    python scripts/admin.py crear-api-key ACME "integracion-wms" --roles operador
    python scripts/admin.py importar-config ACME --desde ejemplos/config    # operacion.json + mapeos/*.json

La primera API key admin de cada empresa se crea acá; las siguientes, desde la API (/api/v1/admin/api-keys).
"""
import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.ingesta.configuracion import AlmacenConfiguracion  # noqa: E402
from app.persistencia.db import BaseDatos  # noqa: E402
from app.persistencia.repos import AlmacenConfiguracionDB, RepoApiKeys, RepoEmpresas  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=os.getenv("VRP_DB_URL"), help="Por defecto VRP_DB_URL")
    sub = ap.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("crear-empresa")
    e.add_argument("empresa_id")
    e.add_argument("nombre")
    e.add_argument("--max-concurrentes", type=int, default=2)
    e.add_argument("--max-pedidos", type=int, default=2000)
    e.add_argument("--max-tiempo-seg", type=int, default=120)
    e.add_argument("--zona-horaria", default="America/Argentina/Buenos_Aires")
    e.add_argument("--sin-api-key", action="store_true", help="No crear la API key admin inicial")
    k = sub.add_parser("crear-api-key")
    k.add_argument("empresa_id")
    k.add_argument("nombre")
    k.add_argument("--roles", nargs="+", default=["operador"], choices=["lectura", "operador", "admin"])
    i = sub.add_parser("importar-config")
    i.add_argument("empresa_id")
    i.add_argument("--desde", required=True, help="Directorio con empresas/<id>/operacion.json y mapeos/")
    a = ap.parse_args()
    if not a.db:
        raise SystemExit("Definir VRP_DB_URL o --db")
    db = BaseDatos(a.db)
    try:
        if a.cmd == "crear-empresa":
            RepoEmpresas(db).crear(a.empresa_id, a.nombre, a.max_concurrentes, a.max_pedidos, a.max_tiempo_seg,
                                   a.zona_horaria)
            salida = {"empresa_id": a.empresa_id}
            if not a.sin_api_key:
                kid, clave = RepoApiKeys(db).crear(a.empresa_id, "admin-inicial", ["admin"])
                salida.update(api_key_id=kid, api_key=clave,
                              aviso="Guardar la clave ahora: no se vuelve a mostrar")
        elif a.cmd == "crear-api-key":
            kid, clave = RepoApiKeys(db).crear(a.empresa_id, a.nombre, a.roles)
            salida = {"api_key_id": kid, "api_key": clave, "roles": a.roles,
                      "aviso": "Guardar la clave ahora: no se vuelve a mostrar"}
        else:
            salida = AlmacenConfiguracionDB(db).importar_desde(AlmacenConfiguracion(a.desde), a.empresa_id)
        print(json.dumps(salida, ensure_ascii=False, indent=2))
    finally:
        db.cerrar()


if __name__ == "__main__":
    main()
