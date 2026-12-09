"""Payments Service: pagos de pedidos.

PROVEEDOR DE PAGO: no hay pasarela real. El proveedor es un DOBLE DE PRUEBA que
funciona como uno real: avisa el resultado con un webhook FIRMADO (HMAC-SHA256 con
un secreto guardado en Vault). Un pedido solo pasa a PAGADO cuando este servicio
recibe un webhook con firma válida, monto correcto y evento no repetido.
El navegador nunca decide si algo está pagado.
"""
import hashlib
import hmac
import json
import os
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

import httpx
import psycopg
from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from common.db import connect
from common.vault_client import get_secret

ORDERS_URL = os.environ.get("ORDERS_URL", "http://orders-service:8000")
TOLERANCIA_SEGUNDOS = 300
cfg: dict = {}


def db_connection():
    return connect("payments_db", "payments_svc", cfg["db_password"])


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
    cfg["db_password"] = get_secret("db-payments")["password"]
    cfg["caller_gateway"] = get_secret("payments-caller-gateway")["value"]
    cfg["orders_token"] = get_secret("orders-caller-payments")["value"]
    cfg["webhook_secret"] = get_secret("payments-webhook-secret")["value"]
    sql = (Path(__file__).parent / "schema.sql").read_text(encoding="utf-8")
    with db_connection() as conn:
        conn.execute(sql)
    yield


app = FastAPI(title="Payments Service", lifespan=lifespan)


def require_gateway(x_service_token: str = Header(default="")):
    if not hmac.compare_digest(x_service_token, cfg["caller_gateway"]):
        raise HTTPException(status_code=403, detail="Llamada no autorizada")


def current_user(
    x_user_id: str = Header(default=""),
    x_user_role: str = Header(default=""),
    _gw=Depends(require_gateway),
) -> uuid.UUID:
    if x_user_role != "CLIENTE":
        raise HTTPException(status_code=403, detail="Recurso disponible solo para clientes")
    try:
        return uuid.UUID(x_user_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Identidad inválida")


class PaymentIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    order_id: int = Field(gt=0, lt=10**12)


class SimulateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    resultado: Literal["APROBADO", "RECHAZADO"]


class WebhookEvent(BaseModel):
    event_id: str = Field(min_length=8, max_length=64)
    payment_id: uuid.UUID
    resultado: Literal["APROBADO", "RECHAZADO"]
    monto: int = Field(gt=0)


def sign(ts: str, raw: bytes) -> str:
    return hmac.new(cfg["webhook_secret"].encode(), ts.encode() + b"." + raw, hashlib.sha256).hexdigest()


def orders_call(method: str, path: str, **kw):
    try:
        return httpx.request(
            method, ORDERS_URL + path, headers={"X-Service-Token": cfg["orders_token"]}, timeout=5.0, **kw
        )
    except httpx.HTTPError:
        raise HTTPException(status_code=502, detail="Servicio de pedidos no disponible")


def public_payment(p: dict) -> dict:
    return {"id": str(p["id"]), "order_id": p["order_id"], "monto": p["monto"], "estado": p["estado"]}


@app.get("/health")
def health():
    return {"status": "OK", "service": "payments"}


@app.post("/payments", status_code=201)
def create_payment(
    body: PaymentIn, response: Response, user_id=Depends(current_user), conn=Depends(get_db)
):
    r = orders_call("GET", f"/internal/orders/{body.order_id}")
    if r.status_code == 404:
        raise HTTPException(status_code=404, detail="Pedido no encontrado")
    if r.status_code != 200:
        raise HTTPException(status_code=502, detail="Servicio de pedidos no disponible")
    orden = r.json()
    if orden["user_id"] != str(user_id):
        raise HTTPException(status_code=404, detail="Pedido no encontrado")  # pedido ajeno
    if orden["estado"] != "PENDIENTE_PAGO":
        raise HTTPException(status_code=409, detail="El pedido no está pendiente de pago")

    abierto = conn.execute(
        "SELECT * FROM payments WHERE order_id = %s AND estado = 'INICIADO'", (body.order_id,)
    ).fetchone()
    if abierto:  # idempotente: reintentar no crea otro pago
        response.status_code = 200
        return public_payment(abierto)
    try:
        nuevo = conn.execute(
            "INSERT INTO payments (id, order_id, user_id, monto) VALUES (%s, %s, %s, %s) RETURNING *",
            (uuid.uuid4(), body.order_id, user_id, orden["total"]),
        ).fetchone()
    except psycopg.errors.UniqueViolation:
        raise HTTPException(status_code=409, detail="El pedido ya tiene un pago en curso")
    return public_payment(nuevo)


def apply_webhook(conn, raw: bytes, ts: str, firma: str) -> dict:
    """Lógica ÚNICA del webhook (la usa el endpoint público y el proveedor simulado)."""
    try:
        t = int(ts)
    except ValueError:
        raise HTTPException(status_code=401, detail="Firma inválida")
    if abs(time.time() - t) > TOLERANCIA_SEGUNDOS:
        raise HTTPException(status_code=401, detail="Firma inválida")  # anti-replay
    if not hmac.compare_digest(sign(ts, raw).encode(), firma.encode()):
        raise HTTPException(status_code=401, detail="Firma inválida")
    try:
        ev = WebhookEvent.model_validate(json.loads(raw))
    except (ValueError, ValidationError):
        raise HTTPException(status_code=422, detail="Evento inválido")

    nuevo = conn.execute(
        "INSERT INTO webhook_events (event_id, payment_id) VALUES (%s, %s) "
        "ON CONFLICT DO NOTHING RETURNING event_id",
        (ev.event_id, ev.payment_id),
    ).fetchone()
    if not nuevo:
        return {"status": "duplicado"}  # mismo evento ya procesado: no se reaplica

    pago = conn.execute("SELECT * FROM payments WHERE id = %s FOR UPDATE", (ev.payment_id,)).fetchone()
    if not pago:
        raise HTTPException(status_code=404, detail="Pago no encontrado")  # se revierte el evento
    if ev.monto != pago["monto"]:
        raise HTTPException(status_code=422, detail="El monto no coincide")
    if pago["estado"] != "INICIADO":
        return {"status": "ignorado", "estado_pago": pago["estado"]}

    if ev.resultado == "RECHAZADO":
        conn.execute("UPDATE payments SET estado = 'RECHAZADO' WHERE id = %s", (ev.payment_id,))
        return {"status": "procesado", "estado_pago": "RECHAZADO"}

    r = orders_call("POST", f"/internal/orders/{pago['order_id']}/paid", json={"monto": pago["monto"]})
    if r.status_code == 200:
        estado = "APROBADO"
    elif r.status_code == 409:
        estado = "REQUIERE_REVISION"  # p. ej. el pedido se canceló mientras se pagaba
    else:
        # Se revierte todo (incluido el registro del evento) para que el proveedor reintente.
        raise HTTPException(status_code=502, detail="No fue posible confirmar el pedido")
    conn.execute("UPDATE payments SET estado = %s WHERE id = %s", (estado, ev.payment_id))
    return {"status": "procesado", "estado_pago": estado}


@app.post("/webhooks/payments", dependencies=[Depends(require_gateway)])
async def webhook(
    request: Request,
    x_signature: str = Header(default=""),
    x_timestamp: str = Header(default=""),
    conn=Depends(get_db),
):
    return apply_webhook(conn, await request.body(), x_timestamp, x_signature)


@app.post("/payments/{payment_id}/simulate-provider")
def simulate_provider(
    payment_id: uuid.UUID, body: SimulateIn, user_id=Depends(current_user), conn=Depends(get_db)
):
    """DOBLE DE PRUEBA del proveedor: firma y entrega un webhook como lo haría el real."""
    if os.environ.get("PAYMENT_PROVIDER_MODE") != "test":
        raise HTTPException(status_code=404, detail="No encontrado")
    pago = conn.execute(
        "SELECT * FROM payments WHERE id = %s AND user_id = %s", (payment_id, user_id)
    ).fetchone()
    if not pago:
        raise HTTPException(status_code=404, detail="Pago no encontrado")
    raw = json.dumps(
        {
            "event_id": f"evt_{uuid.uuid4().hex}",
            "payment_id": str(payment_id),
            "resultado": body.resultado,
            "monto": pago["monto"],
        }
    ).encode()
    ts = str(int(time.time()))
    return apply_webhook(conn, raw, ts, sign(ts, raw))
