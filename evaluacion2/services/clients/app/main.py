"""Clients Service: perfil y direcciones del cliente (datos personales).

Servicio PRIVADO: no confía en el navegador. Acepta llamadas solo con una
credencial de servicio válida y, para /clients/me, con la identidad verificada
que reenvía el API Gateway (X-User-Id / X-User-Role). Cada consulta se limita
a los registros del propio cliente.
"""
import hmac
import re
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Response
from pydantic import BaseModel, EmailStr, Field, field_validator

from common.db import connect
from common.vault_client import get_secret

cfg: dict = {}


def db_connection():
    return connect("clients_db", "clients_svc", cfg["db_password"])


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
    cfg["db_password"] = get_secret("db-clients")["password"]
    cfg["caller_auth"] = get_secret("clients-caller-auth")["value"]
    cfg["caller_gateway"] = get_secret("clients-caller-gateway")["value"]
    cfg["caller_graphql"] = get_secret("clients-caller-graphql")["value"]
    sql = (Path(__file__).parent / "schema.sql").read_text(encoding="utf-8")
    with db_connection() as conn:
        conn.execute(sql)
    yield


app = FastAPI(title="Clients Service", lifespan=lifespan)


def require_auth_service(x_service_token: str = Header(default="")):
    if not hmac.compare_digest(x_service_token, cfg["caller_auth"]):
        raise HTTPException(status_code=403, detail="Llamada no autorizada")


def require_gateway(x_service_token: str = Header(default="")):
    if not hmac.compare_digest(x_service_token, cfg["caller_gateway"]):
        raise HTTPException(status_code=403, detail="Llamada no autorizada")


def require_graphql_or_gateway(x_service_token: str = Header(default="")):
    """Solo para LECTURAS: el GraphQL Gateway puede consultar, nunca escribir."""
    ok_gw = hmac.compare_digest(x_service_token, cfg["caller_gateway"])
    ok_gql = hmac.compare_digest(x_service_token, cfg["caller_graphql"])
    if not (ok_gw or ok_gql):
        raise HTTPException(status_code=403, detail="Llamada no autorizada")


def current_client(
    x_user_id: str = Header(default=""),
    x_user_role: str = Header(default=""),
    _gw=Depends(require_gateway),
    conn=Depends(get_db),
) -> int:
    return _resolver_cliente(x_user_id, x_user_role, conn)


def current_client_read(
    x_user_id: str = Header(default=""),
    x_user_role: str = Header(default=""),
    _gw=Depends(require_graphql_or_gateway),
    conn=Depends(get_db),
) -> int:
    return _resolver_cliente(x_user_id, x_user_role, conn)


def _resolver_cliente(x_user_id: str, x_user_role: str, conn) -> int:
    if x_user_role != "CLIENTE":
        raise HTTPException(status_code=403, detail="Recurso disponible solo para clientes")
    try:
        user_id = uuid.UUID(x_user_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Identidad inválida")
    fila = conn.execute("SELECT id FROM clients WHERE user_id = %s", (user_id,)).fetchone()
    if not fila:
        raise HTTPException(status_code=404, detail="Perfil de cliente no encontrado")
    return fila["id"]


class InternalClientIn(BaseModel):
    user_id: uuid.UUID
    nombre: str = Field(min_length=2, max_length=100)
    correo: EmailStr


class ProfileIn(BaseModel):
    nombre: str = Field(min_length=2, max_length=100)
    telefono: Optional[str] = None

    @field_validator("telefono")
    @classmethod
    def validar_telefono(cls, v):
        if v is not None and not re.fullmatch(r"\+?[0-9 ]{8,15}", v):
            raise ValueError("Teléfono inválido")
        return v


class AddressIn(BaseModel):
    calle: str = Field(min_length=1, max_length=150)
    numero: Optional[str] = Field(default=None, max_length=20)
    comuna: str = Field(min_length=1, max_length=100)
    referencia: Optional[str] = Field(default=None, max_length=200)
    es_principal: bool = False


@app.get("/health")
def health():
    return {"status": "OK", "service": "clients"}


@app.post("/internal/clients", status_code=201, dependencies=[Depends(require_auth_service)])
def create_client(body: InternalClientIn, conn=Depends(get_db)):
    existente = conn.execute("SELECT 1 FROM clients WHERE user_id = %s", (body.user_id,)).fetchone()
    if existente:
        raise HTTPException(status_code=409, detail="El cliente ya existe")
    conn.execute(
        "INSERT INTO clients (user_id, nombre, correo) VALUES (%s, %s, %s)",
        (body.user_id, body.nombre, body.correo.lower()),
    )
    return {"status": "created"}


@app.get("/clients/me")
def get_profile(client_id: int = Depends(current_client_read), conn=Depends(get_db)):
    # DTO: no se expone user_id ni datos internos.
    return conn.execute(
        "SELECT id, nombre, correo, telefono FROM clients WHERE id = %s", (client_id,)
    ).fetchone()


@app.put("/clients/me")
def update_profile(body: ProfileIn, client_id: int = Depends(current_client), conn=Depends(get_db)):
    return conn.execute(
        "UPDATE clients SET nombre = %s, telefono = %s WHERE id = %s "
        "RETURNING id, nombre, correo, telefono",
        (body.nombre, body.telefono, client_id),
    ).fetchone()


@app.get("/clients/me/addresses")
def list_addresses(client_id: int = Depends(current_client_read), conn=Depends(get_db)):
    return conn.execute(
        "SELECT id, calle, numero, comuna, referencia, es_principal "
        "FROM addresses WHERE client_id = %s ORDER BY id",
        (client_id,),
    ).fetchall()


@app.post("/clients/me/addresses", status_code=201)
def create_address(body: AddressIn, client_id: int = Depends(current_client), conn=Depends(get_db)):
    if body.es_principal:
        conn.execute("UPDATE addresses SET es_principal = FALSE WHERE client_id = %s", (client_id,))
    return conn.execute(
        "INSERT INTO addresses (client_id, calle, numero, comuna, referencia, es_principal) "
        "VALUES (%s, %s, %s, %s, %s, %s) "
        "RETURNING id, calle, numero, comuna, referencia, es_principal",
        (client_id, body.calle, body.numero, body.comuna, body.referencia, body.es_principal),
    ).fetchone()


@app.put("/clients/me/addresses/{address_id}")
def update_address(
    address_id: int, body: AddressIn, client_id: int = Depends(current_client), conn=Depends(get_db)
):
    if body.es_principal:
        conn.execute("UPDATE addresses SET es_principal = FALSE WHERE client_id = %s", (client_id,))
    # El filtro por client_id impide tocar direcciones de otro cliente (responde 404).
    fila = conn.execute(
        "UPDATE addresses SET calle = %s, numero = %s, comuna = %s, referencia = %s, es_principal = %s "
        "WHERE id = %s AND client_id = %s "
        "RETURNING id, calle, numero, comuna, referencia, es_principal",
        (body.calle, body.numero, body.comuna, body.referencia, body.es_principal, address_id, client_id),
    ).fetchone()
    if not fila:
        raise HTTPException(status_code=404, detail="Dirección no encontrada")
    return fila


@app.delete("/clients/me/addresses/{address_id}", status_code=204)
def delete_address(address_id: int, client_id: int = Depends(current_client), conn=Depends(get_db)):
    borrada = conn.execute(
        "DELETE FROM addresses WHERE id = %s AND client_id = %s RETURNING id",
        (address_id, client_id),
    ).fetchone()
    if not borrada:
        raise HTTPException(status_code=404, detail="Dirección no encontrada")
    return Response(status_code=204)
