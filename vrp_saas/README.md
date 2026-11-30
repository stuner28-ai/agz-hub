# Motor de ruteo y consolidación de cargas: Fase 1

CVRP + VRPTW con flota heterogénea, usando **Google OR-Tools** sobre un **Modelo Canónico de Datos (CDM)** multi-tenant.
Se expone con **FastAPI**.

## Estructura

```
vrp_saas/
├── app/
│   ├── main.py                      # FastAPI app + /health
│   ├── api/v1/optimizacion.py       # POST /api/v1/optimizar · POST /api/v1/preprocesar (dry-run)
│   ├── cdm/                         # Modelo Canónico (Pydantic v2): única entrada del motor
│   │   ├── comunes.py               #   VentanaHoraria (HH:MM, admite >24h), Ubicacion
│   │   ├── catalogo.py              #   TipoContenedor (dimensiones, tara, apilabilidad, rampa)
│   │   ├── flota.py                 #   Deposito, Vehiculo, Compartimento (mono/bi-temp), Chofer
│   │   ├── zonas_reglas.py          #   Zona (límites físicos + ventana municipal), ReglaIncompatibilidad
│   │   ├── pedidos.py               #   Pedido, LineaPedido
│   │   ├── solicitud.py             #   SolicitudOptimizacion + ConfiguracionMotor
│   │   └── resultado.py             #   CodigoRechazo, Ruta, Parada, ResultadoOptimizacion
│   ├── preprocesamiento/
│   │   ├── consumos.py              #   Pedido → 3 consumos universales (peso, volumen, huella de piso)
│   │   └── pipeline.py              #   Cuarentena, ventana cliente ∩ municipal, cadena de filtros de elegibilidad
│   ├── cartografia/__init__.py      # ProveedorMatriz (Protocol) + Haversine. En la Fase 2 se suma OSRM
│   └── solver/
│       ├── modelo.py                #   Construcción del RoutingModel (dimensiones, restricciones, disjunctions)
│       └── motor.py                 #   Orquestación, extracción de rutas, diagnóstico de descartes
├── tests/
│   ├── datos/stress_test.json       # Escenario de estrés AMBA (17 pedidos, 5 vehículos, 3 contenedores)
│   ├── test_reglas.py               # Cada regla dura probada aislada, en un caso donde DEBE activarse
│   └── test_stress.py               # E2E vía API + verificación independiente de invariantes
└── scripts/run_stress_test.py       # Reporte legible (en proceso o contra --url)
```

Fases siguientes (no implementadas): `app/cartografia/osrm.py` (F2), `app/ingesta/{adaptadores,mapeo,geocache,consolidacion}` (F3), `app/persistencia/` (F4).

## Uso

```bash
pip install -r requirements.txt
uvicorn app.main:app --reload                 # docs en http://localhost:8000/docs
python scripts/run_stress_test.py             # o: --url http://localhost:8000
pytest -q
```

## Decisiones de modelado

| Requisito | Implementación |
|---|---|
| Multi-contenedor | Ningún tipo de contenedor llega al solver. Cada pedido se convierte en **Peso**, **Volumen** y **Piso** = Σ(sup_base·cant)/niveles. Los no apilables usan 1 nivel. El piso del vehículo se afecta por `factor_seguridad_piso` (0,85). |
| Bi-temperatura | Las dimensiones globales siempre existen. Si hay algún vehículo multi-compartimento, se agregan `Volumen[r]` y `Piso[r]` por rango térmico, con capacidad = la del compartimento (0 si no lo tiene). |
| Tags (skills) | `pedido.tags ∪ zona.tags ⊆ vehiculo.tags ∪ chofer.tags`. Se filtra antes del solver y se pasa como lista de vehículos permitidos. |
| Zonas | PBT, altura y largo se filtran antes del solver. Ventana efectiva = cliente ∩ municipal. La descarga debe **terminar** dentro de la ventana municipal. Si no hay superposición: `CONFLICTO_VENTANA_ZONA` sin entrar al solver. |
| Incompatibilidad | Una dimensión de "familia" por regla, con tránsito 0 y slack 0, así el cumul es constante en la ruta: 0 = sólo A, 1 = mixto (sólo vehículos estancos, si la regla lo permite), 2 = sólo B. Son restricciones de rango que los filtros de búsqueda local ven, sin restricciones par a par O(n²). |
| Tiempo máx. en tránsito | `Tiempo(nodo) − Tiempo(salida del vehículo asignado) ≤ máx`, vía `Element` sobre `VehicleVar`. Los finalizadores retrasan la salida y adelantan el regreso. |
| Resiliencia | `AddDisjunction` con penalización × prioridad. Si el solver falla, el lote no cae: cada pedido vuelve como `SOLVER_SIN_SOLUCION`. |

### Códigos de rechazo

| Etapa | Códigos |
|---|---|
| Validación (cuarentena por fila) | `PEDIDO_DUPLICADO`, `CONTENEDOR_DESCONOCIDO`, `ZONA_DESCONOCIDA` |
| Pre-procesamiento | Ordenados según la cadena de filtros, se informa el primero que deja al pedido sin vehículos: `CONFLICTO_VENTANA_ZONA`, `SIN_VEHICULO_HABILITADO_TAGS`, `RESTRICCION_FISICA_ZONA`, `SIN_VEHICULO_CON_RAMPA`, `SIN_COMPARTIMENTO_TERMICO`, `EXCEDE_CAPACIDAD_VEHICULO`, `TIEMPO_TRANSITO_EXCEDIDO`, `VENTANA_INALCANZABLE` |
| Solver | `FLOTA_SATURADA` (ningún vehículo permitido tiene capacidad remanente, incluida la del compartimento), `CONFLICTO_COMBINATORIO` (hay capacidad, pero la inserción viola ventanas, tránsito, jornada o incompatibilidad), `SOLVER_SIN_SOLUCION` |

Los errores en datos maestros (flota, depósitos, catálogo) devuelven **HTTP 422**. Los errores en pedidos van a cuarentena y el resto del lote se procesa igual.

### Nota de compatibilidad con OR-Tools 9.15

En el binding Python de 9.15, `SetAllowedVehiclesForIndex` no acepta ninguna secuencia de Python (`absl::Span<const int>`). `modelo._restringir_vehiculos` lo intenta primero. Si falla, aplica la restricción equivalente `VehicleVar(i).RemoveValues(prohibidos)` y conserva el valor −1 para que la disjunction siga funcionando.
