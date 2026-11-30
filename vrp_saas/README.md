# Motor de ruteo y consolidación de cargas

CVRP + VRPTW con flota heterogénea, multi-viaje y pausas del chofer, usando **Google OR-Tools** sobre un **Modelo Canónico de Datos (CDM)** multi-tenant.
Se expone con **FastAPI**, de forma síncrona y asíncrona.

## Estructura

```
vrp_saas/
├── app/
│   ├── main.py                      # FastAPI + lifespan (pool de procesos para trabajos)
│   ├── api/v1/
│   │   ├── optimizacion.py          #   POST /optimizar (síncrono) · POST /preprocesar (dry-run)
│   │   └── trabajos.py              #   POST/GET/DELETE /trabajos (asíncrono, 202 + polling/webhook)
│   ├── cdm/                         # Modelo Canónico (Pydantic v2): única entrada del motor
│   │   ├── comunes.py               #   VentanaHoraria (HH:MM, admite >24h), Ubicacion
│   │   ├── catalogo.py              #   TipoContenedor
│   │   ├── flota.py                 #   Deposito, Vehiculo (multi-viaje), Compartimento (alto interno), Chofer, PausaObligatoria
│   │   ├── zonas_reglas.py          #   Zona, ReglaIncompatibilidad
│   │   ├── pedidos.py               #   Pedido, LineaPedido
│   │   ├── solicitud.py             #   SolicitudOptimizacion + ConfiguracionMotor
│   │   └── resultado.py             #   CodigoRechazo, Ruta (viaje), Jornada, Trabajo, ...
│   ├── preprocesamiento/
│   │   ├── consumos.py              #   Pedido → peso, volumen y huella de piso (posiciones enteras, alto interno)
│   │   └── pipeline.py              #   Cuarentena, ventana cliente ∩ municipal, cadena de filtros de elegibilidad
│   ├── cartografia/__init__.py      # ProveedorMatriz (Protocol) + Haversine. En la Fase 2 se suma OSRM
│   ├── solver/
│   │   ├── modelo.py                #   RoutingModel: viajes virtuales, pausas, dimensiones, relajaciones, cascada
│   │   └── motor.py                 #   Orquestación, extracción (rutas y jornadas), diagnóstico de descartes
│   └── trabajos/
│       ├── gestor.py                #   Pool de procesos (spawn), cola propia, webhook firmado
│       └── repositorio.py           #   RepositorioTrabajos (Protocol) + implementación en memoria con TTL
├── tests/                           # 42 tests: reglas, multi-viaje/pausas, estrés E2E, trabajos asíncronos
└── scripts/run_stress_test.py       # Reporte legible (en proceso, --url, --url --asincrono)
```

## Uso

```bash
pip install -r requirements.txt
uvicorn app.main:app                           # docs en http://localhost:8000/docs
python scripts/run_stress_test.py              # motor en proceso
python scripts/run_stress_test.py --url http://localhost:8000 --asincrono
pytest -q
```

Variables de entorno:

| Variable | Uso |
|---|---|
| `VRP_WORKERS` | Procesos de optimización en paralelo. Por defecto, la mitad de los CPU. |
| `VRP_WEBHOOK_SECRETO` | Activa la firma HMAC del webhook. |

### API asíncrona

| Método | Ruta | Respuesta |
|---|---|---|
| `POST` | `/api/v1/trabajos` | Cuerpo `{"solicitud": {...}, "webhook_url": "https://..."}`. Devuelve **202** con `trabajo_id`, `url_estado` y el header `Location`. |
| `GET` | `/api/v1/trabajos/{id}` | Estado: `PENDIENTE` → `EN_PROCESO` → `COMPLETADO`, `ERROR` o `CANCELADO`, más el `resultado` (`?incluir_resultado=false` lo omite). |
| `GET` | `/api/v1/trabajos?estado=` | Trabajos del tenant, sin resultado. |
| `DELETE` | `/api/v1/trabajos/{id}` | 204 si estaba `PENDIENTE`. 409 si ya empezó: OR-Tools no admite interrupción segura. |

Todas las rutas exigen el header **`X-Empresa-Id`**. Un trabajo de otra empresa responde 404, para no revelar que existe.

El webhook recibe un POST liviano con id, estado, resumen y `url_estado`. Si hay secreto configurado, lleva la firma `X-VRP-Firma: sha256=<HMAC>` y se reintenta 3 veces. En producción conviene restringir los hosts de destino (riesgo de SSRF).

El resultado asíncrono tiene exactamente la misma forma que `/optimizar`; hay un test que lo verifica.

## Decisiones de modelado

| Requisito | Implementación |
|---|---|
| Multi-contenedor | Ningún tipo de contenedor llega al solver. Cada pedido se convierte en **Peso**, **Volumen** y **Piso**. El piso se calcula por defecto en **posiciones enteras** por tipo, `ceil(cant / niveles) · sup_base`; `FRACCIONAL` está disponible. Se aplica el factor de seguridad del 85 %. |
| Alto interno | `niveles = min(factor_apilabilidad, alto_interno // alto_contenedor)` por compartimento. La huella de piso pasa a depender del vehículo (`AddDimensionWithVehicleTransitAndCapacity`). Si un contenedor no entra de pie, el pedido sale con `EXCEDE_ALTURA_INTERNA`. |
| Bi-temperatura | Además de las dimensiones globales, `Volumen[r]` y `Piso[r]` por rango térmico cuando hay vehículos multi-compartimento. |
| Multi-viaje | Cada vehículo se replica en `max_viajes` viajes virtuales encadenados: `usado(j+1) ≤ usado(j)` y `salida(j+1) ≥ regreso(j) + recarga`. La duración máxima se mide sobre toda la jornada. El costo fijo se cobra una vez y los viajes siguientes pagan `costo_por_viaje_adicional`. |
| Pausas del chofer | Un `IntervalVar` por pausa, compartido entre todos los viajes del mismo vehículo (`SetBreakIntervalsOfVehicle`). Puede caer en un traslado, en el depósito entre viajes o fuera de la jornada, pero nunca durante una descarga ni oculta en otro viaje. |
| Tags, zonas, rampa, frío | Se filtran antes del solver y se pasan como vehículos permitidos. Ventana efectiva = cliente ∩ municipal. |
| Incompatibilidad | Una dimensión de familia por regla, solo con rangos de intervalo: A=[0,0], B=[1,1], resto=[0,1]. En vehículos no estancos el tránsito es 0, así la familia es constante y A y B se excluyen. En estancos el tránsito es el potencial `val(j) − val(i)` y admite mezcla. Sin huecos de dominio ni restricciones CP, así que los filtros de búsqueda local la ven completa. |
| Tiempo máx. en tránsito | `Tiempo(nodo) − salida(viaje asignado) ≤ máx`, vía `Element` sobre `VehicleVar`. |
| Horarios | Costo ínfimo por regreso tardío (`SetCumulVarSoftUpperBound`), para que la jornada arranque temprano. El span cost minimiza la duración. |
| Resiliencia | `AddDisjunction` con penalización × prioridad. Si la heurística inicial falla, hay una **cascada de estrategias de respaldo** y `estrategia_inicial_usada` indica cuál se usó. Si todo falla, el lote no cae: cada pedido vuelve como `SOLVER_SIN_SOLUCION`. |

### Diagnóstico de descartes

Para cada pedido que el solver descarta (hasta `max_pedidos_diagnosticados`), el motor vuelve a resolver el mismo modelo relajando **una restricción por vez**. Parte en caliente desde la solución vigente y usa descenso greedy, así que cada prueba tarda menos de `tiempo_por_prueba_diagnostico_seg`.

Las pruebas son: capacidad ×2, ventana del cliente (la municipal no se relaja), tiempo máximo en tránsito, incompatibilidad y turno +4 h.

Una restricción se considera **limitante** si al relajarla sola el pedido entra **sin desplazar a ningún pedido ya ruteado**. La respuesta incluye:

```json
{"pedido_id": "FARMA", "codigo": "BLOQUEO_VENTANA_HORARIA",
 "restricciones_limitantes": ["VENTANA_HORARIA", "TIEMPO_MAX_TRANSITO"],
 "sugerencias": ["Se atendería a las 06:59 en V1 (viaje 1), 180 min antes de la apertura de la ventana 10:00-11:00...",
                 "Entraría en V1 (viaje 1) con 52 min de tránsito (máx 30)..."]}
```

### Códigos de rechazo

| Etapa | Códigos |
|---|---|
| Validación (cuarentena por fila) | `PEDIDO_DUPLICADO`, `CONTENEDOR_DESCONOCIDO`, `ZONA_DESCONOCIDA` |
| Pre-procesamiento | Se informa el primer filtro que deja al pedido sin vehículos: `CONFLICTO_VENTANA_ZONA`, `SIN_VEHICULO_HABILITADO_TAGS`, `RESTRICCION_FISICA_ZONA`, `SIN_VEHICULO_CON_RAMPA`, `SIN_COMPARTIMENTO_TERMICO`, `EXCEDE_ALTURA_INTERNA`, `EXCEDE_CAPACIDAD_VEHICULO`, `TIEMPO_TRANSITO_EXCEDIDO`, `VENTANA_INALCANZABLE` |
| Solver | `FLOTA_SATURADA`, `BLOQUEO_VENTANA_HORARIA`, `BLOQUEO_TIEMPO_TRANSITO`, `BLOQUEO_INCOMPATIBILIDAD`, `BLOQUEO_JORNADA`, `CONFLICTO_COMBINATORIO` (ninguna relajación individual alcanza), `SOLVER_SIN_SOLUCION` |

### Compatibilidad con OR-Tools 9.15

- En el binding Python, `SetAllowedVehiclesForIndex` no acepta secuencias Python. Se usa como alternativa `VehicleVar(i).RemoveValues(prohibidos)`, que conserva el −1 para la disjunction.
- Con multi-viaje y costo fijo mayor que el costo de viaje adicional, las heurísticas de inserción en paralelo prefieren "viaje 2 sin viaje 1" y fallan (`ROUTING_FAIL`). La cascada recurre a `PATH_CHEAPEST_ARC`. Hay un test de regresión.
