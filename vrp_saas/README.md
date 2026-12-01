# Motor de ruteo y consolidación de cargas

> Hoja de ruta y próximas fases (incluido el **aprendizaje de las mejores entregas**): ver [ROADMAP.md](ROADMAP.md).

CVRP + VRPTW con flota heterogénea, multi-viaje y pausas del chofer, usando **Google OR-Tools** sobre un **Modelo Canónico de Datos (CDM)** multi-tenant.

- La red vial puede venir de **OSRM** (por calle, con un perfil por tipo de vehículo) o de **Haversine** como respaldo.
- Cada plan se puede ver en un **mapa** (Leaflet) o exportar como **GeoJSON**.
- Se expone con **FastAPI**, de forma síncrona y asíncrona.
- Los pedidos pueden llegar por **archivos** (CSV, Excel, ancho fijo, XML), **API/webhooks** o una **bandeja SFTP**. Un mapeo JSON por empresa los convierte al modelo canónico.
- En producción todo se guarda en **PostgreSQL** con aislamiento por empresa (Row-Level Security), **API keys con roles** y una **cola de trabajos distribuida** entre varias instancias.

## Estructura

```
vrp_saas/
├── app/
│   ├── main.py                      # FastAPI + lifespan (pool de procesos para trabajos)
│   ├── api/v1/
│   │   ├── optimizacion.py          #   POST /optimizar · /preprocesar · /mapa (HTML) · /geojson
│   │   └── trabajos.py              #   /trabajos (asíncrono: 202 + polling/webhook) · /{id}/mapa · /{id}/geojson
│   ├── cdm/                         # Modelo Canónico (Pydantic v2): única entrada del motor
│   ├── preprocesamiento/
│   │   ├── consumos.py              #   Pedido → peso, volumen y huella de piso (posiciones enteras, alto interno)
│   │   └── pipeline.py              #   Cuarentena, red vial por perfil, ventanas, cadena de filtros de elegibilidad
│   ├── cartografia/
│   │   ├── base.py                  #   ProveedorMatriz (Protocol), Matrices, INALCANZABLE, ErrorCartografia
│   │   ├── haversine.py             #   Sin red vial: distancia ortodrómica × circuidad
│   │   └── osrm.py                  #   Cliente OSRM: /table por bloques, /route por tramos, caché, reintentos
│   ├── mapa/
│   │   ├── geojson.py               #   Resultado → FeatureCollection (depósitos, viajes, paradas, rechazados)
│   │   └── html.py                  #   Mapa Leaflet autocontenido (seguro ante inyección de scripts)
│   ├── solver/                      # RoutingModel (tránsitos por vehículo) + motor + diagnóstico de descartes
│   ├── trabajos/                    # Gestor (pool de procesos + latido) sobre ColaTrabajos (memoria | PostgreSQL)
│   └── ingesta/                     # Fase 3
│       ├── modelos.py               #   MapeoEmpresa (JSON por fuente), ResultadoIngesta, motivos de cuarentena
│       ├── lectores.py              #   Adaptadores CSV / XLSX / ancho fijo / XML (defusedxml) / JSON → registro plano
│       ├── transformador.py         #   Aplica el mapeo: tipos, tablas de valores, plantillas; agrupa filas por remito
│       ├── geocodificacion.py       #   Nominatim-compatible + caché SQLite (negativa y correcciones por empresa)
│       ├── registro.py              #   Idempotencia por clave externa + remitos aceptados por día
│       ├── consolidacion.py         #   Varios remitos → un nodo del solver
│       ├── pipeline.py              #   Orquestación del lote (nunca frena por una fila)
│       ├── configuracion.py         #   operacion.json + mapeos por empresa en disco
│       └── bandeja.py               #   Carpeta de entrada para SFTP (entrada → procesados | errores)
├── ejemplos/                        # Configuración demo + archivos en 4 formatos (generar_ejemplos.py)
├── infra/osrm/                      # docker-compose (un OSRM por perfil) + preparar.sh (extracto OSM → grafos MLD)
│   ├── persistencia/                # Fase 4: esquema (SQLAlchemy Core), BaseDatos (RLS por transacción), repositorios
│   ├── seguridad.py                 #   API keys, roles, links firmados
│   ├── infra.py                     #   Composición según entorno (local | base de datos) + límites del plan
│   └── observabilidad.py            #   Métricas Prometheus
├── migraciones/                     # Alembic (0001: esquema + Row-Level Security + permisos del rol de la app)
├── Dockerfile · docker-compose.yml  # API + PostgreSQL + migración
├── tests/                           # 125 tests: OSRM y Nominatim simulados; PostgreSQL real para la Fase 4
└── scripts/                         # run_stress_test.py · demo_ingesta.py · procesar_bandeja.py · admin.py
```

## Uso

```bash
pip install -r requirements.txt
uvicorn app.main:app                                    # docs en http://localhost:8000/docs
python scripts/run_stress_test.py --mapa plan.html      # abrir plan.html en el navegador
pytest -q
```

Con OSRM, ver `infra/osrm/`:

```bash
cd infra/osrm && ./preparar.sh && docker compose up -d
export VRP_OSRM_URL=http://localhost:5000 VRP_OSRM_URL_CAMION=http://localhost:5001 VRP_OSRM_MAX_TABLA=500
```

### Variables de entorno (servidor)

| Variable | Uso |
|---|---|
| `VRP_OSRM_URL` | OSRM por defecto. Si no está definida, `AUTO` usa Haversine. |
| `VRP_OSRM_URL_<PERFIL>` | OSRM para un perfil puntual. Por ejemplo, `VRP_OSRM_URL_CAMION` atiende a los vehículos con `perfil_ruteo: "camion"`. |
| `VRP_OSRM_MAX_TABLA` | Tamaño de bloque de `/table`. Tiene que coincidir con `--max-table-size` del servidor. Por defecto 100. |
| `VRP_OSRM_TIMEOUT_SEG` | Timeout por consulta. Por defecto 30. |
| `VRP_MAPA_TILES_URL`, `VRP_MAPA_TILES_ATRIBUCION` | Servidor de tiles del mapa. Por defecto, OpenStreetMap. |
| `VRP_WORKERS` | Procesos de optimización asíncrona. |
| `VRP_WEBHOOK_SECRETO` | Activa la firma HMAC del webhook. |

Las URLs de OSRM y de los tiles **solo se configuran en el servidor**. La solicitud elige el proveedor y el perfil, nunca una URL, para que un cliente no pueda hacer que el servidor llame a direcciones arbitrarias (SSRF).

### Endpoints

| Método | Ruta | Descripción |
|---|---|---|
| `POST` | `/api/v1/optimizar` | Optimización síncrona. Devuelve un `ResultadoOptimizacion`. |
| `POST` | `/api/v1/preprocesar` | Dry-run: elegibilidad y rechazos, sin ejecutar el solver. |
| `POST` | `/api/v1/mapa` · `/api/v1/geojson` | Optimiza con trazado por calle y devuelve el mapa HTML o el GeoJSON. |
| `POST` | `/api/v1/trabajos` | Optimización asíncrona: responde **202** con `trabajo_id` y `url_estado`. |
| `GET` | `/api/v1/trabajos/{id}` | Estado y resultado del trabajo. |
| `GET` | `/api/v1/trabajos/{id}/mapa?empresa_id=` · `/geojson` | Mapa o GeoJSON de un trabajo completado. Responde 409 si todavía no terminó. |
| `DELETE` | `/api/v1/trabajos/{id}` | Cancela un trabajo `PENDIENTE`. |

Los endpoints de trabajos exigen el header `X-Empresa-Id`. El mapa también acepta `?empresa_id=`, porque un link abierto en el navegador no puede enviar headers; en la Fase 4 eso se reemplaza por un token firmado.

## Producción multi-tenant (Fase 4)

```bash
# Desarrollo local (sin base): igual que antes, autenticación por X-Empresa-Id
uvicorn app.main:app

# Producción
export VRP_DB_URL=postgresql+psycopg://vrp_app:CLAVE@db/vrp VRP_SECRETO_ENLACES=...
alembic -x url=postgresql+psycopg://DUEÑO:CLAVE@db/vrp upgrade head     # como dueño de las tablas
python scripts/admin.py crear-empresa ACME "ACME SA"                     # imprime la API key admin (una sola vez)
python scripts/admin.py importar-config ACME --desde ejemplos/config     # opcional: config en archivos → base
uvicorn app.main:app                                                     # o:  docker compose up -d
```

| Tema | Implementación |
|---|---|
| Persistencia | Con `VRP_DB_URL` definida, la configuración, los remitos, los lotes de ingesta, la geocodificación, los trabajos y las entregas se guardan en PostgreSQL. Los repositorios implementan las mismas interfaces que el modo local. Las migraciones usan **Alembic**, y un test verifica que la base migrada coincide con el esquema del código. |
| Aislamiento multi-tenant | Doble barrera: cada consulta filtra por empresa **y** PostgreSQL aplica **Row-Level Security** (`FORCE`), con la empresa fijada por transacción. Si un repositorio olvida el filtro, la base igual aísla, y sin empresa fijada no devuelve nada. La API se conecta con un rol sin superusuario ni `BYPASSRLS` (`infra/postgres/init.sql`). |
| Autenticación | `Authorization: Bearer vrp_<prefijo>_<secreto>`. La empresa sale de la clave, no de un header elegible por el cliente. Solo se guarda el hash sha256 y la clave se muestra una vez. Hay revocación (inmediata en la instancia, hasta 60 s en las demás) y registro de último uso. Roles: `lectura` < `operador` < `admin`. Sin base de datos, el modo es `cabecera_dev`. |
| Links del mapa | `POST /trabajos/{id}/enlace-mapa` devuelve una URL con token HMAC y vencimiento, para abrir o compartir el mapa sin credenciales. Reemplaza al `?empresa_id=`, que queda solo para desarrollo. |
| Cola distribuida | Los trabajos viven en la base. Cada instancia reclama trabajos cuando tiene un worker libre, con `FOR UPDATE SKIP LOCKED` y un *advisory lock* que vuelve estricto el tope de **trabajos simultáneos por empresa**. Un latido renueva los *leases*. Si una instancia muere, otra retoma sus trabajos (hasta 2 intentos), y el resultado de una instancia que perdió el lease se descarta. |
| Límites del plan | Por empresa: trabajos simultáneos, pedidos por solicitud y tiempo de cómputo. El endpoint síncrono tiene un tope (`VRP_SINCRONO_MAX_PEDIDOS`, por defecto 300) y por encima responde 413 indicando usar `/trabajos`. Una empresa inactiva no autentica. |
| Configuración versionada | `GET/PUT /api/v1/config/operacion` y `/config/mapeos/{id}` (rol admin). Cada cambio crea una versión nueva y se valida antes de guardar. |
| Entregas reales (**base de la Fase 5**) | `POST /api/v1/entregas` registra lo que pasó en cada parada. Con `trabajo_id` se calcula el desvío contra el plan, si se cumplió la ventana y la descarga real contra la planificada, en la zona horaria de la empresa. `GET /entregas/resumen` muestra el cumplimiento, los desvíos y los **clientes con más exceso de descarga**. |
| Operación | `/health` (liveness), `/health/listo` (readiness con ping a la base), `/metrics` (Prometheus: trabajos por estado, duración, recuperados, ingesta, rechazos por código) y `X-Request-ID` con log de acceso. Dockerfile con usuario no root y docker-compose de referencia (`db` + `migrar` + `api`). |

Variables de entorno de la Fase 4:

| Variable | Uso |
|---|---|
| `VRP_DB_URL` | Base de datos. Si no está definida, se usa el modo local. |
| `VRP_AUTH` | `api_key` (por defecto con base) o `cabecera_dev`. |
| `VRP_SECRETO_ENLACES` | Firma de los links del mapa. Tiene que ser el mismo en todas las instancias. |
| `VRP_DB_POOL` | Tamaño del pool de conexiones. |
| `VRP_COLA_SONDEO_SEG` | Intervalo de sondeo de la cola. |
| `VRP_SINCRONO_MAX_PEDIDOS` | Tope de pedidos del endpoint síncrono. |

Con varios procesos uvicorn (`--workers`), Prometheus necesita `PROMETHEUS_MULTIPROC_DIR`.

## Ingesta multi-fuente (Fase 3)

```bash
python scripts/demo_ingesta.py --mapa plan.html     # 4 archivos de ejemplo → cuarentena, consolidación, plan, mapa
```

```
archivo / API ─▶ lector (adaptador) ─▶ registro plano ─▶ mapeo JSON ─▶ remito canónico ─▶ idempotencia
                                                                                              │
          solver ◀── consolidación ◀── remitos del día ◀── registro ◀── validación CDM ◀── geocodificación
```

| Requisito | Implementación |
|---|---|
| Adaptadores | `lectores.py` convierte cualquier formato en filas planas. El resto del pipeline no sabe de dónde vino el dato. XML y JSON anidados se despliegan en una fila por línea, con la cabecera repetida. |
| Canales | `POST /ingesta/archivo` (multipart), `POST /ingesta/registros` (API y webhooks) y la bandeja SFTP: `entrada/{empresa}/{mapeo}/…` pasa a `procesados/` o a `errores/` con el resultado al lado. Solo se toman archivos estables, sin `.part` ni `.tmp`. |
| Mapeo dinámico | Un JSON por fuente y empresa: columna, plantilla o constante; tipos (entero, decimal con coma, hora en `0730`, `7:30` o celda de Excel, lista, booleano); tablas de traducción estrictas; valores por defecto. Agregar una fuente es escribir un JSON, sin código. |
| Cuarentena | Cada problema queda con fila, clave, motivo y registro crudo. Un remito con una fila mala va entero a cuarentena, porque rutear un remito incompleto es peor que no rutearlo. **El resto del lote sigue.** Corregido y reenviado, entra. |
| Idempotencia | Clave = (empresa, fecha de operación, clave externa) + huella del contenido. Un reenvío idéntico se omite. Una versión distinta sigue la política del mapeo: `IGNORAR`, `REEMPLAZAR` o `CUARENTENA`. |
| Geocodificación | Orden: corrección manual de la empresa, caché global, proveedor. Caché negativa de 7 días. Límite de 1 consulta por segundo (política de Nominatim) y User-Agent genérico. Si el proveedor cae, no se insiste fila por fila. |
| Consolidación | Mismo cliente, punto, ventana, rango térmico, clase de carga y zona forman **un nodo**, con un solo tiempo fijo de arribo. Funciona dentro del lote y entre lotes del mismo día. Cada parada del plan conserva `remitos_origen`. |
| Seguridad | XML con `defusedxml` (sin XXE ni bombas de entidades). IDs validados contra path traversal. Límite de tamaño (`VRP_INGESTA_MAX_MB`). Los mapeos inline solo valen para la empresa del header. |

Variables de entorno de la Fase 3:

| Variable | Uso |
|---|---|
| `VRP_CONFIG_DIR` | Configuración por empresa. Por defecto `./config`. |
| `VRP_DATOS_DIR` | Cachés y registro SQLite. Por defecto `./datos`. |
| `VRP_GEOCODER_URL` | Geocodificador compatible con Nominatim. Si no está definida, los remitos sin coordenadas van a cuarentena. |
| `VRP_GEOCODER_INTERVALO_SEG` | Intervalo mínimo entre consultas al geocodificador. Por defecto 1. |
| `VRP_BANDEJA_DIR`, `VRP_BANDEJA_INTERVALO_SEG` | Activan la bandeja SFTP dentro de la API. También existe `scripts/procesar_bandeja.py`. |
| `VRP_INGESTA_MAX_MB` | Tamaño máximo de archivo. Por defecto 20. |

Para optimizar el día sin armar el JSON a mano: `POST /api/v1/ingesta/optimizar?fecha=` toma todos los remitos aceptados de esa fecha, los consolida y les suma la `operacion.json` de la empresa (flota, catálogo, zonas y reglas). Devuelve un trabajo asíncrono (202).

## Cartografía (Fase 2)

| Tema | Implementación |
|---|---|
| Proveedor | `proveedor_cartografico`: `AUTO` (OSRM si está configurado, si no Haversine), `HAVERSINE` u `OSRM`. Cada resultado informa la fuente efectiva por perfil y las advertencias en `cartografia`. |
| Perfiles por vehículo | `perfil_ruteo` elige el servidor OSRM: una matriz por perfil. `factor_tiempo` escala los tiempos del vehículo; por ejemplo, 1,15 para un semi. El solver usa tránsitos y costos por vehículo (`AddDimensionWithVehicleTransits`), con callbacks compartidos entre vehículos con el mismo perfil y factor. |
| Matrices grandes | OSRM rechaza `sources × destinations > max_table_size²` con `TooBig`. El cliente pide bloques de `max_tabla × max_tabla` en paralelo y los ensambla; un test verifica que el resultado es idéntico a la consulta única. |
| Fallos | Hay reintentos con backoff ante red caída o HTTP 5xx; los errores lógicos de OSRM no se reintentan. `ante_falla_cartografia` decide qué pasa si falla: `RESPALDO_HAVERSINE` sigue y lo advierte; `ERROR` no rutea y devuelve los pedidos con `CARTOGRAFIA_NO_DISPONIBLE`. |
| Calidad de geocodificación | Si OSRM encastra un pedido a más de `max_distancia_snap_m` de una calle, se rechaza con `UBICACION_FUERA_DE_RED` (por ejemplo, coordenadas en el río). Para un depósito, solo se advierte. |
| Sin ruta vial | Un par sin camino (`null` en OSRM) se marca como inalcanzable. Si un pedido no tiene camino desde el depósito para ningún vehículo elegible, sale con `SIN_RUTA_VIAL`. |
| Geometría | Con `incluir_geometria`, se pide `/route` por viaje (en tramos de hasta 500 puntos, sin duplicar las uniones). Si falla, se usa línea recta y se agrega una advertencia. Con Haversine, siempre es línea recta. |
| Caché | Una instancia OSRM por proceso con caché LRU por perfil y conjunto de puntos. Las pruebas de diagnóstico reutilizan las matrices ya calculadas. |

### Mapa

- Panel con KPIs, advertencias cartográficas y vehículos que se pueden mostrar u ocultar, con su jornada y pausas.
- Lista de rechazados: al hacer clic, el mapa se centra en el pedido y muestra su código y sugerencias.
- Un color por vehículo. Los viajes 2 en adelante se dibujan punteados y sus paradas se numeran `viaje.parada`.
- Los datos del cliente se incrustan como JSON escapado y el DOM se arma con `textContent`. Un test verifica que un ID con `</script><script>…` no se ejecuta.
- Si Leaflet no carga (sin acceso a cdnjs), el panel sigue mostrando todos los datos.

## Optimización (Fase 1 y mejoras)

| Requisito | Implementación |
|---|---|
| Multi-contenedor | Peso, volumen y piso universales. Piso en posiciones enteras por tipo, con factor de seguridad del 85 % y límite de niveles según el alto interno del compartimento. |
| Bi-temperatura | `Volumen[r]` y `Piso[r]` por rango térmico. |
| Multi-viaje | Viajes virtuales encadenados con recarga. Costo fijo único por jornada; la duración máxima se mide sobre toda la jornada. |
| Pausas del chofer | Un `IntervalVar` compartido entre todos los viajes del vehículo (`SetBreakIntervalsOfVehicle`). |
| Tags, zonas, rampa, frío | Se filtran antes del solver. Ventana efectiva = cliente ∩ municipal. |
| Incompatibilidad | Una dimensión de familia por regla, solo con rangos de intervalo: tránsito 0 en vehículos no estancos y tránsito "potencial" en estancos. |
| Tiempo máx. en tránsito | `Tiempo(nodo) − salida(viaje) ≤ máx` (`Element` sobre `VehicleVar`). |
| Resiliencia | `AddDisjunction` con penalización. Cascada de estrategias iniciales de respaldo. Ningún fallo tira el lote. |
| Diagnóstico | Relaja una restricción por vez sobre la solución vigente y devuelve `restricciones_limitantes` con `sugerencias` cuantificadas. |

### Códigos de rechazo

| Etapa | Códigos |
|---|---|
| Ingesta (cuarentena) | `FORMATO_ARCHIVO_INVALIDO`, `CAMPO_REQUERIDO_FALTANTE`, `VALOR_INVALIDO`, `VALOR_NO_MAPEADO`, `ATRIBUTOS_INCONSISTENTES`, `VALIDACION_CDM`, `SIN_COORDENADAS`, `GEOCODIFICACION_FALLIDA`, `CONFLICTO_VERSION` |
| Validación | `PEDIDO_DUPLICADO`, `CONTENEDOR_DESCONOCIDO`, `ZONA_DESCONOCIDA`, `UBICACION_FUERA_DE_RED` |
| Pre-procesamiento | `CONFLICTO_VENTANA_ZONA`, `SIN_VEHICULO_HABILITADO_TAGS`, `RESTRICCION_FISICA_ZONA`, `SIN_VEHICULO_CON_RAMPA`, `SIN_COMPARTIMENTO_TERMICO`, `EXCEDE_ALTURA_INTERNA`, `EXCEDE_CAPACIDAD_VEHICULO`, `SIN_RUTA_VIAL`, `TIEMPO_TRANSITO_EXCEDIDO`, `VENTANA_INALCANZABLE`, `CARTOGRAFIA_NO_DISPONIBLE` |
| Solver | `FLOTA_SATURADA`, `BLOQUEO_VENTANA_HORARIA`, `BLOQUEO_TIEMPO_TRANSITO`, `BLOQUEO_INCOMPATIBILIDAD`, `BLOQUEO_JORNADA`, `CONFLICTO_COMBINATORIO`, `SOLVER_SIN_SOLUCION` |

### Estado de verificación

- El cliente OSRM está probado contra `tests/osrm_simulado.py`, que reproduce la API v1: formato de coordenadas, `sources`/`destinations`, `TooBig`, `null`, distancia de encastre, `/route` GeoJSON y fallos 503. Esto **no reemplaza** una prueba contra un OSRM real con datos de OpenStreetMap, que queda pendiente porque el entorno de desarrollo no tenía acceso a internet.
- `infra/osrm/` no se ejecutó en ese entorno (sin acceso a los registros de imágenes ni a Geofabrik).
- El geocodificador está probado contra un Nominatim simulado (`tests/nominatim_simulado.py`), sin consultas reales.
- Los tests de la Fase 4 corren contra **PostgreSQL 16 real** (`VRP_TEST_PG_ADMIN_URL`; si no hay servidor, se saltean con aviso). El `Dockerfile` y el `docker-compose.yml` **no se construyeron** en ese entorno (sin acceso al registro de imágenes); el script de rol y la migración sí se probaron contra PostgreSQL.
- El layout de ancho fijo de `ejemplos/` es **de ejemplo**: no reproduce el formato real de InfoLog. Para conectar un sistema real hay que declarar su layout en un mapeo.
- OR-Tools 9.15: `SetAllowedVehiclesForIndex` tiene una alternativa por incompatibilidad del binding Python, y la cascada de estrategias cubre el `ROUTING_FAIL` de las inserciones en paralelo con multi-viaje.
