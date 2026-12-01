"""Métricas Prometheus (/metrics). Se registran en el proceso de la API (los workers sólo calculan).

Con varios procesos uvicorn (--workers N) configurar PROMETHEUS_MULTIPROC_DIR (modo multiproceso del cliente).
"""
from prometheus_client import Counter, Gauge, Histogram

TRABAJOS = Counter("vrp_trabajos_total", "Trabajos finalizados por estado", ["estado"])
DURACION_SOLVE = Histogram("vrp_trabajo_duracion_segundos", "Duración de ejecución de trabajos",
                           buckets=(1, 2, 5, 10, 20, 30, 60, 120, 300, 600))
EN_PROCESO = Gauge("vrp_trabajos_en_proceso_local", "Trabajos ejecutándose en esta instancia")
RECUPERADOS = Counter("vrp_trabajos_recuperados_total", "Trabajos retomados por lease vencido")
INGESTA = Counter("vrp_ingesta_remitos_total", "Remitos procesados por la ingesta", ["resultado"])
PEDIDOS_RECHAZADOS = Counter("vrp_pedidos_rechazados_total", "Pedidos rechazados por el motor", ["codigo"])
