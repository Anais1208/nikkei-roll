"""Inventory Service: catálogo y stock.

Servicio PRIVADO. Solo acepta llamadas con la credencial del API Gateway.
- Lectura pública (catálogo): sin identidad de usuario; NO expone el stock exacto,
  solo si hay disponibilidad.
- Administración (crear/editar/ajustar stock): exige el rol ADMIN reenviado por el
  gateway (el servicio lo vuelve a comprobar: defensa en profundidad).
"""
import hmac
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from pydantic import BaseModel, Field

from common.db import connect
from common.vault_client import get_secret

cfg: dict = {}

PUBLIC_COLS = "id, nombre, descripcion, categoria, precio, (stock > 0) AS disponible"
ADMIN_COLS = "id, nombre, descripcion, categoria, precio, stock, activo"


def db_connection():
    return connect("inventory_db", "inventory_svc", cfg["db_password"])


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
    cfg["db_password"] = get_secret("db-inventory")["password"]
    cfg["caller_gateway"] = get_secret("inventory-caller-gateway")["value"]
    cfg["caller_orders"] = get_secret("inventory-caller-orders")["value"]
    cfg["caller_graphql"] = get_secret("inventory-caller-graphql")["value"]
    sql = (Path(__file__).parent / "schema.sql").read_text(encoding="utf-8")
    with db_connection() as conn:
        conn.execute(sql)
    yield


app = FastAPI(title="Inventory Service", lifespan=lifespan)


def require_gateway(x_service_token: str = Header(default="")):
    if not hmac.compare_digest(x_service_token, cfg["caller_gateway"]):
        raise HTTPException(status_code=403, detail="Llamada no autorizada")


def require_catalog_reader(x_service_token: str = Header(default="")):
    """Lectura del catálogo: API Gateway o GraphQL Gateway (cada uno con su credencial)."""
    ok_gw = hmac.compare_digest(x_service_token, cfg["caller_gateway"])
    ok_gql = hmac.compare_digest(x_service_token, cfg["caller_graphql"])
    if not (ok_gw or ok_gql):
        raise HTTPException(status_code=403, detail="Llamada no autorizada")


def require_orders(x_service_token: str = Header(default="")):
    if not hmac.compare_digest(x_service_token, cfg["caller_orders"]):
        raise HTTPException(status_code=403, detail="Llamada no autorizada")


def require_admin(x_user_role: str = Header(default=""), _gw=Depends(require_gateway)):
    if x_user_role != "ADMIN":
        raise HTTPException(status_code=403, detail="Se requiere rol administrador")


class ProductIn(BaseModel):
    nombre: str = Field(min_length=2, max_length=100)
    descripcion: str = Field(default="", max_length=500)
    categoria: str = Field(min_length=2, max_length=50)
    precio: int = Field(gt=0, le=1_000_000)
    stock: int = Field(ge=0, le=100_000)
    activo: bool = True


class StockLine(BaseModel):
    product_id: str = Field(pattern=r"^P-\d{3,6}$")
    cantidad: int = Field(ge=1, le=50)


class StockOp(BaseModel):
    items: list[StockLine] = Field(min_length=1, max_length=20)


def merged(items) -> dict:
    """Une líneas repetidas y ordena por id (orden fijo = sin interbloqueos)."""
    total: dict = {}
    for i in items:
        total[i.product_id] = total.get(i.product_id, 0) + i.cantidad
    return dict(sorted(total.items()))


class StockIn(BaseModel):
    stock: int = Field(ge=0, le=100_000)


@app.get("/health")
def health():
    return {"status": "OK", "service": "inventory"}


@app.get("/products", dependencies=[Depends(require_catalog_reader)])
def list_products(categoria: Optional[str] = Query(default=None, max_length=50), conn=Depends(get_db)):
    if categoria:
        return conn.execute(
            f"SELECT {PUBLIC_COLS} FROM products WHERE activo AND categoria = %s ORDER BY id",
            (categoria,),
        ).fetchall()
    return conn.execute(f"SELECT {PUBLIC_COLS} FROM products WHERE activo ORDER BY id").fetchall()


@app.get("/products/{product_id}", dependencies=[Depends(require_catalog_reader)])
def get_product(product_id: str, conn=Depends(get_db)):
    fila = conn.execute(
        f"SELECT {PUBLIC_COLS} FROM products WHERE id = %s AND activo", (product_id,)
    ).fetchone()
    if not fila:
        raise HTTPException(status_code=404, detail="Producto no encontrado")
    return fila


@app.get("/admin/products", dependencies=[Depends(require_admin)])
def admin_list(conn=Depends(get_db)):
    return conn.execute(f"SELECT {ADMIN_COLS} FROM products ORDER BY id").fetchall()


@app.post("/admin/products", status_code=201, dependencies=[Depends(require_admin)])
def admin_create(body: ProductIn, conn=Depends(get_db)):
    return conn.execute(
        "INSERT INTO products (id, nombre, descripcion, categoria, precio, stock, activo) "
        "VALUES ('P-' || lpad(nextval('product_seq')::text, 3, '0'), %s, %s, %s, %s, %s, %s) "
        f"RETURNING {ADMIN_COLS}",
        (body.nombre, body.descripcion, body.categoria, body.precio, body.stock, body.activo),
    ).fetchone()


@app.put("/admin/products/{product_id}", dependencies=[Depends(require_admin)])
def admin_update(product_id: str, body: ProductIn, conn=Depends(get_db)):
    fila = conn.execute(
        "UPDATE products SET nombre=%s, descripcion=%s, categoria=%s, precio=%s, stock=%s, activo=%s "
        f"WHERE id = %s RETURNING {ADMIN_COLS}",
        (body.nombre, body.descripcion, body.categoria, body.precio, body.stock, body.activo, product_id),
    ).fetchone()
    if not fila:
        raise HTTPException(status_code=404, detail="Producto no encontrado")
    return fila


@app.patch("/admin/products/{product_id}/stock", dependencies=[Depends(require_admin)])
def admin_stock(product_id: str, body: StockIn, conn=Depends(get_db)):
    fila = conn.execute(
        f"UPDATE products SET stock = %s WHERE id = %s RETURNING {ADMIN_COLS}",
        (body.stock, product_id),
    ).fetchone()
    if not fila:
        raise HTTPException(status_code=404, detail="Producto no encontrado")
    return fila


# ---- Operaciones internas: solo las puede llamar el servicio de pedidos ----
@app.post("/internal/stock/reserve", dependencies=[Depends(require_orders)])
def reserve_stock(body: StockOp, conn=Depends(get_db)):
    """Reserva stock de forma atómica (todo o nada) y devuelve precios REALES de la base."""
    pedido = merged(body.items)
    filas = conn.execute(
        "SELECT id, nombre, precio, stock, activo FROM products WHERE id = ANY(%s) ORDER BY id FOR UPDATE",
        (list(pedido),),
    ).fetchall()
    por_id = {f["id"]: f for f in filas}
    for pid, cant in pedido.items():
        f = por_id.get(pid)
        if not f or not f["activo"]:
            raise HTTPException(status_code=404, detail=f"Producto {pid} no disponible")
        if f["stock"] < cant:
            raise HTTPException(status_code=409, detail=f"Stock insuficiente para {pid}")
    items = []
    for pid, cant in pedido.items():
        conn.execute("UPDATE products SET stock = stock - %s WHERE id = %s", (cant, pid))
        f = por_id[pid]
        items.append({"product_id": pid, "nombre": f["nombre"], "precio_unit": f["precio"], "cantidad": cant})
    return {"items": items}


@app.post("/internal/stock/release", dependencies=[Depends(require_orders)])
def release_stock(body: StockOp, conn=Depends(get_db)):
    for pid, cant in merged(body.items).items():
        conn.execute("UPDATE products SET stock = stock + %s WHERE id = %s", (cant, pid))
    return {"status": "released"}
