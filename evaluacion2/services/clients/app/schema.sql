CREATE TABLE IF NOT EXISTS clients (
    id         SERIAL PRIMARY KEY,
    user_id    UUID NOT NULL UNIQUE,
    nombre     TEXT NOT NULL,
    correo     TEXT NOT NULL,
    telefono   TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS addresses (
    id           SERIAL PRIMARY KEY,
    client_id    INT NOT NULL REFERENCES clients(id) ON DELETE CASCADE,
    calle        TEXT NOT NULL,
    numero       TEXT,
    comuna       TEXT NOT NULL,
    referencia   TEXT,
    es_principal BOOLEAN NOT NULL DEFAULT FALSE
);

CREATE INDEX IF NOT EXISTS idx_addresses_client ON addresses(client_id);
