"""Optimización asíncrona: POST devuelve 202 + trabajo_id; el resultado se consulta por GET o llega por webhook.

Cola en memoria (un nodo, sin base) o en PostgreSQL (varias instancias, ver app/persistencia/repos.py).
"""
from .cola import ColaMemoria, ColaTrabajos
from .gestor import GestorTrabajos, SolicitudTrabajo

__all__ = ["ColaMemoria", "ColaTrabajos", "GestorTrabajos", "SolicitudTrabajo"]
