from fastapi import FastAPI

from app.api.v1.optimizacion import router as router_v1

app = FastAPI(
    title="Motor de Ruteo y Consolidación de Cargas",
    version="0.1.0",
    description="CVRP + VRPTW + Flota Heterogénea (Google OR-Tools) sobre un Modelo Canónico multi-tenant.",
)
app.include_router(router_v1)


@app.get("/health", tags=["infra"])
def health() -> dict:
    return {"estado": "ok"}
