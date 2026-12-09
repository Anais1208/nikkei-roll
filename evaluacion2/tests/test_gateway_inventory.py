"""Pruebas del API Gateway y del servicio de inventario (ver README).

Requiere el sistema en ejecución (docker compose ... up) y el .env en evaluacion2.
Los usuarios de prueba se crean directo en auth para no gastar el límite de
login del gateway; todo lo demás pasa POR el gateway.
"""
import os
import pathlib
import time
import uuid

import httpx
import jwt
import pytest

GATEWAY = os.environ.get("GATEWAY_URL", "http://127.0.0.1:8080")
AUTH = os.environ.get("AUTH_URL", "http://127.0.0.1:8001")
INVENTORY = os.environ.get("INVENTORY_URL", "http://127.0.0.1:8003")
PASSWORD = "Clave-Prueba-123"  # dato ficticio de prueba
ORIGEN_OK = "http://localhost:5500"


def load_env():
    env = dict(os.environ)
    path = pathlib.Path(__file__).resolve().parent.parent / ".env"
    if path.exists():
        for line in path.read_text().splitlines():
            if line.strip() and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                env.setdefault(k.strip(), v.strip())
    return env


ENV = load_env()


def api(method, path, token=None, **kw):
    headers = kw.pop("headers", {})
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return httpx.request(method, f"{GATEWAY}/api{path}", headers=headers, **kw)


def nuevo_cliente():
    correo = f"cliente-{uuid.uuid4().hex[:8]}@example.com"
    r = httpx.post(f"{AUTH}/auth/register", json={"nombre": "Cliente Prueba", "correo": correo, "password": PASSWORD})
    assert r.status_code == 201
    t = httpx.post(f"{AUTH}/auth/login", json={"correo": correo, "password": PASSWORD}).json()
    return {"correo": correo, "id": r.json()["id"], "access": t["access_token"], "refresh": t["refresh_token"]}


@pytest.fixture(scope="module")
def cliente_a():
    return nuevo_cliente()


@pytest.fixture(scope="module")
def cliente_b():
    return nuevo_cliente()


@pytest.fixture(scope="module")
def admin():
    r = httpx.post(f"{AUTH}/auth/login", json={"correo": "admin@nikkeiroll.cl", "password": ENV["SEED_STAFF_PASSWORD"]})
    assert r.status_code == 200
    return r.json()["access_token"]


def token_falso(rol="ADMIN", key="clave-incorrecta-de-prueba-0123456789", exp=3600, tipo="access", alg="HS256"):
    now = int(time.time())
    return jwt.encode(
        {"sub": str(uuid.uuid4()), "rol": rol, "type": tipo, "iat": now, "exp": now + exp}, key, algorithm=alg
    )


# ---------------- catálogo (público) ----------------
def test_gateway_health():
    assert httpx.get(f"{GATEWAY}/health").json()["service"] == "gateway"


def test_catalogo_publico_sin_stock_exacto():
    r = api("GET", "/products")
    assert r.status_code == 200
    productos = r.json()
    assert {"P-001", "P-002", "P-003"} <= {p["id"] for p in productos}
    for p in productos:
        assert "stock" not in p and "activo" not in p
        assert isinstance(p["disponible"], bool)


def test_producto_por_id_y_no_encontrado():
    assert api("GET", "/products/P-001").json()["id"] == "P-001"
    assert api("GET", "/products/P-999").status_code == 404
    assert api("GET", "/products/abc").status_code == 404  # no cumple la allowlist


def test_ruta_inexistente_404_y_metodo_no_permitido_405():
    assert api("GET", "/no-existe").status_code == 404
    assert api("GET", "/internal/clients").status_code == 404  # rutas internas no se exponen
    assert api("DELETE", "/products").status_code == 405


# ---------------- autenticación ----------------
def test_sin_token_401_y_token_basura_401(cliente_a):
    assert api("GET", "/clients/me").status_code == 401
    assert api("GET", "/clients/me", token="esto-no-es-un-jwt").status_code == 401


def test_refresh_token_no_sirve_como_access(cliente_a):
    assert api("GET", "/clients/me", token=cliente_a["refresh"]).status_code == 401


def test_token_expirado_firma_ajena_y_alg_none_rechazados():
    assert api("GET", "/clients/me", token=token_falso(rol="CLIENTE", key=ENV["JWT_SIGNING_KEY"], exp=-60)).status_code == 401
    assert api("GET", "/admin/products", token=token_falso(rol="ADMIN")).status_code == 401  # firma incorrecta
    sin_firma = jwt.encode({"sub": str(uuid.uuid4()), "rol": "ADMIN", "type": "access", "exp": int(time.time()) + 600}, None, algorithm="none")
    assert api("GET", "/admin/products", token=sin_firma).status_code == 401


def test_login_a_traves_del_gateway(cliente_a):
    r = api("POST", "/auth/login", json={"correo": cliente_a["correo"], "password": PASSWORD})
    assert r.status_code == 200 and r.json()["token_type"] == "Bearer"


# ---------------- autorización y propiedad ----------------
def test_cliente_accede_a_su_perfil(cliente_a):
    r = api("GET", "/clients/me", token=cliente_a["access"])
    assert r.status_code == 200 and r.json()["correo"] == cliente_a["correo"]


def test_cliente_no_entra_a_rutas_de_admin(cliente_a):
    assert api("GET", "/admin/products", token=cliente_a["access"]).status_code == 403
    r = api("POST", "/admin/products", token=cliente_a["access"], json={"nombre": "X", "categoria": "Rolls", "precio": 1000, "stock": 1})
    assert r.status_code == 403


def test_admin_no_entra_al_perfil_de_cliente(admin):
    assert api("GET", "/clients/me", token=admin).status_code == 403


def test_cabeceras_de_identidad_del_cliente_se_ignoran(cliente_a, cliente_b):
    falsas = {"X-User-Id": cliente_b["id"], "X-User-Role": "ADMIN", "X-Service-Token": "inventado"}
    r = api("GET", "/clients/me", token=cliente_a["access"], headers=dict(falsas))
    assert r.status_code == 200 and r.json()["correo"] == cliente_a["correo"]  # sigue siendo A
    assert api("GET", "/admin/products", token=cliente_a["access"], headers=dict(falsas)).status_code == 403


def test_direccion_ajena_por_gateway_da_404(cliente_a, cliente_b):
    body = {"calle": "Av. Ficticia", "numero": "123", "comuna": "Santiago", "es_principal": True}
    creada = api("POST", "/clients/me/addresses", token=cliente_a["access"], json=body)
    assert creada.status_code == 201
    aid = creada.json()["id"]
    assert api("PUT", f"/clients/me/addresses/{aid}", token=cliente_b["access"], json=body).status_code == 404
    assert api("DELETE", f"/clients/me/addresses/{aid}", token=cliente_b["access"]).status_code == 404
    assert api("DELETE", f"/clients/me/addresses/{aid}", token=cliente_a["access"]).status_code == 204


# ---------------- administración de inventario ----------------
def test_admin_crea_ajusta_stock_y_el_catalogo_lo_refleja(admin):
    nuevo = {"nombre": "Roll de prueba", "descripcion": "ficticio", "categoria": "Pruebas", "precio": 5000, "stock": 0}
    r = api("POST", "/admin/products", token=admin, json=nuevo)
    assert r.status_code == 201
    pid = r.json()["id"]
    assert pid.startswith("P-") and r.json()["stock"] == 0
    assert api("GET", f"/products/{pid}").json()["disponible"] is False
    assert api("PATCH", f"/admin/products/{pid}/stock", token=admin, json={"stock": 7}).json()["stock"] == 7
    assert api("GET", f"/products/{pid}").json()["disponible"] is True
    # baja lógica: deja de aparecer en el catálogo público
    r = api("PUT", f"/admin/products/{pid}", token=admin, json={**nuevo, "stock": 7, "activo": False})
    assert r.status_code == 200
    assert api("GET", f"/products/{pid}").status_code == 404
    assert pid in {p["id"] for p in api("GET", "/admin/products", token=admin).json()}


def test_validaciones_de_producto_422(admin):
    malo = {"nombre": "X", "categoria": "Rolls", "precio": -5, "stock": -1}
    assert api("POST", "/admin/products", token=admin, json=malo).status_code == 422
    assert api("PATCH", "/admin/products/P-001/stock", token=admin, json={"stock": -3}).status_code == 422


def test_inventario_rechaza_acceso_directo():
    assert httpx.get(f"{INVENTORY}/products").status_code == 403  # sin credencial de servicio
    h = {"X-Service-Token": ENV["INVENTORY_CALLER_GATEWAY"]}
    assert httpx.get(f"{INVENTORY}/products", headers=h).status_code == 200
    assert httpx.get(f"{INVENTORY}/admin/products", headers=h).status_code == 403  # credencial ok, pero sin rol ADMIN
    h2 = {**h, "X-User-Role": "ADMIN"}
    assert httpx.get(f"{INVENTORY}/admin/products", headers=h2).status_code == 200


# ---------------- CORS, tamaño de cuerpo y límite de solicitudes ----------------
def test_cors_permite_origen_conocido_y_no_el_desconocido():
    pre = {"Access-Control-Request-Method": "GET", "Access-Control-Request-Headers": "authorization"}
    ok = httpx.options(f"{GATEWAY}/api/products", headers={"Origin": ORIGEN_OK, **pre})
    assert ok.status_code == 200 and ok.headers.get("access-control-allow-origin") == ORIGEN_OK
    mal = httpx.options(f"{GATEWAY}/api/products", headers={"Origin": "https://sitio-malicioso.example", **pre})
    assert "access-control-allow-origin" not in mal.headers


def test_cuerpo_demasiado_grande_413(cliente_a):
    r = api("PUT", "/clients/me", token=cliente_a["access"], content=b"x" * 70_000, headers={"Content-Type": "application/json"})
    assert r.status_code == 413


def test_cabeceras_de_seguridad_presentes():
    h = httpx.get(f"{GATEWAY}/api/products").headers
    assert h["x-content-type-options"] == "nosniff" and "default-src 'none'" in h["content-security-policy"]


def test_zz_limite_de_intentos_de_login_429():
    # Va al final: deja bloqueado el login del gateway durante 1 minuto para esta IP.
    codigos = [api("POST", "/auth/login", json={"correo": "nadie@example.com", "password": "mala-clave-123"}).status_code for _ in range(15)]
    assert 429 in codigos
