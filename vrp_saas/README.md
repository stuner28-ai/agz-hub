# Motor de ruteo y consolidación de cargas

CVRP + VRPTW con flota heterogénea, multi-viaje y pausas del chofer, usando **Google OR-Tools** sobre un **Modelo Canónico de Datos (CDM)** multi-tenant.

- La red vial puede venir de **OSRM** (por calle, con un perfil por tipo de vehículo) o de **Haversine** como respaldo.
- Cada plan se puede ver en un **mapa** (Leaflet) o exportar como **GeoJSON**.
- Se expone con **FastAPI**, de forma síncrona y asíncrona.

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
│   └── trabajos/                    # Pool de procesos, cola cancelable, webhook firmado, repositorio con TTL
├── infra/osrm/                      # docker-compose (un OSRM por perfil) + preparar.sh (extracto OSM → grafos MLD)
├── tests/                           # 66 tests, incluido un OSRM simulado (tests/osrm_simulado.py)
└── scripts/run_stress_test.py       # Reporte legible; --mapa plan.html --geojson plan.geojson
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
| Validación | `PEDIDO_DUPLICADO`, `CONTENEDOR_DESCONOCIDO`, `ZONA_DESCONOCIDA`, `UBICACION_FUERA_DE_RED` |
| Pre-procesamiento | `CONFLICTO_VENTANA_ZONA`, `SIN_VEHICULO_HABILITADO_TAGS`, `RESTRICCION_FISICA_ZONA`, `SIN_VEHICULO_CON_RAMPA`, `SIN_COMPARTIMENTO_TERMICO`, `EXCEDE_ALTURA_INTERNA`, `EXCEDE_CAPACIDAD_VEHICULO`, `SIN_RUTA_VIAL`, `TIEMPO_TRANSITO_EXCEDIDO`, `VENTANA_INALCANZABLE`, `CARTOGRAFIA_NO_DISPONIBLE` |
| Solver | `FLOTA_SATURADA`, `BLOQUEO_VENTANA_HORARIA`, `BLOQUEO_TIEMPO_TRANSITO`, `BLOQUEO_INCOMPATIBILIDAD`, `BLOQUEO_JORNADA`, `CONFLICTO_COMBINATORIO`, `SOLVER_SIN_SOLUCION` |

### Estado de verificación

- El cliente OSRM está probado contra `tests/osrm_simulado.py`, que reproduce la API v1: formato de coordenadas, `sources`/`destinations`, `TooBig`, `null`, distancia de encastre, `/route` GeoJSON y fallos 503. Esto **no reemplaza** una prueba contra un OSRM real con datos de OpenStreetMap, que queda pendiente porque el entorno de desarrollo no tenía acceso a internet.
- `infra/osrm/` no se ejecutó en ese entorno (sin acceso a los registros de imágenes ni a Geofabrik).
- OR-Tools 9.15: `SetAllowedVehiclesForIndex` tiene una alternativa por incompatibilidad del binding Python, y la cascada de estrategias cubre el `ROUTING_FAIL` de las inserciones en paralelo con multi-viaje.
