"""Optimización asíncrona: POST devuelve 202 + trabajo_id; el resultado se consulta por GET o llega por webhook.

Fase 1/2: pool de procesos local + repositorio en memoria.
Fase 4: `RepositorioTrabajos` -> PostgreSQL/Redis y el pool -> cola distribuida (Celery/RQ), misma interfaz.
"""
from .gestor import GestorTrabajos, SolicitudTrabajo
from .repositorio import RepositorioMemoria, RepositorioTrabajos

__all__ = ["GestorTrabajos", "SolicitudTrabajo", "RepositorioMemoria", "RepositorioTrabajos"]
