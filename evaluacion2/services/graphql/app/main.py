"""GraphQL Gateway: capa PRIVADA de agregación (solo lectura).

Recibe consultas desde el API Gateway (único que tiene su credencial) con la identidad
YA verificada (X-User-Id / X-User-Role), y las resuelve combinando varios servicios:
inventory (catálogo), orders (pedidos) y clients (perfil y direcciones).

Decisiones de seguridad:
- No hay mutaciones: toda escritura pasa por la API REST (con sus reglas de negocio).
- Autorización por campo (perfil y pedidos: solo CLIENTE; catálogo: cualquier rol autenticado).
- Cada servicio de datos sigue filtrando por el dueño: GraphQL no es una puerta trasera.
- Esquema sin ciclos + límites de profundidad, de alias, de tokens y de tamaño de consulta.
- Introspección desactivada, sin IDE web, sin consultas por GET y errores internos enmascarados.
"""
import hmac
import os
import uuid
from contextlib import asynccontextmanager
from typing import Optional

import httpx
import strawberry
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from strawberry.extensions import (
    DisableIntrospection,
    MaskErrors,
    MaxAliasesLimiter,
    MaxTokensLimiter,
    QueryDepthLimiter,
)
from strawberry.fastapi import BaseContext, GraphQLRouter
from strawberry.permission import BasePermission

from common.vault_client import get_secret

URLS = {
    "inventory": os.environ.get("INVENTORY_URL", "http://inventory-service:8000"),
    "orders": os.environ.get("ORDERS_URL", "http://orders-service:8000"),
    "clients": os.environ.get("CLIENTS_URL", "http://clients-service:8000"),
}
MAX_QUERY_CHARS = 4000
cfg: dict = {}


class ErrorEsperado(Exception):
    """Errores pensados para mostrarse al usuario (el resto se enmascara)."""


@asynccontextmanager
async def lifespan(app: FastAPI):
    cfg["gateway_token"] = get_secret("graphql-caller-gateway")["value"]
    cfg["tokens"] = {
        "inventory": get_secret("inventory-caller-graphql")["value"],
        "orders": get_secret("orders-caller-graphql")["value"],
        "clients": get_secret("clients-caller-graphql")["value"],
    }
    cfg["http"] = httpx.AsyncClient(timeout=5.0)
    yield
    await cfg["http"].aclose()


def require_gateway(x_service_token: str = Header(default="")):
    if not hmac.compare_digest(x_service_token, cfg["gateway_token"]):
        raise HTTPException(status_code=403, detail="Llamada no autorizada")


class Ctx(BaseContext):
    """Contexto de UNA consulta: identidad verificada y caché de catálogo."""

    def __init__(self, user_id: str, rol: str):
        super().__init__()
        self.user_id, self.rol = user_id, rol
        self._catalogo: Optional[dict] = None

    async def get(self, servicio: str, path: str, con_identidad: bool = True):
        headers = {"X-Service-Token": cfg["tokens"][servicio]}
        if con_identidad:
            headers.update({"X-User-Id": self.user_id, "X-User-Role": self.rol})
        try:
            r = await cfg["http"].get(URLS[servicio] + path, headers=headers)
        except httpx.HTTPError:
            raise ErrorEsperado("Servicio temporalmente no disponible")
        if r.status_code == 404:
            return None
        if r.status_code != 200:
            raise ErrorEsperado("Servicio temporalmente no disponible")
        return r.json()

    async def catalogo(self) -> dict:
        # Una sola llamada a inventory por consulta, aunque haya muchos ítems (evita N+1).
        if self._catalogo is None:
            lista = await self.get("inventory", "/products", con_identidad=False) or []
            self._catalogo = {p["id"]: p for p in lista}
        return self._catalogo


class EsCliente(BasePermission):
    message = "No autorizado"

    def has_permission(self, source, info, **kwargs) -> bool:
        return info.context.rol == "CLIENTE"

    def on_unauthorized(self) -> None:
        raise PermissionError(self.message)  # error esperado: no se enmascara


@strawberry.type
class Producto:
    id: str
    nombre: str
    descripcion: str
    categoria: str
    precio: int
    disponible: bool


def a_producto(p: dict) -> Producto:
    return Producto(
        id=p["id"], nombre=p["nombre"], descripcion=p["descripcion"],
        categoria=p["categoria"], precio=p["precio"], disponible=p["disponible"],
    )


@strawberry.type
class ItemPedido:
    product_id: str
    nombre: str
    precio_unit: int
    cantidad: int
    subtotal: int

    @strawberry.field(description="Producto del catálogo (null si ya no está activo). Agrega datos de inventory.")
    async def producto(self, info: strawberry.Info) -> Optional[Producto]:
        p = (await info.context.catalogo()).get(self.product_id)
        return a_producto(p) if p else None


@strawberry.type
class DireccionEntrega:
    calle: str
    numero: Optional[str]
    comuna: str
    referencia: Optional[str]


@strawberry.type
class Pedido:
    id: int
    estado: str
    total: int
    creado_en: str
    direccion: DireccionEntrega
    items: list[ItemPedido]


def a_pedido(o: dict) -> Pedido:
    d = o["direccion"]
    return Pedido(
        id=o["id"], estado=o["estado"], total=o["total"], creado_en=str(o["creado_en"]),
        direccion=DireccionEntrega(calle=d["calle"], numero=d["numero"], comuna=d["comuna"], referencia=d["referencia"]),
        items=[ItemPedido(**i) for i in o["items"]],
    )


@strawberry.type
class Direccion:
    id: int
    calle: str
    numero: Optional[str]
    comuna: str
    referencia: Optional[str]
    es_principal: bool


@strawberry.type
class Perfil:
    id: int
    nombre: str
    correo: str
    telefono: Optional[str]

    @strawberry.field(description="Direcciones guardadas (servicio clients).")
    async def direcciones(self, info: strawberry.Info) -> list[Direccion]:
        filas = await info.context.get("clients", "/clients/me/addresses") or []
        return [Direccion(**f) for f in filas]

    @strawberry.field(description="Pedidos del cliente (servicio orders).")
    async def pedidos(self, info: strawberry.Info) -> list[Pedido]:
        filas = await info.context.get("orders", "/orders") or []
        return [a_pedido(o) for o in filas]


@strawberry.type
class Query:
    @strawberry.field(description="Catálogo activo. Cualquier usuario autenticado.")
    async def productos(self, info: strawberry.Info, categoria: Optional[str] = None) -> list[Producto]:
        lista = (await info.context.catalogo()).values()
        return [a_producto(p) for p in lista if categoria is None or p["categoria"] == categoria]

    @strawberry.field(description="Un producto del catálogo, o null si no existe.")
    async def producto(self, info: strawberry.Info, id: str) -> Optional[Producto]:
        p = (await info.context.catalogo()).get(id)
        return a_producto(p) if p else None

    @strawberry.field(permission_classes=[EsCliente], description="Perfil del cliente autenticado.")
    async def perfil(self, info: strawberry.Info) -> Optional[Perfil]:
        p = await info.context.get("clients", "/clients/me")
        return Perfil(**p) if p else None

    @strawberry.field(permission_classes=[EsCliente], description="Pedidos del cliente autenticado (más recientes primero).")
    async def mis_pedidos(self, info: strawberry.Info) -> list[Pedido]:
        filas = await info.context.get("orders", "/orders") or []
        return [a_pedido(o) for o in filas]

    @strawberry.field(permission_classes=[EsCliente], description="Un pedido propio; null si no existe o es de otra persona.")
    async def pedido(self, info: strawberry.Info, id: int) -> Optional[Pedido]:
        if not 0 < id < 10**12:
            return None
        o = await info.context.get("orders", f"/orders/{id}")
        return a_pedido(o) if o else None


def mostrar_error(error) -> bool:
    """True = enmascarar. Solo se muestran los errores pensados para el usuario."""
    return not isinstance(error.original_error, (ErrorEsperado, PermissionError))


schema = strawberry.Schema(
    query=Query,
    extensions=[
        DisableIntrospection(),
        QueryDepthLimiter(max_depth=6),
        MaxAliasesLimiter(max_alias_count=15),
        MaxTokensLimiter(max_token_count=1000),
        MaskErrors(should_mask_error=mostrar_error),
    ],
)


async def get_context(request: Request) -> Ctx:
    rol = request.headers.get("x-user-role", "")
    try:
        uid = str(uuid.UUID(request.headers.get("x-user-id", "")))
    except ValueError:
        raise HTTPException(status_code=400, detail="Identidad inválida")
    if rol not in {"CLIENTE", "ADMIN", "DUENO", "REPARTIDOR"}:
        raise HTTPException(status_code=400, detail="Identidad inválida")
    return Ctx(uid, rol)


async def limitar_tamano(request: Request):
    cl = request.headers.get("content-length", "")
    if cl.isdigit() and int(cl) > MAX_QUERY_CHARS * 2:
        raise HTTPException(status_code=413, detail="Consulta demasiado grande")


app = FastAPI(title="GraphQL Gateway", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


@app.get("/health")
def health():
    return {"status": "OK", "service": "graphql"}


app.include_router(
    GraphQLRouter(
        schema,
        context_getter=get_context,
        graphql_ide=None,
        allow_queries_via_get=False,
        dependencies=[Depends(require_gateway), Depends(limitar_tamano)],
    ),
    prefix="/graphql",
)
