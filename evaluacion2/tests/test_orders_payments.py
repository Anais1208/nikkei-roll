"""Pruebas de pedidos y pagos (ver README). Ruta crítica RC2: pedido -> pago -> pedido PAGADO.

Todo pasa POR el gateway, salvo las pruebas de acceso directo a los servicios.
Los usuarios se crean directo en auth para no gastar el límite de login del gateway.
"""
import hashlib
import hmac
import json
import os
import pathlib
import time
import uuid

import httpx
import pytest

GATEWAY = os.environ.get("GATEWAY_URL", "http://127.0.0.1:8080")
AUTH = os.environ.get("AUTH_URL", "http://127.0.0.1:8001")
ORDERS = os.environ.get("ORDERS_URL", "http://127.0.0.1:8004")
PAYMENTS = os.environ.get("PAYMENTS_URL", "http://127.0.0.1:8005")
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


def api(method, path, token=None, **kw):
    headers = kw.pop("headers", {})
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return httpx.request(method, f"{GATEWAY}/api{path}", headers=headers, **kw)


def nuevo_cliente():
    correo = f"cliente-{uuid.uuid4().hex[:8]}@example.com"
    httpx.post(f"{AUTH}/auth/register", json={"nombre": "Cliente Prueba", "correo": correo, "password": PASSWORD}).raise_for_status()
    return httpx.post(f"{AUTH}/auth/login", json={"correo": correo, "password": PASSWORD}).json()["access_token"]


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


def producto(admin, stock, precio=5000):
    """Crea un producto de prueba con stock conocido (no depende de otras pruebas)."""
    r = api("POST", "/admin/products", token=admin, json={"nombre": "Roll de prueba", "categoria": "Pruebas", "precio": precio, "stock": stock})
    assert r.status_code == 201
    return r.json()["id"]


def stock_de(admin, pid):
    return next(p["stock"] for p in api("GET", "/admin/products", token=admin).json() if p["id"] == pid)


def pedir(token, pid, cantidad=1):
    return api("POST", "/orders", token=token, json={"items": [{"product_id": pid, "cantidad": cantidad}], "direccion": DIRECCION})


def firmar(raw: bytes, ts=None, secreto=None):
    ts = str(ts if ts is not None else int(time.time()))
    sig = hmac.new((secreto or ENV["PAYMENTS_WEBHOOK_SECRET"]).encode(), ts.encode() + b"." + raw, hashlib.sha256).hexdigest()
    return {"X-Timestamp": ts, "X-Signature": sig, "Content-Type": "application/json"}


def evento(pago_id, monto, resultado="APROBADO", event_id=None):
    return json.dumps({"event_id": event_id or f"evt_{uuid.uuid4().hex}", "payment_id": pago_id, "resultado": resultado, "monto": monto}).encode()


def webhook(raw, **kw):
    return httpx.post(f"{GATEWAY}/api/webhooks/payments", content=raw, headers=firmar(raw, **kw))


def pedido_con_pago(token, admin, stock=5, cantidad=2, precio=5000):
    pid = producto(admin, stock, precio)
    pedido = pedir(token, pid, cantidad).json()
    pago = api("POST", "/payments", token=token, json={"order_id": pedido["id"]}).json()
    return pid, pedido, pago


# ---------------- pedidos ----------------
def test_crear_pedido_calcula_total_con_precio_real_y_reserva_stock(a, admin):
    pid = producto(admin, stock=10, precio=5000)
    r = pedir(a, pid, cantidad=3)
    assert r.status_code == 201
    p = r.json()
    assert p["estado"] == "PENDIENTE_PAGO" and p["total"] == 15000
    assert p["items"][0]["precio_unit"] == 5000 and p["items"][0]["subtotal"] == 15000
    assert "user_id" not in p
    assert stock_de(admin, pid) == 7


def test_cliente_no_puede_fijar_precio_ni_estado(a, admin):
    pid = producto(admin, stock=5)
    cuerpo = {"items": [{"product_id": pid, "cantidad": 1, "precio_unit": 1}], "direccion": DIRECCION}
    assert api("POST", "/orders", token=a, json=cuerpo).status_code == 422
    cuerpo = {"items": [{"product_id": pid, "cantidad": 1}], "direccion": DIRECCION, "estado": "PAGADO", "total": 1}
    assert api("POST", "/orders", token=a, json=cuerpo).status_code == 422
    assert stock_de(admin, pid) == 5  # no se reservó nada


def test_stock_insuficiente_409_y_no_cambia_el_stock(a, admin):
    pid = producto(admin, stock=1)
    assert pedir(a, pid, cantidad=2).status_code == 409
    assert stock_de(admin, pid) == 1


def test_pedido_con_un_item_sin_stock_no_reserva_ninguno(a, admin):
    ok, escaso = producto(admin, stock=5), producto(admin, stock=1)
    cuerpo = {"items": [{"product_id": ok, "cantidad": 2}, {"product_id": escaso, "cantidad": 3}], "direccion": DIRECCION}
    assert api("POST", "/orders", token=a, json=cuerpo).status_code == 409
    assert stock_de(admin, ok) == 5  # todo o nada


def test_producto_inexistente_o_inactivo_404(a, admin):
    assert pedir(a, "P-999").status_code == 404
    pid = producto(admin, stock=5)
    api("PUT", f"/admin/products/{pid}", token=admin, json={"nombre": "Roll de prueba", "categoria": "Pruebas", "precio": 5000, "stock": 5, "activo": False})
    assert pedir(a, pid).status_code == 404


def test_validaciones_de_pedido_422(a):
    assert api("POST", "/orders", token=a, json={"items": [], "direccion": DIRECCION}).status_code == 422
    assert api("POST", "/orders", token=a, json={"items": [{"product_id": "P-001", "cantidad": 0}], "direccion": DIRECCION}).status_code == 422
    assert api("POST", "/orders", token=a, json={"items": [{"product_id": "P-001", "cantidad": 1}]}).status_code == 422


def test_sin_token_401_y_admin_no_usa_pedidos_de_cliente(admin):
    assert api("GET", "/orders").status_code == 401
    assert api("GET", "/orders", token=admin).status_code == 403


def test_pedido_ajeno_da_404_y_el_listado_solo_muestra_los_propios(a, b, admin):
    pid = producto(admin, stock=5)
    oid = pedir(a, pid).json()["id"]
    assert api("GET", f"/orders/{oid}", token=a).status_code == 200
    assert api("GET", f"/orders/{oid}", token=b).status_code == 404
    assert api("POST", f"/orders/{oid}/cancel", token=b).status_code == 404
    assert oid in [o["id"] for o in api("GET", "/orders", token=a).json()]
    assert oid not in [o["id"] for o in api("GET", "/orders", token=b).json()]


def test_cancelar_libera_el_stock_y_no_se_puede_cancelar_dos_veces(a, admin):
    pid = producto(admin, stock=5)
    oid = pedir(a, pid, cantidad=2).json()["id"]
    assert stock_de(admin, pid) == 3
    r = api("POST", f"/orders/{oid}/cancel", token=a)
    assert r.status_code == 200 and r.json()["estado"] == "CANCELADO"
    assert stock_de(admin, pid) == 5
    assert api("POST", f"/orders/{oid}/cancel", token=a).status_code == 409
    assert stock_de(admin, pid) == 5


def test_el_cliente_no_tiene_ruta_para_marcar_un_pedido_como_pagado(a, admin):
    oid = pedir(a, producto(admin, stock=5)).json()["id"]
    assert api("POST", f"/orders/{oid}/paid", token=a, json={"monto": 5000}).status_code == 404
    assert api("PUT", f"/orders/{oid}", token=a, json={"estado": "PAGADO"}).status_code == 405
    assert api("GET", f"/orders/{oid}", token=a).json()["estado"] == "PENDIENTE_PAGO"


# ---------------- pagos (RC2) ----------------
def test_flujo_completo_pedido_pago_aprobado_deja_pedido_pagado(a, admin):
    pid, pedido, pago = pedido_con_pago(a, admin)
    assert pago["estado"] == "INICIADO" and pago["monto"] == pedido["total"] == 10000
    r = api("POST", f"/payments/{pago['id']}/simulate-provider", token=a, json={"resultado": "APROBADO"})
    assert r.status_code == 200 and r.json()["estado_pago"] == "APROBADO"
    assert api("GET", f"/orders/{pedido['id']}", token=a).json()["estado"] == "PAGADO"


def test_pago_rechazado_deja_pedido_pendiente_y_permite_reintentar(a, admin):
    pid, pedido, pago = pedido_con_pago(a, admin)
    r = api("POST", f"/payments/{pago['id']}/simulate-provider", token=a, json={"resultado": "RECHAZADO"})
    assert r.json()["estado_pago"] == "RECHAZADO"
    assert api("GET", f"/orders/{pedido['id']}", token=a).json()["estado"] == "PENDIENTE_PAGO"
    nuevo = api("POST", "/payments", token=a, json={"order_id": pedido["id"]})
    assert nuevo.status_code == 201 and nuevo.json()["id"] != pago["id"]


def test_crear_pago_dos_veces_es_idempotente_y_pedido_pagado_no_admite_otro(a, admin):
    pid, pedido, pago = pedido_con_pago(a, admin)
    otra = api("POST", "/payments", token=a, json={"order_id": pedido["id"]})
    assert otra.status_code == 200 and otra.json()["id"] == pago["id"]
    api("POST", f"/payments/{pago['id']}/simulate-provider", token=a, json={"resultado": "APROBADO"})
    assert api("POST", "/payments", token=a, json={"order_id": pedido["id"]}).status_code == 409


def test_pago_de_pedido_ajeno_o_inexistente_404(a, b, admin):
    pid, pedido, pago = pedido_con_pago(a, admin)
    assert api("POST", "/payments", token=b, json={"order_id": pedido["id"]}).status_code == 404
    assert api("POST", "/payments", token=a, json={"order_id": 999999999}).status_code == 404
    assert api("POST", f"/payments/{pago['id']}/simulate-provider", token=b, json={"resultado": "APROBADO"}).status_code == 404
    assert api("GET", f"/orders/{pedido['id']}", token=a).json()["estado"] == "PENDIENTE_PAGO"


def test_pedido_cancelado_o_pagado_no_se_cancela_ni_se_paga(a, admin):
    pid, pedido, pago = pedido_con_pago(a, admin)
    api("POST", f"/payments/{pago['id']}/simulate-provider", token=a, json={"resultado": "APROBADO"})
    assert api("POST", f"/orders/{pedido['id']}/cancel", token=a).status_code == 409  # ya pagado
    oid = pedir(a, producto(admin, stock=5)).json()["id"]
    api("POST", f"/orders/{oid}/cancel", token=a)
    assert api("POST", "/payments", token=a, json={"order_id": oid}).status_code == 409


# ---------------- webhook firmado ----------------
def test_webhook_sin_firma_o_con_firma_invalida_401(a, admin):
    pid, pedido, pago = pedido_con_pago(a, admin)
    raw = evento(pago["id"], pago["monto"])
    assert httpx.post(f"{GATEWAY}/api/webhooks/payments", content=raw, headers={"Content-Type": "application/json"}).status_code == 401
    assert webhook(raw, secreto="secreto-equivocado").status_code == 401
    h = firmar(raw)
    h["X-Signature"] = "0" * 64
    assert httpx.post(f"{GATEWAY}/api/webhooks/payments", content=raw, headers=h).status_code == 401
    assert api("GET", f"/orders/{pedido['id']}", token=a).json()["estado"] == "PENDIENTE_PAGO"


def test_webhook_con_cuerpo_alterado_o_timestamp_viejo_401(a, admin):
    pid, pedido, pago = pedido_con_pago(a, admin)
    raw = evento(pago["id"], pago["monto"])
    h = firmar(raw)
    alterado = evento(pago["id"], 1)  # misma firma, otro cuerpo
    assert httpx.post(f"{GATEWAY}/api/webhooks/payments", content=alterado, headers=h).status_code == 401
    assert webhook(raw, ts=int(time.time()) - 3600).status_code == 401  # anti-replay
    assert api("GET", f"/orders/{pedido['id']}", token=a).json()["estado"] == "PENDIENTE_PAGO"


def test_webhook_con_monto_distinto_422_y_no_paga(a, admin):
    pid, pedido, pago = pedido_con_pago(a, admin)
    assert webhook(evento(pago["id"], pago["monto"] - 1)).status_code == 422
    assert api("GET", f"/orders/{pedido['id']}", token=a).json()["estado"] == "PENDIENTE_PAGO"


def test_webhook_valido_paga_y_es_idempotente(a, admin):
    pid, pedido, pago = pedido_con_pago(a, admin)
    raw = evento(pago["id"], pago["monto"], event_id="evt_" + uuid.uuid4().hex)
    r1 = webhook(raw)
    assert r1.status_code == 200 and r1.json()["estado_pago"] == "APROBADO"
    assert api("GET", f"/orders/{pedido['id']}", token=a).json()["estado"] == "PAGADO"
    r2 = webhook(raw)  # el proveedor reintenta el MISMO evento
    assert r2.status_code == 200 and r2.json()["status"] == "duplicado"
    # un evento posterior contradictorio no deshace un pago aprobado
    r3 = webhook(evento(pago["id"], pago["monto"], resultado="RECHAZADO"))
    assert r3.status_code == 200 and r3.json()["status"] == "ignorado"
    assert api("GET", f"/orders/{pedido['id']}", token=a).json()["estado"] == "PAGADO"


def test_webhook_de_pago_inexistente_404():
    assert webhook(evento(str(uuid.uuid4()), 1000)).status_code == 404


# ---------------- acceso directo a los servicios internos ----------------
def test_orders_y_payments_rechazan_acceso_directo():
    ident = {"X-User-Id": str(uuid.uuid4()), "X-User-Role": "CLIENTE"}
    assert httpx.get(f"{ORDERS}/orders", headers=ident).status_code == 403
    assert httpx.post(f"{PAYMENTS}/payments", json={"order_id": 1}, headers=ident).status_code == 403
    gw = {"X-Service-Token": ENV["ORDERS_CALLER_GATEWAY"]}
    # la credencial del gateway NO sirve para las rutas internas de pagos
    assert httpx.post(f"{ORDERS}/internal/orders/1001/paid", json={"monto": 1}, headers=gw).status_code == 403
    assert httpx.get(f"{ORDERS}/internal/orders/1001", headers=gw).status_code == 403
    pay = {"X-Service-Token": ENV["ORDERS_CALLER_PAYMENTS"]}
    assert httpx.get(f"{ORDERS}/orders", headers={**pay, **ident}).status_code == 403  # y viceversa
