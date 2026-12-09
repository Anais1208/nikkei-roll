"""API Gateway: ÚNICO punto de entrada público.

Responsabilidades (Evaluación 2):
- Allowlist de rutas y métodos: lo que no está declarado en ROUTES no existe (404/405).
- Autenticación: valida el access token JWT (firma, expiración, tipo "access").
- Autorización: comprueba el rol exigido por cada ruta ANTES de reenviar.
- Identidad: descarta cualquier X-User-* / X-Service-Token que mande el cliente y
  reenvía la identidad VERIFICADA, junto con la credencial de servicio del tramo.
- CORS con lista de orígenes permitidos, límite de solicitudes, tamaño máximo de
  cuerpo, timeouts y cabeceras de seguridad.
"""
import os
import re
import time
import uuid
from collections import defaultdict, deque
from contextlib import asynccontextmanager

import httpx
import jwt
from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware

from common.vault_client import get_secret

UPSTREAMS = {
    "auth": os.environ.get("AUTH_URL", "http://auth-service:8000"),
    "clients": os.environ.get("CLIENTS_URL", "http://clients-service:8000"),
    "inventory": os.environ.get("INVENTORY_URL", "http://inventory-service:8000"),
    "orders": os.environ.get("ORDERS_URL", "http://orders-service:8000"),
    "payments": os.environ.get("PAYMENTS_URL", "http://payments-service:8000"),
    "graphql": os.environ.get("GRAPHQL_URL", "http://graphql-service:8000"),
    "analytics": os.environ.get("ANALYTICS_URL", "http://analytics-service:8000"),
}
ORIGINS = [o.strip() for o in os.environ.get("CORS_ORIGINS", "").split(",") if o.strip()]
MAX_BODY = 64 * 1024
TIMEOUT = 5.0
ROLES_VALIDOS = {"CLIENTE", "ADMIN", "DUENO", "REPARTIDOR"}

PID = r"P-\d{3,6}"
UUID_RE = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
TODOS = {"CLIENTE", "ADMIN", "DUENO", "REPARTIDOR"}
C = {"CLIENTE"}
A = {"ADMIN"}
DUENO_ADMIN = {"DUENO", "ADMIN"}
# (método, patrón de ruta, servicio destino, roles permitidos; None = pública,
#  cabeceras del cliente que SÍ se reenvían en esa ruta)
ROUTES = [
    ("POST", r"/auth/register", "auth", None, ()),
    ("POST", r"/auth/login", "auth", None, ()),
    ("POST", r"/auth/refresh", "auth", None, ()),
    ("POST", r"/auth/logout", "auth", None, ()),
    ("GET", r"/products", "inventory", None, ()),
    ("GET", rf"/products/{PID}", "inventory", None, ()),
    ("GET", r"/admin/products", "inventory", A, ()),
    ("POST", r"/admin/products", "inventory", A, ()),
    ("PUT", rf"/admin/products/{PID}", "inventory", A, ()),
    ("PATCH", rf"/admin/products/{PID}/stock", "inventory", A, ()),
    ("GET", r"/clients/me", "clients", C, ()),
    ("PUT", r"/clients/me", "clients", C, ()),
    ("GET", r"/clients/me/addresses", "clients", C, ()),
    ("POST", r"/clients/me/addresses", "clients", C, ()),
    ("PUT", r"/clients/me/addresses/\d{1,9}", "clients", C, ()),
    ("DELETE", r"/clients/me/addresses/\d{1,9}", "clients", C, ()),
    # GraphQL: cualquier usuario autenticado; la autorización por campo la hace el servicio.
    ("POST", r"/graphql", "graphql", TODOS, ()),
    ("POST", r"/orders", "orders", C, ()),
    ("GET", r"/orders", "orders", C, ()),
    ("GET", r"/orders/\d{1,12}", "orders", C, ()),
    ("POST", r"/orders/\d{1,12}/cancel", "orders", C, ()),
    ("POST", r"/payments", "payments", C, ()),
    ("POST", rf"/payments/{UUID_RE}/simulate-provider", "payments", C, ()),
    # Analítica (solo lectura): dueño y administrador
    ("GET", r"/analytics/resumen", "analytics", DUENO_ADMIN, ()),
    ("GET", r"/analytics/ventas-por-dia", "analytics", DUENO_ADMIN, ()),
    ("GET", r"/analytics/productos-mas-vendidos", "analytics", DUENO_ADMIN, ()),
    # Webhook del proveedor de pago: público, pero el servicio exige firma HMAC válida.
    ("POST", r"/webhooks/payments", "payments", None, ("x-signature", "x-timestamp")),
]
ROUTES = [(m, re.compile(p), svc, roles, fwd) for m, p, svc, roles, fwd in ROUTES]

# Límites por IP y minuto (en memoria; con varias réplicas iría en Redis).
LIMITS = {
    "auth": int(os.environ.get("RATE_LIMIT_AUTH", "10")),
    "general": int(os.environ.get("RATE_LIMIT_GENERAL", "120")),
}
hits: dict = defaultdict(deque)
cfg: dict = {}


def rate_limited(ip: str, bucket: str) -> bool:
    ahora = time.monotonic()
    q = hits[(ip, bucket)]
    while q and ahora - q[0] > 60:
        q.popleft()
    if len(q) >= LIMITS[bucket]:
        return True
    q.append(ahora)
    return False


@asynccontextmanager
async def lifespan(app: FastAPI):
    cfg["jwt_key"] = get_secret("jwt-signing-key")["value"]
    cfg["tokens"] = {
        "clients": get_secret("clients-caller-gateway")["value"],
        "inventory": get_secret("inventory-caller-gateway")["value"],
        "orders": get_secret("orders-caller-gateway")["value"],
        "payments": get_secret("payments-caller-gateway")["value"],
        "graphql": get_secret("graphql-caller-gateway")["value"],
        "analytics": get_secret("analytics-caller-gateway")["value"],
    }
    cfg["http"] = httpx.AsyncClient(timeout=TIMEOUT)
    yield
    await cfg["http"].aclose()


app = FastAPI(title="API Gateway", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(
    CORSMiddleware,
    allow_origins=ORIGINS,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    allow_headers=["Authorization", "Content-Type"],
    allow_credentials=False,
    max_age=600,
)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    resp = await call_next(request)
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Referrer-Policy"] = "no-referrer"
    resp.headers["Content-Security-Policy"] = "default-src 'none'"
    resp.headers["Cache-Control"] = "no-store"
    return resp


def error(status: int, detail: str) -> Response:
    import json
    return Response(json.dumps({"detail": detail}), status_code=status, media_type="application/json")


def verify_access(request: Request):
    """Devuelve (user_id, rol) o None si el token falta o no es válido."""
    auth = request.headers.get("authorization", "")
    if not auth.lower().startswith("bearer "):
        return None
    try:
        claims = jwt.decode(
            auth[7:].strip(), cfg["jwt_key"], algorithms=["HS256"], options={"require": ["exp", "sub"]}
        )
        uuid.UUID(claims["sub"])
    except (jwt.PyJWTError, ValueError):
        return None
    if claims.get("type") != "access" or claims.get("rol") not in ROLES_VALIDOS:
        return None
    return claims["sub"], claims["rol"]


@app.get("/health")
async def health():
    return {"status": "OK", "service": "gateway"}


@app.api_route("/api/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
async def proxy(path: str, request: Request):
    ruta = "/" + path
    ip = request.client.host if request.client else "?"

    # 1) ¿La ruta existe? (allowlist)
    coinciden = [r for r in ROUTES if r[1].fullmatch(ruta)]
    if not coinciden:
        return error(404, "Ruta no encontrada")
    ruta_ok = next((r for r in coinciden if r[0] == request.method), None)
    if not ruta_ok:
        return error(405, "Método no permitido")
    _, _, servicio, roles, reenviar = ruta_ok

    # 2) Límite de solicitudes (más estricto en login/registro)
    bucket = "auth" if ruta in ("/auth/login", "/auth/register") else "general"
    if rate_limited(ip, bucket):
        return error(429, "Demasiadas solicitudes, intenta más tarde")

    # 3) Autenticación y autorización
    headers = {"X-Request-ID": str(uuid.uuid4())}
    if roles is not None:
        identidad = verify_access(request)
        if not identidad:
            return error(401, "Token ausente, inválido o expirado")
        user_id, rol = identidad
        if rol not in roles:
            return error(403, "No tienes permiso para este recurso")
        headers["X-User-Id"] = user_id
        headers["X-User-Role"] = rol
    # Servicios de negocio: credencial del tramo gateway → servicio
    if servicio in cfg["tokens"]:
        headers["X-Service-Token"] = cfg["tokens"][servicio]

    for nombre in reenviar:  # solo las cabeceras que la ruta declara (p. ej. firma del webhook)
        if nombre in request.headers:
            headers[nombre] = request.headers[nombre]

    # 4) Cuerpo acotado
    body = b""
    if request.method in ("POST", "PUT", "PATCH"):
        declarado = request.headers.get("content-length")
        if declarado and declarado.isdigit() and int(declarado) > MAX_BODY:
            return error(413, "Cuerpo demasiado grande")
        body = await request.body()
        if len(body) > MAX_BODY:
            return error(413, "Cuerpo demasiado grande")
        headers["Content-Type"] = request.headers.get("content-type", "application/json")

    # 5) Reenvío (nunca se copian las cabeceras del cliente)
    try:
        resp = await cfg["http"].request(
            request.method,
            UPSTREAMS[servicio] + ruta,
            params=request.query_params,
            content=body or None,
            headers=headers,
        )
    except httpx.TimeoutException:
        return error(504, "El servicio tardó demasiado en responder")
    except httpx.HTTPError:
        return error(502, "Servicio no disponible")

    return Response(
        content=resp.content,
        status_code=resp.status_code,
        media_type=resp.headers.get("content-type"),
    )
