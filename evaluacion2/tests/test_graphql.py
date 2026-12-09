"""Pruebas del GraphQL Gateway (ver README). Ruta crítica RC3: el cliente ve SUS pedidos por GraphQL.

Las consultas van por el API Gateway (POST /api/graphql). Los pedidos se crean por REST
porque GraphQL es solo lectura.
"""
import os
import pathlib
import uuid

import httpx
import pytest

GATEWAY = os.environ.get("GATEWAY_URL", "http://127.0.0.1:8080")
AUTH = os.environ.get("AUTH_URL", "http://127.0.0.1:8001")
GRAPHQL = os.environ.get("GRAPHQL_URL", "http://127.0.0.1:8006")
PASSWORD = "Clave-Prueba-123"  # dato ficticio de prueba
DIRECCION = {"calle": "Av. Ficticia", "numero": "123", "comuna": "Santiago"}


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


def rest(method, path, token=None, **kw):
    headers = kw.pop("headers", {})
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return httpx.request(method, f"{GATEWAY}/api{path}", headers=headers, **kw)


def gql(query, token=None, variables=None, headers=None):
    h = dict(headers or {})
    if token:
        h["Authorization"] = f"Bearer {token}"
    return httpx.post(f"{GATEWAY}/api/graphql", json={"query": query, "variables": variables or {}}, headers=h)


def nuevo_cliente():
    correo = f"cliente-{uuid.uuid4().hex[:8]}@example.com"
    r = httpx.post(f"{AUTH}/auth/register", json={"nombre": "Cliente Prueba", "correo": correo, "password": PASSWORD})
    r.raise_for_status()
    t = httpx.post(f"{AUTH}/auth/login", json={"correo": correo, "password": PASSWORD}).json()["access_token"]
    return {"id": r.json()["id"], "correo": correo, "token": t}


@pytest.fixture(scope="module")
def a():
    return nuevo_cliente()


@pytest.fixture(scope="module")
def b():
    return nuevo_cliente()


@pytest.fixture(scope="module")
def admin():
    r = httpx.post(f"{AUTH}/auth/login", json={"correo": "admin@nikkeiroll.cl", "password": ENV["SEED_STAFF_PASSWORD"]})
    return r.json()["access_token"]


def crear_pedido(token, admin, cantidad=2):
    p = rest("POST", "/admin/products", token=admin, json={"nombre": "Roll GraphQL", "categoria": "Pruebas", "precio": 4000, "stock": 10}).json()
    r = rest("POST", "/orders", token=token, json={"items": [{"product_id": p["id"], "cantidad": cantidad}], "direccion": DIRECCION})
    assert r.status_code == 201
    return p["id"], r.json()


# ---------------- acceso ----------------
def test_graphql_exige_token_y_solo_acepta_post():
    assert gql("{ productos { id } }").status_code == 401
    assert gql("{ productos { id } }", token="no-es-un-jwt").status_code == 401
    assert httpx.get(f"{GATEWAY}/api/graphql?query={{productos{{id}}}}").status_code == 405


def test_graphql_no_acepta_llamadas_directas():
    cuerpo = {"query": "{ productos { id } }"}
    ident = {"X-User-Id": str(uuid.uuid4()), "X-User-Role": "CLIENTE"}
    assert httpx.post(f"{GRAPHQL}/graphql", json=cuerpo, headers=ident).status_code == 403
    assert httpx.post(f"{GRAPHQL}/graphql", json=cuerpo, headers={**ident, "X-Service-Token": "inventado"}).status_code == 403
    # ni siquiera con la credencial de otro tramo
    assert httpx.post(f"{GRAPHQL}/graphql", json=cuerpo, headers={**ident, "X-Service-Token": ENV["ORDERS_CALLER_GATEWAY"]}).status_code == 403


# ---------------- catálogo ----------------
def test_catalogo_por_graphql_sin_stock_exacto(a):
    r = gql("{ productos { id nombre precio disponible } }", a["token"])
    assert r.status_code == 200 and "errors" not in r.json()
    assert {"P-001", "P-002", "P-003"} <= {p["id"] for p in r.json()["data"]["productos"]}
    assert "errors" in gql("{ productos { stock } }", a["token"]).json()  # el campo no existe
    one = gql('{ producto(id: "P-001") { nombre } }', a["token"]).json()["data"]["producto"]
    assert one["nombre"]
    assert gql('{ producto(id: "P-999") { nombre } }', a["token"]).json()["data"]["producto"] is None


# ---------------- RC3: mis pedidos ----------------
def test_rc3_cliente_ve_sus_pedidos_con_datos_del_catalogo(a, admin):
    pid, pedido = crear_pedido(a["token"], admin, cantidad=2)
    q = "{ misPedidos { id estado total items { nombre cantidad subtotal producto { id precio disponible } } } }"
    r = gql(q, a["token"]).json()
    assert "errors" not in r
    mio = next(p for p in r["data"]["misPedidos"] if p["id"] == pedido["id"])
    assert mio["estado"] == "PENDIENTE_PAGO" and mio["total"] == 8000
    item = mio["items"][0]
    assert item["cantidad"] == 2 and item["subtotal"] == 8000
    assert item["producto"]["id"] == pid  # datos de inventory unidos a los de orders


def test_un_cliente_no_ve_pedidos_de_otro(a, b, admin):
    _, pedido = crear_pedido(a["token"], admin)
    ids_b = [p["id"] for p in gql("{ misPedidos { id } }", b["token"]).json()["data"]["misPedidos"]]
    assert pedido["id"] not in ids_b
    r = gql("query($i: Int!) { pedido(id: $i) { id total } }", b["token"], {"i": pedido["id"]}).json()
    assert r["data"]["pedido"] is None  # igual que si no existiera
    r = gql("query($i: Int!) { pedido(id: $i) { id total } }", a["token"], {"i": pedido["id"]}).json()
    assert r["data"]["pedido"]["id"] == pedido["id"]


def test_perfil_agrega_clients_y_orders(a, admin):
    rest("POST", "/clients/me/addresses", token=a["token"], json={"calle": "Calle Falsa", "numero": "742", "comuna": "Providencia", "es_principal": True})
    _, pedido = crear_pedido(a["token"], admin)
    q = "{ perfil { nombre correo direcciones { calle comuna esPrincipal } pedidos { id items { producto { nombre } } } } }"
    r = gql(q, a["token"]).json()
    assert "errors" not in r
    p = r["data"]["perfil"]
    assert p["correo"] == a["correo"]
    assert p["direcciones"][0]["calle"] == "Calle Falsa"
    assert pedido["id"] in [x["id"] for x in p["pedidos"]]
    assert all(i["producto"]["nombre"] for x in p["pedidos"] for i in x["items"])


def test_el_esquema_no_expone_identificadores_internos(a):
    assert "errors" in gql("{ perfil { userId } }", a["token"]).json()
    assert "errors" in gql("{ misPedidos { userId } }", a["token"]).json()


def test_identidad_falsificada_por_el_cliente_se_ignora(a, b):
    falsas = {"X-User-Id": b["id"], "X-User-Role": "ADMIN"}
    r = gql("{ perfil { correo } }", a["token"], headers=falsas).json()
    assert r["data"]["perfil"]["correo"] == a["correo"]


# ---------------- autorización por campo ----------------
def test_admin_ve_catalogo_pero_no_datos_de_clientes(admin):
    assert "errors" not in gql("{ productos { id } }", admin).json()
    for campo in ("perfil { nombre }", "misPedidos { id }", "pedido(id: 1001) { id }"):
        r = gql("{ " + campo + " }", admin).json()
        assert r["errors"][0]["message"] == "No autorizado"
        assert r.get("data") is None or all(v is None or v == [] for v in r["data"].values())


# ---------------- endurecimiento ----------------
def test_solo_lectura_no_hay_mutaciones(a):
    r = gql('mutation { crearPedido(id: 1) { id } }', a["token"]).json()
    assert "errors" in r and not r.get("data")


def test_introspeccion_desactivada(a):
    r = gql("{ __schema { types { name } } }", a["token"]).json()
    assert "errors" in r and not r.get("data")


def test_demasiados_alias_rechazado(a):
    consulta = "{ " + " ".join(f"p{i}: productos {{ id }}" for i in range(40)) + " }"
    r = gql(consulta, a["token"]).json()
    assert "errors" in r and not r.get("data")


def test_consulta_demasiado_grande_rechazada(a):
    consulta = "{ productos { id } " + (" " * 20000) + "}"
    r = gql(consulta, a["token"])
    assert r.status_code == 413 or "errors" in r.json()


def test_consulta_invalida_devuelve_error_sin_detalles_internos(a):
    r = gql("{ productos { ", a["token"])
    assert r.status_code in (200, 400) and "errors" in r.json()
    assert "Traceback" not in r.text and "File \"" not in r.text
