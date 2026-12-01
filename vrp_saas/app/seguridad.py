"""Autenticación, autorización por rol y enlaces firmados.

Modos (VRP_AUTH):
  * api_key      Producción. `Authorization: Bearer vrp_<prefijo>_<secreto>`. La empresa sale de la clave, nunca
                 de un header que el cliente pueda elegir. Requiere base de datos.
  * cabecera_dev Desarrollo local sin base: la empresa sale de `X-Empresa-Id` y se conceden todos los roles.
                 NO usar en producción (se registra una advertencia al iniciar).

Roles jerárquicos: lectura < operador < admin.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import Callable, Optional, Protocol

from fastapi import HTTPException, Request

log = logging.getLogger(__name__)


class Rol(str, Enum):
    LECTURA = "lectura"
    OPERADOR = "operador"
    ADMIN = "admin"


_NIVEL = {Rol.LECTURA: 0, Rol.OPERADOR: 1, Rol.ADMIN: 2}


@dataclass(frozen=True)
class Contexto:
    empresa_id: str
    roles: frozenset[str] = field(default_factory=frozenset)
    api_key_id: Optional[str] = None

    def puede(self, rol: Rol) -> bool:
        return any(_NIVEL.get(Rol(r), -1) >= _NIVEL[rol] for r in self.roles if r in Rol._value2member_map_)


class Autenticador(Protocol):
    modo: str

    def autenticar(self, request: Request) -> Optional[Contexto]: ...


class AutenticadorDev:
    modo = "cabecera_dev"

    def autenticar(self, request: Request) -> Optional[Contexto]:
        e = request.headers.get("x-empresa-id")
        return Contexto(e, frozenset(r.value for r in Rol)) if e else None


class AutenticadorApiKey:
    modo = "api_key"

    def __init__(self, repo, cache_seg: float = 60, tocar_cada_seg: float = 300):
        self.repo = repo
        self.cache_seg = cache_seg  # una revocación tarda como máximo esto en verse en cada instancia
        self.tocar_cada = tocar_cada_seg
        self._cache: dict[str, tuple[float, Optional[dict]]] = {}
        self._tocado: dict[str, float] = {}
        self._lock = threading.Lock()

    def _registro(self, prefijo: str) -> Optional[dict]:
        with self._lock:
            c = self._cache.get(prefijo)
            if c and c[0] > time.monotonic():
                return c[1]
        r = self.repo.por_prefijo(prefijo)
        with self._lock:
            self._cache[prefijo] = (time.monotonic() + self.cache_seg, r)
        return r

    def invalidar(self) -> None:
        with self._lock:
            self._cache.clear()

    def autenticar(self, request: Request) -> Optional[Contexto]:
        from app.persistencia.repos import hash_clave

        h = request.headers.get("authorization", "")
        if not h.lower().startswith("bearer "):
            return None
        clave = h[7:].strip()
        partes = clave.split("_", 2)
        if len(partes) != 3 or partes[0] != "vrp":
            return None
        r = self._registro(partes[1])
        if (r is None or r["revocada"] is not None or not r["activa"]
                or not hmac.compare_digest(r["hash"], hash_clave(clave))):
            return None
        ahora = time.monotonic()
        if ahora - self._tocado.get(r["id"], 0) > self.tocar_cada:  # no escribir en cada request
            self._tocado[r["id"]] = ahora
            try:
                self.repo.tocar(r["id"])
            except Exception:
                log.warning("No se pudo registrar el último uso de la API key", exc_info=True)
        return Contexto(r["empresa_id"], frozenset(r["roles"]), r["id"])


def requiere(rol: Rol, opcional_en_dev: bool = False) -> Callable[[Request], Optional[Contexto]]:
    """Dependencia FastAPI. `opcional_en_dev`: en modo cabecera_dev se admite no enviar X-Empresa-Id (los
    endpoints síncronos toman la empresa de la solicitud). En modo api_key la credencial siempre es obligatoria."""

    def dependencia(request: Request) -> Optional[Contexto]:
        aut: Autenticador = getattr(request.app.state, "autenticador", None) or AutenticadorDev()
        ctx = aut.autenticar(request)
        if ctx is None:
            if aut.modo == "cabecera_dev":
                if opcional_en_dev:
                    return None
                raise HTTPException(422, "Falta el header X-Empresa-Id")
            raise HTTPException(401, "Credencial ausente o inválida", headers={"WWW-Authenticate": "Bearer"})
        if not ctx.puede(rol):
            raise HTTPException(403, f"Se requiere rol '{rol.value}'")
        return ctx

    return dependencia


def verificar_empresa(ctx: Optional[Contexto], empresa_id: str) -> None:
    if ctx is not None and ctx.empresa_id != empresa_id:
        raise HTTPException(403, "La solicitud declara una empresa distinta a la de la credencial")


class EnlacesFirmados:
    """Token HMAC con vencimiento para abrir el mapa de un trabajo desde un navegador (sin headers)."""

    def __init__(self, secreto: bytes):
        self.secreto = secreto

    @staticmethod
    def _b64(b: bytes) -> str:
        return base64.urlsafe_b64encode(b).decode().rstrip("=")

    def firmar(self, trabajo_id: str, empresa_id: str, ttl: timedelta) -> tuple[str, datetime]:
        expira = datetime.now(timezone.utc) + ttl
        carga = self._b64(json.dumps({"t": trabajo_id, "e": empresa_id, "x": int(expira.timestamp())}).encode())
        firma = self._b64(hmac.new(self.secreto, carga.encode(), hashlib.sha256).digest())
        return f"{carga}.{firma}", expira

    def verificar(self, token: str, trabajo_id: str) -> Optional[str]:
        """-> empresa_id si el token es auténtico, vigente y corresponde a ese trabajo."""
        try:
            carga, firma = token.split(".", 1)
            esperada = self._b64(hmac.new(self.secreto, carga.encode(), hashlib.sha256).digest())
            if not hmac.compare_digest(firma, esperada):
                return None
            datos = json.loads(base64.urlsafe_b64decode(carga + "=" * (-len(carga) % 4)))
        except Exception:
            return None
        if datos.get("t") != trabajo_id or datos.get("x", 0) < time.time():
            return None
        return datos.get("e")
