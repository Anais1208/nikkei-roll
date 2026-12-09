"""Analytics Service: indicadores de ventas para DUENO y ADMIN (solo lectura).

Servicio PRIVADO y SIN base de datos propia. Decisión: no lee la base de orders;
pide agregados a orders por una ruta interna de solo lectura con credencial propia
(`orders-caller-analytics`), de modo que cada base sigue teniendo un único dueño.
Es un servicio pequeño de agregación SQL, no una plataforma de datos masivos.
"""
import hmac
import os
from contextlib import asynccontextmanager

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Query

from common.vault_client import get_secret

ORDERS_URL = os.environ.get("ORDERS_URL", "http://orders-service:8000")
ROLES_PERMITIDOS = {"DUENO", "ADMIN"}
cfg: dict = {}


@asynccontextmanager
async def lifespan(app: FastAPI):
    cfg["gateway_token"] = get_secret("analytics-caller-gateway")["value"]
    cfg["orders_token"] = get_secret("orders-caller-analytics")["value"]
    cfg["http"] = httpx.AsyncClient(timeout=5.0)
    yield
    await cfg["http"].aclose()


app = FastAPI(title="Analytics Service", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


def require_gateway(x_service_token: str = Header(default="")):
    if not hmac.compare_digest(x_service_token, cfg["gateway_token"]):
        raise HTTPException(status_code=403, detail="Llamada no autorizada")


def require_rol(x_user_role: str = Header(default=""), _gw=Depends(require_gateway)):
    if x_user_role not in ROLES_PERMITIDOS:
        raise HTTPException(status_code=403, detail="Recurso disponible solo para dueño y administrador")


async def orders(ruta: str, **params):
    try:
        r = await cfg["http"].get(
            f"{ORDERS_URL}/internal/stats/{ruta}", params=params, headers={"X-Service-Token": cfg["orders_token"]}
        )
    except httpx.HTTPError:
        raise HTTPException(status_code=502, detail="Servicio de pedidos no disponible")
    if r.status_code != 200:
        raise HTTPException(status_code=502, detail="Servicio de pedidos no disponible")
    return r.json()


@app.get("/health")
def health():
    return {"status": "OK", "service": "analytics"}


@app.get("/analytics/ventas-por-dia", dependencies=[Depends(require_rol)])
async def ventas_por_dia(dias: int = Query(30, ge=1, le=365)):
    """Pedidos PAGADOS por día (fecha de Chile): cantidad e ingresos."""
    return {"dias": dias, "ventas": await orders("ventas-por-dia", dias=dias)}


@app.get("/analytics/productos-mas-vendidos", dependencies=[Depends(require_rol)])
async def productos_mas_vendidos(dias: int = Query(30, ge=1, le=365), limite: int = Query(5, ge=1, le=20)):
    """Productos de pedidos PAGADOS, ordenados por unidades vendidas."""
    return {"dias": dias, "productos": await orders("productos", dias=dias, limite=limite)}


@app.get("/analytics/resumen", dependencies=[Depends(require_rol)])
async def resumen(dias: int = Query(30, ge=1, le=365)):
    """Totales por estado, ingresos, ticket promedio y tasa de cancelación."""
    por_estado = {e["estado"]: e for e in await orders("estados", dias=dias)}
    pagados = por_estado.get("PAGADO", {"pedidos": 0, "monto": 0})
    cancelados = por_estado.get("CANCELADO", {"pedidos": 0, "monto": 0})
    pendientes = por_estado.get("PENDIENTE_PAGO", {"pedidos": 0, "monto": 0})
    total_pedidos = pagados["pedidos"] + cancelados["pedidos"] + pendientes["pedidos"]
    return {
        "dias": dias,
        "pedidos_total": total_pedidos,
        "pedidos_pagados": pagados["pedidos"],
        "pedidos_cancelados": cancelados["pedidos"],
        "pedidos_pendientes": pendientes["pedidos"],
        "ingresos": pagados["monto"],
        "ticket_promedio": round(pagados["monto"] / pagados["pedidos"]) if pagados["pedidos"] else 0,
        "tasa_cancelacion": round(cancelados["pedidos"] / total_pedidos, 4) if total_pedidos else 0.0,
    }
