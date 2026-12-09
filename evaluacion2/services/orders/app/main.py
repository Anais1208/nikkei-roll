"""Orders Service: pedidos del cliente.

Servicio PRIVADO. Reglas clave:
- El precio y el nombre SIEMPRE vienen de inventory (el cliente no puede fijarlos).
- El stock se reserva al crear el pedido; cancelar lo libera.
- Un pedido pasa a PAGADO SOLO por orden del servicio de pagos (credencial propia),
  nunca por el cliente.
- Cada consulta se limita al dueño del pedido (pedido ajeno -> 404).
"""
import hmac
import os
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from common.db import connect
from common.vault_client import get_secret

INVENTORY_URL = os.environ.get("INVENTORY_URL", "http://inventory-service:8000")
cfg: dict = {}


def db_connection():
    return connect("orders_db", "orders_svc", cfg["db_password"])


def get_db():
    conn = db_connection()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


@asynccontextmanager
async def lifespan(app: FastAPI):
    cfg["db_password"] = get_secret("db-orders")["password"]
    cfg["caller_gateway"] = get_secret("orders-caller-gateway")["value"]
    cfg["caller_payments"] = get_secret("orders-caller-payments")["value"]
    cfg["inventory_token"] = get_secret("inventory-caller-orders")["value"]
    cfg["caller_graphql"] = get_secret("orders-caller-graphql")["value"]
    cfg["caller_analytics"] = get_secret("orders-caller-analytics")["value"]
    sql = (Path(__file__).parent / "schema.sql").read_text(encoding="utf-8")
    with db_connection() as conn:
        conn.execute(sql)
    yield


app = FastAPI(title="Orders Service", lifespan=lifespan)


def require_gateway(x_service_token: str = Header(default="")):
    if not hmac.compare_digest(x_service_token, cfg["caller_gateway"]):
        raise HTTPException(status_code=403, detail="Llamada no autorizada")


def require_payments(x_service_token: str = Header(default="")):
    if not hmac.compare_digest(x_service_token, cfg["caller_payments"]):
        raise HTTPException(status_code=403, detail="Llamada no autorizada")


def require_analytics(x_service_token: str = Header(default="")):
    """Solo lectura de agregados: el servicio de analítica no ve pedidos individuales."""
    if not hmac.compare_digest(x_service_token, cfg["caller_analytics"]):
        raise HTTPException(status_code=403, detail="Llamada no autorizada")


def require_graphql_or_gateway(x_service_token: str = Header(default="")):
    """Solo para LECTURAS: el GraphQL Gateway puede consultar, nunca escribir."""
    ok_gw = hmac.compare_digest(x_service_token, cfg["caller_gateway"])
    ok_gql = hmac.compare_digest(x_service_token, cfg["caller_graphql"])
    if not (ok_gw or ok_gql):
        raise HTTPException(status_code=403, detail="Llamada no autorizada")


def _identidad(x_user_id: str, x_user_role: str) -> uuid.UUID:
    if x_user_role != "CLIENTE":
        raise HTTPException(status_code=403, detail="Recurso disponible solo para clientes")
    try:
        return uuid.UUID(x_user_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Identidad inválida")


def current_user(
    x_user_id: str = Header(default=""),
    x_user_role: str = Header(default=""),
    _gw=Depends(require_gateway),
) -> uuid.UUID:
    return _identidad(x_user_id, x_user_role)


def current_user_read(
    x_user_id: str = Header(default=""),
    x_user_role: str = Header(default=""),
    _gw=Depends(require_graphql_or_gateway),
) -> uuid.UUID:
    return _identidad(x_user_id, x_user_role)


class ItemIn(BaseModel):
    model_config = ConfigDict(extra="forbid")  # un "precio" enviado por el cliente => 422
    product_id: str = Field(pattern=r"^P-\d{3,6}$")
    cantidad: int = Field(ge=1, le=50)


class DireccionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    calle: str = Field(min_length=1, max_length=150)
    numero: Optional[str] = Field(default=None, max_length=20)
    comuna: str = Field(min_length=1, max_length=100)
    referencia: Optional[str] = Field(default=None, max_length=200)


class OrderIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[ItemIn] = Field(min_length=1, max_length=20)
    direccion: DireccionIn


class PaidIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    monto: int = Field(gt=0)


def inventory_call(path: str, items: list):
    try:
        return httpx.post(
            INVENTORY_URL + path,
            json={"items": items},
            headers={"X-Service-Token": cfg["inventory_token"]},
            timeout=5.0,
        )
    except httpx.HTTPError:
        raise HTTPException(status_code=502, detail="Inventario no disponible, intenta nuevamente")


def lineas(items) -> list:
    return [{"product_id": i["product_id"], "cantidad": i["cantidad"]} for i in items]


def build_dtos(conn, ordenes: list) -> list:
    """Pedido en formato de salida (sin user_id ni datos internos)."""
    if not ordenes:
        return []
    ids = [o["id"] for o in ordenes]
    por_pedido: dict = {i: [] for i in ids}
    for it in conn.execute(
        "SELECT order_id, product_id, nombre, precio_unit, cantidad FROM order_items "
        "WHERE order_id = ANY(%s) ORDER BY id",
        (ids,),
    ).fetchall():
        por_pedido[it["order_id"]].append(
            {
                "product_id": it["product_id"],
                "nombre": it["nombre"],
                "precio_unit": it["precio_unit"],
                "cantidad": it["cantidad"],
                "subtotal": it["precio_unit"] * it["cantidad"],
            }
        )
    return [
        {
            "id": o["id"],
            "estado": o["estado"],
            "total": o["total"],
            "direccion": {
                "calle": o["dir_calle"],
                "numero": o["dir_numero"],
                "comuna": o["dir_comuna"],
                "referencia": o["dir_referencia"],
            },
            "items": por_pedido[o["id"]],
            "creado_en": o["creado_en"],
        }
        for o in ordenes
    ]


@app.get("/health")
def health():
    return {"status": "OK", "service": "orders"}


@app.post("/orders", status_code=201)
def create_order(body: OrderIn, user_id=Depends(current_user), conn=Depends(get_db)):
    r = inventory_call("/internal/stock/reserve", [i.model_dump() for i in body.items])
    if r.status_code in (404, 409):
        raise HTTPException(status_code=r.status_code, detail=r.json().get("detail", "Producto no disponible"))
    if r.status_code != 200:
        raise HTTPException(status_code=502, detail="Inventario no disponible, intenta nuevamente")
    reservados = r.json()["items"]
    total = sum(i["precio_unit"] * i["cantidad"] for i in reservados)
    d = body.direccion
    try:
        order_id = conn.execute(
            "INSERT INTO orders (user_id, total, dir_calle, dir_numero, dir_comuna, dir_referencia) "
            "VALUES (%s, %s, %s, %s, %s, %s) RETURNING id",
            (user_id, total, d.calle, d.numero, d.comuna, d.referencia),
        ).fetchone()["id"]
        for i in reservados:
            conn.execute(
                "INSERT INTO order_items (order_id, product_id, nombre, precio_unit, cantidad) "
                "VALUES (%s, %s, %s, %s, %s)",
                (order_id, i["product_id"], i["nombre"], i["precio_unit"], i["cantidad"]),
            )
        conn.commit()
    except Exception:
        # Compensación: si no se pudo guardar el pedido, se devuelve el stock reservado.
        conn.rollback()
        inventory_call("/internal/stock/release", lineas(reservados))
        raise
    orden = conn.execute("SELECT * FROM orders WHERE id = %s", (order_id,)).fetchone()
    return build_dtos(conn, [orden])[0]


@app.get("/orders")
def list_orders(user_id=Depends(current_user_read), conn=Depends(get_db)):
    ordenes = conn.execute(
        "SELECT * FROM orders WHERE user_id = %s ORDER BY id DESC LIMIT 50", (user_id,)
    ).fetchall()
    return build_dtos(conn, ordenes)


@app.get("/orders/{order_id}")
def get_order(order_id: int, user_id=Depends(current_user_read), conn=Depends(get_db)):
    orden = conn.execute(
        "SELECT * FROM orders WHERE id = %s AND user_id = %s", (order_id, user_id)
    ).fetchone()
    if not orden:
        raise HTTPException(status_code=404, detail="Pedido no encontrado")
    return build_dtos(conn, [orden])[0]


@app.post("/orders/{order_id}/cancel")
def cancel_order(order_id: int, user_id=Depends(current_user), conn=Depends(get_db)):
    orden = conn.execute(
        "SELECT * FROM orders WHERE id = %s AND user_id = %s FOR UPDATE", (order_id, user_id)
    ).fetchone()
    if not orden:
        raise HTTPException(status_code=404, detail="Pedido no encontrado")
    if orden["estado"] != "PENDIENTE_PAGO":
        raise HTTPException(status_code=409, detail="Solo se puede cancelar un pedido pendiente de pago")
    items = conn.execute(
        "SELECT product_id, cantidad FROM order_items WHERE order_id = %s", (order_id,)
    ).fetchall()
    r = inventory_call("/internal/stock/release", lineas(items))
    if r.status_code != 200:
        raise HTTPException(status_code=502, detail="No fue posible liberar el stock, intenta nuevamente")
    orden = conn.execute(
        "UPDATE orders SET estado = 'CANCELADO', actualizado_en = now() WHERE id = %s RETURNING *",
        (order_id,),
    ).fetchone()
    return build_dtos(conn, [orden])[0]


# ---- Internas: solo las llama el servicio de pagos ----
@app.get("/internal/orders/{order_id}", dependencies=[Depends(require_payments)])
def internal_get(order_id: int, conn=Depends(get_db)):
    o = conn.execute(
        "SELECT id, user_id, estado, total FROM orders WHERE id = %s", (order_id,)
    ).fetchone()
    if not o:
        raise HTTPException(status_code=404, detail="Pedido no encontrado")
    return {"id": o["id"], "user_id": str(o["user_id"]), "estado": o["estado"], "total": o["total"]}


@app.post("/internal/orders/{order_id}/paid", dependencies=[Depends(require_payments)])
def internal_paid(order_id: int, body: PaidIn, conn=Depends(get_db)):
    o = conn.execute("SELECT estado, total FROM orders WHERE id = %s FOR UPDATE", (order_id,)).fetchone()
    if not o:
        raise HTTPException(status_code=404, detail="Pedido no encontrado")
    if body.monto != o["total"]:
        raise HTTPException(status_code=422, detail="El monto no coincide con el total del pedido")
    if o["estado"] == "PAGADO":
        return {"estado": "PAGADO"}  # idempotente
    if o["estado"] != "PENDIENTE_PAGO":
        raise HTTPException(status_code=409, detail="El pedido no admite pago")
    conn.execute("UPDATE orders SET estado = 'PAGADO', actualizado_en = now() WHERE id = %s", (order_id,))
    return {"estado": "PAGADO"}


# ---- Internas de solo lectura: agregados para el servicio de analítica ----
FECHA_CL = "(creado_en AT TIME ZONE 'America/Santiago')::date"


@app.get("/internal/stats/ventas-por-dia", dependencies=[Depends(require_analytics)])
def stats_ventas_por_dia(dias: int = Query(30, ge=1, le=365), conn=Depends(get_db)):
    filas = conn.execute(
        f"SELECT {FECHA_CL} AS fecha, COUNT(*) AS pedidos, COALESCE(SUM(total), 0) AS monto "
        "FROM orders WHERE estado = 'PAGADO' AND creado_en >= now() - make_interval(days => %s) "
        "GROUP BY 1 ORDER BY 1",
        (dias,),
    ).fetchall()
    return [{"fecha": str(f["fecha"]), "pedidos": f["pedidos"], "monto": int(f["monto"])} for f in filas]


@app.get("/internal/stats/productos", dependencies=[Depends(require_analytics)])
def stats_productos(dias: int = Query(30, ge=1, le=365), limite: int = Query(5, ge=1, le=20), conn=Depends(get_db)):
    filas = conn.execute(
        "SELECT i.product_id, MAX(i.nombre) AS nombre, SUM(i.cantidad) AS unidades, "
        "SUM(i.cantidad * i.precio_unit) AS ingresos "
        "FROM order_items i JOIN orders o ON o.id = i.order_id "
        "WHERE o.estado = 'PAGADO' AND o.creado_en >= now() - make_interval(days => %s) "
        "GROUP BY i.product_id ORDER BY unidades DESC, i.product_id LIMIT %s",
        (dias, limite),
    ).fetchall()
    return [
        {"product_id": f["product_id"], "nombre": f["nombre"], "unidades": int(f["unidades"]), "ingresos": int(f["ingresos"])}
        for f in filas
    ]


@app.get("/internal/stats/estados", dependencies=[Depends(require_analytics)])
def stats_estados(dias: int = Query(30, ge=1, le=365), conn=Depends(get_db)):
    filas = conn.execute(
        "SELECT estado, COUNT(*) AS pedidos, COALESCE(SUM(total), 0) AS monto "
        "FROM orders WHERE creado_en >= now() - make_interval(days => %s) GROUP BY estado",
        (dias,),
    ).fetchall()
    return [{"estado": f["estado"], "pedidos": f["pedidos"], "monto": int(f["monto"])} for f in filas]
