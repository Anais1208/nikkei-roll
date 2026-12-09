"""Lectura de secretos desde Vault (KV v2) con el token propio del servicio."""
import os

import httpx


def _token() -> str:
    with open(os.environ["VAULT_TOKEN_FILE"], encoding="utf-8") as f:
        return f.read().strip()


def get_secret(name: str) -> dict:
    addr = os.environ["VAULT_ADDR"]
    resp = httpx.get(
        f"{addr}/v1/secret/data/{name}",
        headers={"X-Vault-Token": _token()},
        timeout=5.0,
    )
    resp.raise_for_status()
    return resp.json()["data"]["data"]
