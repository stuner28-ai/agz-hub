"""Repositorios sobre PostgreSQL (o SQLite para un nodo). Misma interfaz que las implementaciones locales:
el resto del sistema no sabe dónde se guardan los datos.

Todas las operaciones por empresa abren la transacción con `tx(empresa_id)` (RLS) y además filtran por empresa:
doble barrera ante errores de programación.
"""
from __future__ import annotations

import hashlib
import json
import re
import secrets
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional

from sqlalchemy import and_, func, insert, select, text, update
from sqlalchemy.dialects import postgresql, sqlite

from app.cdm import EstadoTrabajo, Pedido, ResultadoOptimizacion, Trabajo
from app.ingesta.configuracion import AlmacenConfiguracion, ConfiguracionInexistente
from app.ingesta.geocodificacion import Punto, normalizar
from app.ingesta.modelos import ID_SEGURO, MapeoEmpresa, ResultadoIngesta
from app.ingesta.registro import Estado

from . import esquema as E
from .db import BaseDatos

_ID = re.compile(ID_SEGURO)


def ahora() -> datetime:
    return datetime.now(timezone.utc)


def _upsert(db: BaseDatos, tabla, valores: dict | list[dict], claves: list[str]):
    """INSERT ... ON CONFLICT (claves) DO UPDATE, portable PostgreSQL/SQLite."""
    dialecto = postgresql if db.es_postgres else sqlite
    stmt = dialecto.insert(tabla).values(valores)
    return stmt.on_conflict_do_update(index_elements=claves,
                                      set_={c.name: stmt.excluded[c.name] for c in tabla.columns if c.name not in claves})


def _utc(d: Optional[datetime]) -> Optional[datetime]:
    """SQLite devuelve datetimes sin zona: se normalizan a UTC."""
    return d.replace(tzinfo=timezone.utc) if d is not None and d.tzinfo is None else d


# ---------------------------------------------------------------------------- empresas y API keys
class RepoEmpresas:
    def __init__(self, db: BaseDatos):
        self.db = db

    def crear(self, empresa_id: str, nombre: str, max_trabajos_concurrentes: int = 2,
              max_pedidos_por_solicitud: int = 2000, max_tiempo_limite_seg: int = 120,
              zona_horaria: str = "America/Argentina/Buenos_Aires") -> None:
        from zoneinfo import ZoneInfo
        ZoneInfo(zona_horaria)  # valida
        if not _ID.match(empresa_id):
            raise ValueError(f"empresa_id inválido: {empresa_id!r}")
        with self.db.tx() as con:
            con.execute(insert(E.empresas).values(
                id=empresa_id, nombre=nombre, activa=True, zona_horaria=zona_horaria,
                max_trabajos_concurrentes=max_trabajos_concurrentes,
                max_pedidos_por_solicitud=max_pedidos_por_solicitud, max_tiempo_limite_seg=max_tiempo_limite_seg,
                creada=ahora()))

    def obtener(self, empresa_id: str) -> Optional[dict]:
        with self.db.tx() as con:
            r = con.execute(select(E.empresas).where(E.empresas.c.id == empresa_id)).mappings().first()
        return dict(r) if r else None

    def actualizar(self, empresa_id: str, **campos) -> None:
        with self.db.tx() as con:
            con.execute(update(E.empresas).where(E.empresas.c.id == empresa_id).values(**campos))


def hash_clave(clave: str) -> str:
    return hashlib.sha256(clave.encode()).hexdigest()


class RepoApiKeys:
    """Formato de clave: vrp_<prefijo>_<secreto>. Sólo se guarda el sha256 (la clave tiene 256 bits de azar:
    no necesita un hash lento). Se muestra una única vez al crearla."""

    def __init__(self, db: BaseDatos):
        self.db = db

    def crear(self, empresa_id: str, nombre: str, roles: list[str]) -> tuple[str, str]:
        prefijo = secrets.token_hex(6)
        clave = f"vrp_{prefijo}_{secrets.token_urlsafe(32)}"
        kid = uuid.uuid4().hex
        with self.db.tx() as con:
            con.execute(insert(E.api_keys).values(id=kid, empresa_id=empresa_id, nombre=nombre, prefijo=prefijo,
                                                  hash=hash_clave(clave), roles=sorted(set(roles)), creada=ahora()))
        return kid, clave

    def por_prefijo(self, prefijo: str) -> Optional[dict]:
        with self.db.tx() as con:
            r = con.execute(select(E.api_keys, E.empresas.c.activa).join(E.empresas)
                            .where(E.api_keys.c.prefijo == prefijo)).mappings().first()
        return dict(r) if r else None

    def tocar(self, kid: str) -> None:
        with self.db.tx() as con:
            con.execute(update(E.api_keys).where(E.api_keys.c.id == kid).values(ultimo_uso=ahora()))

    def listar(self, empresa_id: str) -> list[dict]:
        cols = [E.api_keys.c[n] for n in ("id", "nombre", "prefijo", "roles", "creada", "revocada", "ultimo_uso")]
        with self.db.tx() as con:
            return [dict(r) for r in con.execute(select(*cols).where(E.api_keys.c.empresa_id == empresa_id)
                                                 .order_by(E.api_keys.c.creada)).mappings()]

    def revocar(self, empresa_id: str, kid: str) -> bool:
        with self.db.tx() as con:
            r = con.execute(update(E.api_keys).where(and_(E.api_keys.c.id == kid, E.api_keys.c.empresa_id == empresa_id,
                                                          E.api_keys.c.revocada.is_(None))).values(revocada=ahora()))
        return r.rowcount == 1


# ---------------------------------------------------------------------------- ingesta
class RegistroRemitosDB:
    def __init__(self, db: BaseDatos):
        self.db = db

    def estado(self, empresa_id: str, fecha: date, clave: str, h: str) -> Estado:
        t = E.remitos
        with self.db.tx(empresa_id) as con:
            r = con.execute(select(t.c.huella).where(and_(t.c.empresa_id == empresa_id, t.c.fecha == fecha,
                                                          t.c.clave == clave))).scalar()
        if r is None:
            return Estado.NUEVO
        return Estado.IGUAL if r == h else Estado.DISTINTO

    def guardar(self, empresa_id: str, fecha: date, lote_id: str, items: list[tuple[str, str, Pedido]]) -> None:
        if not items:
            return
        filas = [{"empresa_id": empresa_id, "fecha": fecha, "clave": c, "huella": h,
                  "pedido": p.model_dump(mode="json"), "lote_id": lote_id, "actualizado": ahora()}
                 for c, h, p in items]
        with self.db.tx(empresa_id) as con:
            con.execute(_upsert(self.db, E.remitos, filas, ["empresa_id", "fecha", "clave"]))

    def remitos_del_dia(self, empresa_id: str, fecha: date) -> list[Pedido]:
        t = E.remitos
        with self.db.tx(empresa_id) as con:
            filas = con.execute(select(t.c.pedido).where(and_(t.c.empresa_id == empresa_id, t.c.fecha == fecha))
                                .order_by(t.c.actualizado, t.c.clave)).scalars().all()
        return [Pedido.model_validate(f) for f in filas]

    def registrar_lote(self, res: ResultadoIngesta) -> None:
        resumen = res.model_dump(mode="json", exclude={"pedidos", "cuarentena"})
        with self.db.tx(res.empresa_id) as con:
            con.execute(insert(E.lotes_ingesta).values(
                id=res.lote_id, empresa_id=res.empresa_id, mapeo_id=res.mapeo_id, fecha=res.fecha_operacion,
                recibido=res.recibido, resumen=resumen,
                cuarentena=[q.model_dump(mode="json") for q in res.cuarentena]))


class CacheGeocodificacionDB:
    def __init__(self, db: BaseDatos, ttl_negativo: timedelta = timedelta(days=7)):
        self.db = db
        self.ttl_negativo = ttl_negativo

    def correccion(self, empresa_id: str, clave: str) -> Optional[Punto]:
        t = E.geocorrecciones
        with self.db.tx(empresa_id) as con:
            r = con.execute(select(t.c.lat, t.c.lon).where(and_(t.c.empresa_id == empresa_id, t.c.clave == clave))).first()
        return Punto(r[0], r[1], "CORRECCION", "manual") if r else None

    def obtener(self, clave: str) -> tuple[bool, Optional[Punto]]:
        t = E.geocache
        with self.db.tx() as con:
            r = con.execute(select(t.c.lat, t.c.lon, t.c.precision, t.c.actualizado).where(t.c.clave == clave)).first()
        if not r:
            return False, None
        if r[0] is None:
            return _utc(r[3]) > ahora() - self.ttl_negativo, None
        return True, Punto(r[0], r[1], "CACHE", r[2] or "")

    def guardar(self, clave: str, direccion: str, res, fuente: str) -> None:
        lat, lon, prec = res if res else (None, None, None)
        with self.db.tx() as con:
            con.execute(_upsert(self.db, E.geocache, {"clave": clave, "direccion": direccion, "lat": lat, "lon": lon,
                                                     "fuente": fuente, "precision": prec, "actualizado": ahora()},
                                ["clave"]))

    def corregir(self, empresa_id: str, direccion: str, lat: float, lon: float) -> None:
        with self.db.tx(empresa_id) as con:
            con.execute(_upsert(self.db, E.geocorrecciones, {
                "empresa_id": empresa_id, "clave": normalizar(direccion), "direccion": direccion, "lat": lat,
                "lon": lon, "actualizado": ahora()}, ["empresa_id", "clave"]))


class AlmacenConfiguracionDB(AlmacenConfiguracion):
    """Configuración versionada en la base. `solicitud()` y `consolidacion()` se heredan."""

    def __init__(self, db: BaseDatos):
        self.db = db

    def _ultima(self, empresa_id: str, tipo: str, clave: str) -> Optional[dict]:
        t = E.configuraciones
        with self.db.tx(empresa_id) as con:
            r = con.execute(select(t.c.contenido, t.c.version).where(and_(
                t.c.empresa_id == empresa_id, t.c.tipo == tipo, t.c.clave == clave))
                .order_by(t.c.version.desc()).limit(1)).first()
        return {"contenido": r[0], "version": r[1]} if r else None

    def _guardar(self, empresa_id: str, tipo: str, clave: str, contenido: dict, autor: Optional[str]) -> int:
        t = E.configuraciones
        with self.db.tx(empresa_id) as con:
            v = con.execute(select(func.coalesce(func.max(t.c.version), 0)).where(and_(
                t.c.empresa_id == empresa_id, t.c.tipo == tipo, t.c.clave == clave))).scalar() + 1
            con.execute(insert(t).values(empresa_id=empresa_id, tipo=tipo, clave=clave, version=v, contenido=contenido,
                                         creada=ahora(), creada_por=autor))
        return v

    def mapeo(self, empresa_id: str, mapeo_id: str) -> MapeoEmpresa:
        if not _ID.match(mapeo_id):
            raise ConfiguracionInexistente(f"mapeo_id inválido: {mapeo_id!r}")
        r = self._ultima(empresa_id, "mapeo", mapeo_id)
        if r is None:
            raise ConfiguracionInexistente(f"No existe el mapeo '{mapeo_id}' para la empresa '{empresa_id}'")
        return MapeoEmpresa.model_validate(r["contenido"])

    def mapeos(self, empresa_id: str) -> list[str]:
        t = E.configuraciones
        with self.db.tx(empresa_id) as con:
            return sorted(con.execute(select(t.c.clave).distinct().where(and_(
                t.c.empresa_id == empresa_id, t.c.tipo == "mapeo"))).scalars())

    def operacion(self, empresa_id: str) -> dict:
        r = self._ultima(empresa_id, "operacion", "operacion")
        if r is None:
            raise ConfiguracionInexistente(f"La empresa '{empresa_id}' no tiene operación configurada")
        return r["contenido"]

    def version(self, empresa_id: str, tipo: str, clave: str) -> Optional[int]:
        r = self._ultima(empresa_id, tipo, clave)
        return r["version"] if r else None

    def guardar_operacion(self, empresa_id: str, contenido: dict, autor: Optional[str] = None) -> int:
        return self._guardar(empresa_id, "operacion", "operacion", contenido, autor)

    def guardar_mapeo(self, mapeo: MapeoEmpresa, autor: Optional[str] = None) -> int:
        return self._guardar(mapeo.empresa_id, "mapeo", mapeo.id, mapeo.model_dump(mode="json"), autor)

    def importar_desde(self, origen: AlmacenConfiguracion, empresa_id: str, autor: str = "importacion") -> dict:
        """Copia operacion.json y mapeos de la configuración en archivos (Fase 3) a la base."""
        hecho = {"operacion": None, "mapeos": {}}
        try:
            hecho["operacion"] = self.guardar_operacion(empresa_id, origen.operacion(empresa_id), autor)
        except ConfiguracionInexistente:
            pass
        for mid in origen.mapeos(empresa_id):
            hecho["mapeos"][mid] = self.guardar_mapeo(origen.mapeo(empresa_id, mid), autor)
        return hecho


# ---------------------------------------------------------------------------- cola de trabajos distribuida
LOCK_RECLAMO = 7_240_001  # clave del advisory lock de la cola


class ColaTrabajosDB:
    """Cola en la base: varias instancias de la API reclaman con SELECT ... FOR UPDATE SKIP LOCKED (PostgreSQL),
    respetando el máximo de trabajos simultáneos de cada empresa. En SQLite (un nodo) la escritura serializada
    cumple el mismo rol."""

    def __init__(self, db: BaseDatos):
        self.db = db

    @staticmethod
    def _a_trabajo(r: Any) -> Trabajo:
        return Trabajo(trabajo_id=r["id"], empresa_id=r["empresa_id"], estado=EstadoTrabajo(r["estado"]),
                       creado=_utc(r["creado"]), iniciado=_utc(r["iniciado"]), finalizado=_utc(r["finalizado"]),
                       tiempo_limite_seg=r["tiempo_limite_seg"], url_estado=r["url_estado"],
                       webhook_url=r["webhook_url"], webhook_entregado=r["webhook_entregado"], error=r["error"],
                       resultado=ResultadoOptimizacion.model_validate(r["resultado"]) if r.get("resultado") else None)

    def encolar(self, trabajo: Trabajo, solicitud_json: str) -> None:
        with self.db.tx(trabajo.empresa_id) as con:
            con.execute(insert(E.trabajos).values(
                id=trabajo.trabajo_id, empresa_id=trabajo.empresa_id, estado=trabajo.estado.value,
                creado=trabajo.creado, tiempo_limite_seg=trabajo.tiempo_limite_seg, url_estado=trabajo.url_estado,
                webhook_url=trabajo.webhook_url, solicitud=json.loads(solicitud_json), intentos=0))

    def reclamar(self, instancia: str, lease_seg: float) -> Optional[tuple[str, str]]:
        t, e = E.trabajos, E.empresas
        # Alias explícitos: si la subconsulta usara `trabajos` sin alias, SQLAlchemy la correlacionaría con la tabla
        # del UPDATE externo y dejaría de ser una búsqueda independiente.
        c, x = t.alias("candidato"), t.alias("en_curso")
        en_proceso = (select(func.count()).select_from(x)
                      .where(and_(x.c.empresa_id == c.c.empresa_id, x.c.estado == "EN_PROCESO")).scalar_subquery())
        candidato = (select(c.c.id).join(e, e.c.id == c.c.empresa_id)
                     .where(and_(c.c.estado == "PENDIENTE", en_proceso < e.c.max_trabajos_concurrentes))
                     .order_by(c.c.creado).limit(1))
        if self.db.es_postgres:
            candidato = candidato.with_for_update(of=c, skip_locked=True)
        ts = ahora()
        with self.db.tx(sistema=True) as con:
            if self.db.es_postgres:
                # Serializa los reclamos (duran milisegundos): sin esto, dos instancias podrían ver a la vez
                # "1 en proceso < 2" y superar el tope de la empresa. Con READ COMMITTED, el UPDATE siguiente
                # ve los reclamos ya confirmados por las demás instancias.
                con.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": LOCK_RECLAMO})
            r = con.execute(update(t).where(and_(t.c.id == candidato.scalar_subquery(), t.c.estado == "PENDIENTE"))
                            .values(estado="EN_PROCESO", iniciado=ts, instancia=instancia,
                                    lease_hasta=ts + timedelta(seconds=lease_seg), intentos=t.c.intentos + 1)
                            .returning(t.c.id, t.c.solicitud)).first()
        return (r[0], json.dumps(r[1])) if r else None

    def renovar(self, ids: list[str], instancia: str, lease_seg: float) -> None:
        t = E.trabajos
        with self.db.tx(sistema=True) as con:
            con.execute(update(t).where(and_(t.c.id.in_(ids), t.c.instancia == instancia, t.c.estado == "EN_PROCESO"))
                        .values(lease_hasta=ahora() + timedelta(seconds=lease_seg)))

    def _finalizar(self, tid: str, instancia: str, **campos) -> Optional[Trabajo]:
        t = E.trabajos
        with self.db.tx(sistema=True) as con:
            r = con.execute(update(t).where(and_(t.c.id == tid, t.c.instancia == instancia, t.c.estado == "EN_PROCESO"))
                            .values(finalizado=ahora(), lease_hasta=None, **campos).returning(*t.c)).mappings().first()
        return self._a_trabajo(dict(r)) if r else None

    def completar(self, trabajo_id: str, instancia: str, resultado_json: str) -> Optional[Trabajo]:
        return self._finalizar(trabajo_id, instancia, estado="COMPLETADO", resultado=json.loads(resultado_json))

    def fallar(self, trabajo_id: str, instancia: str, error: str) -> Optional[Trabajo]:
        return self._finalizar(trabajo_id, instancia, estado="ERROR", error=error)

    def cancelar(self, trabajo_id: str, empresa_id: str) -> Optional[bool]:
        t = E.trabajos
        with self.db.tx(empresa_id) as con:
            existe = con.execute(select(t.c.estado).where(and_(t.c.id == trabajo_id, t.c.empresa_id == empresa_id))).first()
            if existe is None:
                return None
            r = con.execute(update(t).where(and_(t.c.id == trabajo_id, t.c.empresa_id == empresa_id,
                                                 t.c.estado == "PENDIENTE"))
                            .values(estado="CANCELADO", finalizado=ahora()))
        return r.rowcount == 1

    def obtener(self, trabajo_id: str, empresa_id: str) -> Optional[Trabajo]:
        t = E.trabajos
        with self.db.tx(empresa_id) as con:
            r = con.execute(select(t).where(and_(t.c.id == trabajo_id, t.c.empresa_id == empresa_id))).mappings().first()
        return self._a_trabajo(dict(r)) if r else None

    def listar(self, empresa_id: str, estado: Optional[EstadoTrabajo] = None, limite: int = 100) -> list[Trabajo]:
        t = E.trabajos
        cols = [c for c in t.c if c.name not in ("solicitud", "resultado")]  # el listado no trae los JSON grandes
        q = select(*cols).where(t.c.empresa_id == empresa_id)
        if estado is not None:
            q = q.where(t.c.estado == estado.value)
        with self.db.tx(empresa_id) as con:
            filas = con.execute(q.order_by(t.c.creado.desc()).limit(limite)).mappings().all()
        return [self._a_trabajo(dict(r)) for r in filas]

    def marcar_webhook(self, trabajo_id: str, entregado: bool) -> None:
        with self.db.tx(sistema=True) as con:
            con.execute(update(E.trabajos).where(E.trabajos.c.id == trabajo_id).values(webhook_entregado=entregado))

    def recuperar_vencidos(self, max_intentos: int) -> list[str]:
        t = E.trabajos
        vencido = and_(t.c.estado == "EN_PROCESO", t.c.lease_hasta < ahora())
        with self.db.tx(sistema=True) as con:
            agotados = con.execute(update(t).where(and_(vencido, t.c.intentos >= max_intentos)).values(
                estado="ERROR", finalizado=ahora(), lease_hasta=None,
                error="Se perdió la instancia que lo ejecutaba (intentos agotados)").returning(t.c.id)).scalars().all()
            reencolados = con.execute(update(t).where(and_(vencido, t.c.intentos < max_intentos)).values(
                estado="PENDIENTE", iniciado=None, instancia=None, lease_hasta=None).returning(t.c.id)).scalars().all()
        return list(agotados) + list(reencolados)

    def en_proceso(self, empresa_id: str) -> int:
        t = E.trabajos
        with self.db.tx(empresa_id) as con:
            return con.execute(select(func.count()).where(and_(t.c.empresa_id == empresa_id,
                                                               t.c.estado == "EN_PROCESO"))).scalar()

    def resultado(self, trabajo_id: str, empresa_id: str) -> Optional[ResultadoOptimizacion]:
        tr = self.obtener(trabajo_id, empresa_id)
        return tr.resultado if tr else None


# ---------------------------------------------------------------------------- entregas reales (Fase 5)
def _minutos(hhmm: str) -> int:
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


class RepoEntregas:
    """Registra lo que pasó en la calle y lo compara con el plan (si se informa el trabajo).

    Las horas reales llegan con zona horaria; el plan está en hora local de la empresa (`empresas.zona_horaria`).
    """

    def __init__(self, db: BaseDatos, cola: ColaTrabajosDB, empresas: RepoEmpresas):
        self.db, self.cola, self.empresas = db, cola, empresas

    def registrar(self, empresa_id: str, registros: list) -> list:
        from zoneinfo import ZoneInfo

        from app.cdm.entregas import EntregaRegistrada

        emp = self.empresas.obtener(empresa_id)
        tz = ZoneInfo(emp["zona_horaria"] if emp else "UTC")
        planes: dict[str, dict] = {}
        salida, filas = [], []
        for reg in registros:
            plan = None
            if reg.trabajo_id:
                if reg.trabajo_id not in planes:
                    res = self.cola.resultado(reg.trabajo_id, empresa_id)
                    planes[reg.trabajo_id] = {p.pedido_id: p for r in res.rutas for p in r.paradas} if res else {}
                plan = planes[reg.trabajo_id].get(reg.pedido_id)
            e = EntregaRegistrada(**reg.model_dump())
            if plan is not None:
                e.cliente_id = plan.cliente_id
                e.inicio_planificado = plan.inicio_servicio
                e.ventana_planificada = plan.ventana_efectiva
                e.descarga_planificada_min = _minutos(plan.fin_servicio) - _minutos(plan.inicio_servicio)
                real = reg.inicio_descarga_real or reg.llegada_real
                if real is not None:
                    local = real.astimezone(tz)
                    m_real = local.hour * 60 + local.minute + local.second / 60
                    e.desvio_inicio_min = round(m_real - _minutos(plan.inicio_servicio), 1)
                    ini, fin = plan.ventana_efectiva.split("-")
                    e.dentro_ventana = _minutos(ini) <= m_real <= _minutos(fin)
            if reg.inicio_descarga_real and reg.fin_descarga_real:
                e.descarga_real_min = round((reg.fin_descarga_real - reg.inicio_descarga_real).total_seconds() / 60, 1)
            salida.append(e)
            fila = e.model_dump(mode="python")
            fila["resultado"] = e.resultado.value
            filas.append({**fila, "empresa_id": empresa_id, "registrado": ahora()})
        if filas:
            with self.db.tx(empresa_id) as con:
                con.execute(_upsert(self.db, E.entregas, filas, ["empresa_id", "fecha", "pedido_id"]))
        return salida

    def listar(self, empresa_id: str, desde: date, hasta: date) -> list[dict]:
        t = E.entregas
        with self.db.tx(empresa_id) as con:
            return [dict(r) for r in con.execute(
                select(t).where(and_(t.c.empresa_id == empresa_id, t.c.fecha >= desde, t.c.fecha <= hasta))
                .order_by(t.c.fecha, t.c.vehiculo_id, t.c.secuencia_real)).mappings()]

    def resumen(self, empresa_id: str, desde: date, hasta: date, top: int = 10):
        from app.cdm.entregas import ResumenEntregas

        filas = self.listar(empresa_id, desde, hasta)
        n = len(filas)
        por_res: dict[str, int] = {}
        for f in filas:
            por_res[f["resultado"]] = por_res.get(f["resultado"], 0) + 1
        comparables = [f for f in filas if f["dentro_ventana"] is not None]
        desvios = sorted(f["desvio_inicio_min"] for f in filas if f["desvio_inicio_min"] is not None)
        exceso: dict[str, list[float]] = {}
        for f in filas:
            if f["cliente_id"] and f["descarga_real_min"] is not None and f["descarga_planificada_min"] is not None:
                exceso.setdefault(f["cliente_id"], []).append(f["descarga_real_min"] - f["descarga_planificada_min"])
        ranking = sorted(({"cliente_id": c, "paradas": len(v), "exceso_medio_min": round(sum(v) / len(v), 1)}
                          for c, v in exceso.items()), key=lambda x: -x["exceso_medio_min"])[:top]
        return ResumenEntregas(
            desde=desde, hasta=hasta, paradas=n, por_resultado=por_res,
            pct_entregado=round(100 * por_res.get("ENTREGADO", 0) / n, 1) if n else 0.0,
            pct_dentro_ventana=round(100 * sum(f["dentro_ventana"] for f in comparables) / len(comparables), 1)
            if comparables else None,
            desvio_medio_min=round(sum(desvios) / len(desvios), 1) if desvios else None,
            desvio_p90_min=desvios[min(len(desvios) - 1, int(0.9 * len(desvios)))] if desvios else None,
            clientes_con_mas_exceso_de_descarga=ranking)
