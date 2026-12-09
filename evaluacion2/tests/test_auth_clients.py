"""Pruebas de integración contra los servicios en ejecución (ver README).

Requiere: docker compose ... up, y el archivo .env en la carpeta evaluacion2.
"""
import base64
import json
import os
import pathlib
import uuid

import httpx

AUTH = os.environ.get("AUTH_URL", "http://127.0.0.1:8001")
CLIENTS = os.environ.get("CLIENTS_URL", "http://127.0.0.1:8002")
PASSWORD = "Clave-Prueba-123"  # dato ficticio de prueba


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
AS_AUTH = {"X-Service-Token": ENV["CLIENTS_CALLER_AUTH"]}
AS_GATEWAY = {"X-Service-Token": ENV["CLIENTS_CALLER_GATEWAY"]}


def register():
    correo = f"cliente-{uuid.uuid4().hex[:8]}@example.com"
    r = httpx.post(f"{AUTH}/auth/register", json={"nombre": "Cliente Prueba", "correo": correo, "password": PASSWORD})
    return r, correo


def login(correo, password=PASSWORD):
    return httpx.post(f"{AUTH}/auth/login", json={"correo": correo, "password": password})


def as_user(user_id, role="CLIENTE"):
    return {**AS_GATEWAY, "X-User-Id": user_id, "X-User-Role": role}


def claims(token):
    payload = token.split(".")[1]
    payload += "=" * (-len(payload) % 4)
    return json.loads(base64.urlsafe_b64decode(payload))


def test_registro_y_login_ok():
    r, correo = register()
    assert r.status_code == 201 and r.json()["rol"] == "CLIENTE"
    assert "password" not in r.text
    r = login(correo)
    assert r.status_code == 200
    assert claims(r.json()["access_token"])["rol"] == "CLIENTE"


def test_correo_duplicado_409():
    _, correo = register()
    r = httpx.post(f"{AUTH}/auth/register", json={"nombre": "Otro", "correo": correo, "password": PASSWORD})
    assert r.status_code == 409


def test_password_corta_422():
    r = httpx.post(f"{AUTH}/auth/register", json={"nombre": "Ana", "correo": "ana@example.com", "password": "123"})
    assert r.status_code == 422


def test_login_fallido_mismo_mensaje_para_clave_erronea_y_usuario_inexistente():
    _, correo = register()
    a = login(correo, "otra-clave-1234")
    b = login("no-existe@example.com")
    assert a.status_code == b.status_code == 401
    assert a.json() == b.json()


def test_login_personal_demo_tiene_rol_admin():
    r = login("admin@nikkeiroll.cl", ENV["SEED_STAFF_PASSWORD"])
    assert r.status_code == 200
    assert claims(r.json()["access_token"])["rol"] == "ADMIN"


def test_refresh_rota_y_reutilizacion_revoca_sesiones():
    _, correo = register()
    t1 = login(correo).json()["refresh_token"]
    r2 = httpx.post(f"{AUTH}/auth/refresh", json={"refresh_token": t1})
    assert r2.status_code == 200
    t2 = r2.json()["refresh_token"]
    assert httpx.post(f"{AUTH}/auth/refresh", json={"refresh_token": t1}).status_code == 401
    assert httpx.post(f"{AUTH}/auth/refresh", json={"refresh_token": t2}).status_code == 401


def test_logout_revoca_refresh():
    _, correo = register()
    t = login(correo).json()["refresh_token"]
    assert httpx.post(f"{AUTH}/auth/logout", json={"refresh_token": t}).status_code == 204
    assert httpx.post(f"{AUTH}/auth/refresh", json={"refresh_token": t}).status_code == 401


def test_clients_rechaza_acceso_directo_sin_credencial_de_servicio():
    r = httpx.get(f"{CLIENTS}/clients/me", headers={"X-User-Id": str(uuid.uuid4()), "X-User-Role": "CLIENTE"})
    assert r.status_code == 403


def test_clients_rechaza_credencial_de_otro_tramo():
    headers = {**AS_AUTH, "X-User-Id": str(uuid.uuid4()), "X-User-Role": "CLIENTE"}
    assert httpx.get(f"{CLIENTS}/clients/me", headers=headers).status_code == 403
    body = {"user_id": str(uuid.uuid4()), "nombre": "Intruso", "correo": "x@example.com"}
    assert httpx.post(f"{CLIENTS}/internal/clients", json=body, headers=AS_GATEWAY).status_code == 403


def test_rol_admin_no_puede_usar_perfil_de_cliente():
    r, _ = register()
    r = httpx.get(f"{CLIENTS}/clients/me", headers=as_user(r.json()["id"], role="ADMIN"))
    assert r.status_code == 403


def test_perfil_no_expone_user_id():
    r, _ = register()
    p = httpx.get(f"{CLIENTS}/clients/me", headers=as_user(r.json()["id"]))
    assert p.status_code == 200
    assert set(p.json()) == {"id", "nombre", "correo", "telefono"}


def test_direccion_ajena_no_es_accesible():
    ra, _ = register()
    rb, _ = register()
    a, b = ra.json()["id"], rb.json()["id"]
    body = {"calle": "Av. Ficticia", "numero": "123", "comuna": "Santiago", "es_principal": True}
    creada = httpx.post(f"{CLIENTS}/clients/me/addresses", json=body, headers=as_user(a))
    assert creada.status_code == 201
    addr_id = creada.json()["id"]
    assert httpx.get(f"{CLIENTS}/clients/me/addresses", headers=as_user(b)).json() == []
    assert httpx.put(f"{CLIENTS}/clients/me/addresses/{addr_id}", json=body, headers=as_user(b)).status_code == 404
    assert httpx.delete(f"{CLIENTS}/clients/me/addresses/{addr_id}", headers=as_user(b)).status_code == 404
    assert httpx.delete(f"{CLIENTS}/clients/me/addresses/{addr_id}", headers=as_user(a)).status_code == 204
