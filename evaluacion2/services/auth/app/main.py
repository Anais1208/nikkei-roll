"""Auth Service: registro de credenciales, login y ciclo de vida de tokens.

Autenticación = quién eres. Este servicio SOLO autentica y emite tokens; las
decisiones de autorización (qué puede hacer cada rol) las toma el API Gateway
y las comprueban de nuevo los servicios de negocio.
"""
import hashlib
import os
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

import bcrypt
import httpx
import jwt
import psycopg
from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, EmailStr, Field

from common.db import connect
from common.vault_client import get_secret

ACCESS_TTL = timedelta(minutes=15)
REFRESH_TTL = timedelta(days=7)
CLIENTS_URL = os.environ.get("CLIENTS_URL", "http://clients-service:8000")

# Cuentas de personal de prueba (datos ficticios). La contraseña viene del entorno.
STAFF_DEMO = [
    ("admin@nikkeiroll.cl", "ADMIN"),
    ("dueno@nikkeiroll.cl", "DUENO"),
    ("repartidor@nikkeiroll.cl", "REPARTIDOR"),
]

cfg: dict = {}


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt(rounds=12)).decode()


def check_password(password: str, hashed: str) -> bool:
    return bcrypt.checkpw(password.encode(), hashed.encode())


def sha256(texto: str) -> str:
    return hashlib.sha256(texto.encode()).hexdigest()


def db_connection():
    return connect("auth_db", "auth_svc", cfg["db_password"])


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


def init_schema():
    sql = (Path(__file__).parent / "schema.sql").read_text(encoding="utf-8")
    with db_connection() as conn:
        conn.execute(sql)


def seed_staff():
    password = os.environ.get("SEED_STAFF_PASSWORD")
    if not password:
        return
    with db_connection() as conn:
        for correo, rol in STAFF_DEMO:
            conn.execute(
                "INSERT INTO users (id, correo, password_hash, rol) "
                "VALUES (%s, %s, %s, %s) ON CONFLICT (correo) DO NOTHING",
                (uuid.uuid4(), correo, hash_password(password), rol),
            )


@asynccontextmanager
async def lifespan(app: FastAPI):
    cfg["jwt_key"] = get_secret("jwt-signing-key")["value"]
    cfg["clients_token"] = get_secret("clients-caller-auth")["value"]
    cfg["db_password"] = get_secret("db-auth")["password"]
    cfg["dummy_hash"] = hash_password("contrasena-inexistente")
    init_schema()
    seed_staff()
    yield


app = FastAPI(title="Auth Service", lifespan=lifespan)


class RegisterIn(BaseModel):
    nombre: str = Field(min_length=2, max_length=100)
    correo: EmailStr
    password: str = Field(min_length=8, max_length=72)  # bcrypt corta en 72 bytes


class LoginIn(BaseModel):
    correo: EmailStr
    password: str = Field(min_length=1, max_length=72)


class RefreshIn(BaseModel):
    refresh_token: str = Field(min_length=10, max_length=2000)


def make_token(user_id, rol: str, kind: str, ttl: timedelta) -> str:
    now = datetime.now(timezone.utc)
    claims = {
        "sub": str(user_id),
        "rol": rol,
        "type": kind,
        "iat": now,
        "exp": now + ttl,
        "jti": str(uuid.uuid4()),
    }
    return jwt.encode(claims, cfg["jwt_key"], algorithm="HS256")


def issue_tokens(conn, user_id, rol: str) -> dict:
    access = make_token(user_id, rol, "access", ACCESS_TTL)
    refresh = make_token(user_id, rol, "refresh", REFRESH_TTL)
    conn.execute(
        "INSERT INTO refresh_tokens (token_hash, user_id, expires_at) VALUES (%s, %s, %s)",
        (sha256(refresh), user_id, datetime.now(timezone.utc) + REFRESH_TTL),
    )
    return {
        "access_token": access,
        "refresh_token": refresh,
        "token_type": "Bearer",
        "expires_in": int(ACCESS_TTL.total_seconds()),
    }


@app.get("/health")
def health():
    return {"status": "OK", "service": "auth"}


@app.post("/auth/register", status_code=201)
def register(body: RegisterIn, conn=Depends(get_db)):
    user_id = uuid.uuid4()
    correo = body.correo.lower()
    try:
        conn.execute(
            "INSERT INTO users (id, correo, password_hash, rol) VALUES (%s, %s, %s, 'CLIENTE')",
            (user_id, correo, hash_password(body.password)),
        )
    except psycopg.errors.UniqueViolation:
        raise HTTPException(status_code=409, detail="El correo ya está registrado")

    # Si clients falla, se lanza 502 y la transacción de auth se revierte:
    # no quedan credenciales sin perfil.
    try:
        resp = httpx.post(
            f"{CLIENTS_URL}/internal/clients",
            json={"user_id": str(user_id), "nombre": body.nombre, "correo": correo},
            headers={"X-Service-Token": cfg["clients_token"]},
            timeout=5.0,
        )
        resp.raise_for_status()
    except httpx.HTTPError:
        raise HTTPException(
            status_code=502, detail="No fue posible completar el registro, intenta nuevamente"
        )
    return {"id": str(user_id), "correo": correo, "rol": "CLIENTE"}


@app.post("/auth/login")
def login(body: LoginIn, conn=Depends(get_db)):
    row = conn.execute(
        "SELECT id, password_hash, rol, activo FROM users WHERE correo = %s",
        (body.correo.lower(),),
    ).fetchone()
    # Se compara siempre contra un hash, exista o no el usuario (tiempos similares,
    # y el mismo mensaje para correo inexistente y contraseña errónea).
    valido = check_password(body.password, row["password_hash"] if row else cfg["dummy_hash"])
    if not row or not valido or not row["activo"]:
        raise HTTPException(status_code=401, detail="Correo o contraseña incorrectos")
    return issue_tokens(conn, row["id"], row["rol"])


@app.post("/auth/refresh")
def refresh(body: RefreshIn, conn=Depends(get_db)):
    try:
        claims = jwt.decode(body.refresh_token, cfg["jwt_key"], algorithms=["HS256"])
    except jwt.PyJWTError:
        raise HTTPException(status_code=401, detail="Refresh token inválido o expirado")
    if claims.get("type") != "refresh":
        raise HTTPException(status_code=401, detail="Refresh token inválido o expirado")

    token_hash = sha256(body.refresh_token)
    fila = conn.execute(
        "SELECT revoked FROM refresh_tokens WHERE token_hash = %s", (token_hash,)
    ).fetchone()
    if not fila:
        raise HTTPException(status_code=401, detail="Refresh token inválido o expirado")

    if fila["revoked"]:
        # Reutilización de un token ya rotado: posible robo. Se revocan todas
        # las sesiones del usuario y se confirma antes de responder el error.
        conn.execute("UPDATE refresh_tokens SET revoked = TRUE WHERE user_id = %s", (claims["sub"],))
        conn.commit()
        raise HTTPException(status_code=401, detail="Sesión revocada; inicia sesión nuevamente")

    usuario = conn.execute(
        "SELECT rol, activo FROM users WHERE id = %s", (claims["sub"],)
    ).fetchone()
    if not usuario or not usuario["activo"]:
        raise HTTPException(status_code=401, detail="Refresh token inválido o expirado")

    # Rotación: el refresh usado se invalida y se entrega uno nuevo.
    conn.execute("UPDATE refresh_tokens SET revoked = TRUE WHERE token_hash = %s", (token_hash,))
    return issue_tokens(conn, claims["sub"], usuario["rol"])


@app.post("/auth/logout", status_code=204)
def logout(body: RefreshIn, conn=Depends(get_db)):
    conn.execute(
        "UPDATE refresh_tokens SET revoked = TRUE WHERE token_hash = %s",
        (sha256(body.refresh_token),),
    )
