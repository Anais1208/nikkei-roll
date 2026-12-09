"""Pruebas del servicio de analítica (solo lectura, dueño y administrador)."""
import httpx
import pytest

from test_orders_payments import (  # reutiliza los ayudantes ya probados
    AUTH, ENV, PASSWORD, api, nuevo_cliente, pedido_con_pago, pedir, producto,
)

ANALYTICS = "http://127.0.0.1:8007"
ORDERS = "http://127.0.0.1:8004"


def login_staff(correo):
    r = httpx.post(f"{AUTH}/auth/login", json={"correo": correo, "password": ENV["SEED_STAFF_PASSWORD"]})
    return r.json()["access_token"]


@pytest.fixture(scope="module")
def a():
    return nuevo_cliente()


@pytest.fixture(scope="module")
def admin():
    return login_staff("admin@nikkeiroll.cl")


@pytest.fixture(scope="module")
def dueno():
    return login_staff("dueno@nikkeiroll.cl")


def resumen(token):
    r = api("GET", "/analytics/resumen", token=token)
    assert r.status_code == 200
    return r.json()


def pagar(a, pago_id):
    r = api("POST", f"/payments/{pago_id}/simulate-provider", token=a, json={"resultado": "APROBADO"})
    assert r.status_code == 200


def test_analitica_exige_sesion_y_rol_de_dueno_o_admin(a, dueno):
    assert api("GET", "/analytics/resumen").status_code == 401
    assert api("GET", "/analytics/resumen", token=a).status_code == 403  # un cliente no ve métricas
    assert api("GET", "/analytics/resumen", token=dueno).status_code == 200
    assert api("POST", "/analytics/resumen", token=dueno).status_code == 405  # solo lectura


def test_repartidor_no_ve_analitica():
    assert api("GET", "/analytics/resumen", token=login_staff("repartidor@nikkeiroll.cl")).status_code == 403


def test_analitica_rechaza_acceso_directo():
    ident = {"X-User-Id": "00000000-0000-0000-0000-000000000001", "X-User-Role": "DUENO"}
    assert httpx.get(f"{ANALYTICS}/analytics/resumen", headers=ident).status_code == 403
    assert httpx.get(f"{ANALYTICS}/analytics/resumen", headers={**ident, "X-Service-Token": "inventado"}).status_code == 403
    # ni siquiera con la credencial de otro tramo
    assert httpx.get(f"{ANALYTICS}/analytics/resumen", headers={**ident, "X-Service-Token": ENV["ORDERS_CALLER_GATEWAY"]}).status_code == 403


def test_orders_no_entrega_agregados_sin_la_credencial_de_analitica():
    assert httpx.get(f"{ORDERS}/internal/stats/estados").status_code == 403
    r = httpx.get(f"{ORDERS}/internal/stats/estados", headers={"X-Service-Token": ENV["ORDERS_CALLER_GATEWAY"]})
    assert r.status_code == 403


def test_pedido_pagado_suma_a_ingresos_y_ventas_del_dia(a, admin, dueno):
    antes = resumen(dueno)
    _, pedido, pago = pedido_con_pago(a, admin, stock=5, cantidad=2, precio=5000)
    # pendiente: todavía no cuenta como ingreso
    pendiente = resumen(dueno)
    assert pendiente["ingresos"] == antes["ingresos"]
    assert pendiente["pedidos_pendientes"] == antes["pedidos_pendientes"] + 1
    pagar(a, pago["id"])
    despues = resumen(dueno)
    assert despues["ingresos"] == antes["ingresos"] + 10000
    assert despues["pedidos_pagados"] == antes["pedidos_pagados"] + 1
    assert despues["pedidos_pendientes"] == antes["pedidos_pendientes"]
    assert despues["ticket_promedio"] == round(despues["ingresos"] / despues["pedidos_pagados"])
    ventas = api("GET", "/analytics/ventas-por-dia", token=dueno).json()["ventas"]
    assert ventas and sum(v["monto"] for v in ventas) == despues["ingresos"]


def test_cancelado_cuenta_en_la_tasa_de_cancelacion_y_no_en_ingresos(a, admin, dueno):
    antes = resumen(dueno)
    pid = producto(admin, 3, 4000)
    pedido = pedir(a, pid, 1).json()
    assert api("POST", f"/orders/{pedido['id']}/cancel", token=a).status_code == 200
    despues = resumen(dueno)
    assert despues["pedidos_cancelados"] == antes["pedidos_cancelados"] + 1
    assert despues["ingresos"] == antes["ingresos"]
    assert despues["tasa_cancelacion"] == round(despues["pedidos_cancelados"] / despues["pedidos_total"], 4)


def test_productos_mas_vendidos_ordena_por_unidades(a, admin, dueno):
    pid = producto(admin, 50, 1000)
    pedido = pedir(a, pid, 50).json()
    pago = api("POST", "/payments", token=a, json={"order_id": pedido["id"]}).json()
    pagar(a, pago["id"])
    r = api("GET", "/analytics/productos-mas-vendidos", token=dueno, params={"limite": 20})
    assert r.status_code == 200
    productos = r.json()["productos"]
    unidades = [p["unidades"] for p in productos]
    assert unidades == sorted(unidades, reverse=True)
    mio = next(p for p in productos if p["product_id"] == pid)
    assert mio["unidades"] == 50 and mio["ingresos"] == 50000


def test_parametros_invalidos_422(dueno):
    assert api("GET", "/analytics/resumen", token=dueno, params={"dias": 0}).status_code == 422
    assert api("GET", "/analytics/resumen", token=dueno, params={"dias": 9999}).status_code == 422
    assert api("GET", "/analytics/productos-mas-vendidos", token=dueno, params={"limite": 100}).status_code == 422
    assert api("GET", "/analytics/ventas-por-dia", token=dueno, params={"dias": "'; DROP TABLE orders;--"}).status_code == 422
