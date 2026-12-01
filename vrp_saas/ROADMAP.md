# Roadmap

| Fase | Estado | Contenido |
|---|---|---|
| 1 | ✅ | CDM Pydantic, pre-procesador de reglas y zonas, motor OR-Tools (CVRP + VRPTW + flota heterogénea), prueba de estrés |
| 1+ | ✅ | Trabajos asíncronos, multi-viaje, pausas de chofer, diagnóstico de descartes, posiciones enteras y alto interno |
| 2 | ✅ | OSRM (matrices por calle, perfiles por vehículo), geometría, mapa Leaflet, GeoJSON |
| 3 | ✅ | Ingesta multi-fuente (CSV, XLSX, ancho fijo, XML, API), mapeo dinámico por empresa, idempotencia, geocodificación con caché, cuarentena, consolidación pre-ruteo |
| 4 | ✅ | PostgreSQL con RLS, API keys y roles, cola distribuida, límites por plan, métricas, Docker, **captura de entregas reales** |
| **5** | 📌 **Pedido explícito del usuario** | **El ruteador aprende de las mejores entregas cómo conviene armar y entregar los viajes** |

---

## 📌 Fase 5: el ruteador aprende de las mejores entregas

> **Requisito del usuario:** "Que el ruteador vaya aprendiendo de las mejores entregas cómo es mejor entregar los viajes."

### Idea

Hoy el motor planifica con parámetros declarados: velocidades, tiempos de descarga por contenedor y ventanas. La realidad de la calle es distinta. Hay clientes que tardan 25 minutos en recibir aunque el catálogo diga 8, avenidas que a las 9 h duplican el tiempo, choferes que conocen un orden mejor y clientes que en la práctica solo reciben de 10 a 12 aunque digan 8 a 14.

La propuesta es cerrar el ciclo **plan → ejecución real → aprendizaje → mejor plan**.

### Qué datos hacen falta: resultados de entrega

Por cada parada ejecutada:
- Hora real de llegada, inicio y fin de descarga.
- Resultado: entregado, parcial, rechazado o ausente, con su motivo.
- Secuencia real que hizo el chofer.
- Traza GPS si existe.
- Incidentes: no había lugar para estacionar, faltaba rampa, el cliente estaba cerrado.

Entra por el mismo patrón de adaptadores de la Fase 3: una app de choferes, la prueba de entrega del WMS o archivos del TMS. Se usa la misma clave externa del remito para unir lo planificado con lo ejecutado.

### Qué se aprende, de lo más simple y explicable a lo más sofisticado

| Nivel | Qué se aprende | Cómo vuelve al motor |
|---|---|---|
| 1. Calibración de parámetros | Tiempo de servicio real por cliente y tipo de contenedor; factor de velocidad real por zona, franja horaria y perfil de vehículo; ventana efectiva real de cada cliente | Se ajustan `tiempo_fijo_arribo_seg`, `tiempo_servicio_por_unidad_seg` y `factor_tiempo`, y se usan matrices por franja horaria. Son estimadores robustos (mediana o percentil 75 según el nivel de servicio buscado) con suficiente historial |
| 2. Riesgo de falla | Probabilidad de rechazo o ausencia por cliente, franja y día | Penalización blanda por visitar a un cliente en una franja riesgosa (`SetCumulVarSoftUpperBound`) y alertas al planificador |
| 3. Preferencias de secuencia | Qué arcos y órdenes eligen los mejores choferes cuando se apartan del plan y les va mejor (llegan a horario, menos km, menos rechazos) | Ajuste de los costos de arco por *inverse optimization*: el costo de cada arco se ajusta hasta que las rutas óptimas del modelo se parezcan a las mejores rutas reales. Se mantiene dentro de OR-Tools, sin reemplazarlo por heurísticas manuales |
| 4. Afinidades | Combinaciones de chofer, zona y cliente con mejor desempeño | Costos por vehículo y zona o preferencias suaves de asignación |

### Qué cuenta como "mejor entrega"

Hace falta un puntaje por viaje y por parada, definido con el negocio y configurable por empresa, por ejemplo:
- Cumplimiento de ventana.
- Entrega completa sin rechazo.
- Desvío entre la hora real y la planificada.
- km y horas reales contra los planificados.
- Incidentes.

El aprendizaje pondera los datos por ese puntaje: aprende de las mejores ejecuciones, no del promedio.

### Salvaguardas

- **Explicable:** cada parámetro aprendido guarda su origen (n.º de entregas, período, puntaje medio) y se muestra en el diagnóstico.
- **Gradual:** se mezcla con el valor declarado según la cantidad de datos (*shrinkage*). Con pocas entregas, el parámetro casi no cambia.
- **Medible:** se compara el valor aprendido contra el declarado en paralelo (A/B o backtesting sobre días pasados) antes de activarlo.
- **Reversible:** activable por empresa, con versión de parámetros y vuelta atrás.
- **Las reglas duras no se aprenden ni se relajan:** cadena de frío, habilitaciones, ventanas municipales y compatibilidad de cargas.

### Dependencias

- **Fase 3:** canal de ingesta reutilizable para los resultados de entrega. ✅
- **Fase 4:** historial persistente por empresa (PostgreSQL) y versionado de configuración. ✅
- **Fase 2:** traza planificada (GeoJSON) para comparar contra el GPS real. ✅

### Lo que ya está listo (Fase 4)

- **Captura:** `POST /api/v1/entregas` guarda cada parada ejecutada (resultado, horarios reales, secuencia, chofer, posición). Es idempotente por fecha y pedido.
- **Comparación contra el plan:** si la entrega trae `trabajo_id`, se calcula el desvío de inicio, si se cumplió la ventana y la descarga real contra la planificada, en la zona horaria de la empresa.
- **Primera señal de calibración:** `GET /api/v1/entregas/resumen` muestra el cumplimiento, los desvíos (media y p90) y los **clientes con más exceso de descarga**, que son los candidatos directos del nivel 1 (tiempos de servicio reales por cliente).

**Siguiente paso:** conectar la app de choferes o el TMS a ese endpoint y acumular historial. Con unas semanas de datos se implementa el nivel 1 (calibración) y se lo mide en paralelo contra los parámetros declarados antes de activarlo.
