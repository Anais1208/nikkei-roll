"""Genera un .env con secretos aleatorios. No sobrescribe uno existente."""
import pathlib
import secrets

destino = pathlib.Path(__file__).resolve().parent.parent / ".env"
if destino.exists():
    raise SystemExit(".env ya existe; bórralo primero si quieres regenerarlo.")


def nuevo(n=32):
    return secrets.token_urlsafe(n)


valores = {
    "POSTGRES_ADMIN_USER": "nikkei_admin",
    "POSTGRES_ADMIN_PASSWORD": nuevo(),
    "VAULT_DEV_TOKEN": nuevo(),
    "JWT_SIGNING_KEY": nuevo(48),
    "CLIENTS_CALLER_AUTH": nuevo(),
    "CLIENTS_CALLER_GATEWAY": nuevo(),
    "INVENTORY_CALLER_GATEWAY": nuevo(),
    "INVENTORY_CALLER_ORDERS": nuevo(),
    "ORDERS_CALLER_GATEWAY": nuevo(),
    "ORDERS_CALLER_PAYMENTS": nuevo(),
    "PAYMENTS_CALLER_GATEWAY": nuevo(),
    "PAYMENTS_WEBHOOK_SECRET": nuevo(),
    "GRAPHQL_CALLER_GATEWAY": nuevo(),
    "INVENTORY_CALLER_GRAPHQL": nuevo(),
    "ORDERS_CALLER_GRAPHQL": nuevo(),
    "CLIENTS_CALLER_GRAPHQL": nuevo(),
    "ANALYTICS_CALLER_GATEWAY": nuevo(),
    "ORDERS_CALLER_ANALYTICS": nuevo(),
    "DB_PASS_AUTH": nuevo(),
    "DB_PASS_CLIENTS": nuevo(),
    "DB_PASS_INVENTORY": nuevo(),
    "DB_PASS_ORDERS": nuevo(),
    "DB_PASS_PAYMENTS": nuevo(),
    "SEED_STAFF_PASSWORD": nuevo(12),
}
destino.write_text("\n".join(f"{k}={v}" for k, v in valores.items()) + "\n")
print(f".env creado en {destino}")
print("Contraseña de las cuentas de personal de prueba (SEED_STAFF_PASSWORD):")
print(valores["SEED_STAFF_PASSWORD"])
