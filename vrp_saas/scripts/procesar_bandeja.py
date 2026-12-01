"""Procesa la bandeja de entrada SFTP una vez (cron) o en bucle.

    python scripts/procesar_bandeja.py --raiz /srv/sftp/vrp            # una pasada
    python scripts/procesar_bandeja.py --raiz /srv/sftp/vrp --loop 30  # cada 30 s

Usa VRP_CONFIG_DIR (mapeos y operación por empresa), VRP_DATOS_DIR y VRP_GEOCODER_URL.
Alternativa: definir VRP_BANDEJA_DIR y la API la procesa sola en segundo plano.
"""
import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.ingesta import AlmacenConfiguracion, procesar_bandeja, servicios_desde_entorno  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--raiz", required=True)
    ap.add_argument("--loop", type=float, help="Segundos entre pasadas (sin esto: una sola pasada)")
    ap.add_argument("--estabilidad", type=float, default=5.0, help="Segundos sin cambios antes de tomar un archivo")
    a = ap.parse_args()
    servicios, almacen = servicios_desde_entorno(), AlmacenConfiguracion()
    while True:
        for r in procesar_bandeja(a.raiz, servicios, almacen, a.estabilidad):
            print(json.dumps(r, ensure_ascii=False))
        if not a.loop:
            break
        time.sleep(a.loop)


if __name__ == "__main__":
    main()
