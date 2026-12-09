CREATE TABLE IF NOT EXISTS payments (
    id        UUID PRIMARY KEY,
    order_id  BIGINT  NOT NULL,
    user_id   UUID    NOT NULL,
    monto     INTEGER NOT NULL CHECK (monto > 0),
    estado    TEXT    NOT NULL DEFAULT 'INICIADO'
              CHECK (estado IN ('INICIADO', 'APROBADO', 'RECHAZADO', 'REQUIERE_REVISION')),
    creado_en TIMESTAMPTZ NOT NULL DEFAULT now()
);
-- Un pedido no puede tener dos pagos abiertos o aprobados a la vez.
CREATE UNIQUE INDEX IF NOT EXISTS one_open_payment
    ON payments (order_id) WHERE estado IN ('INICIADO', 'APROBADO');

-- Eventos del proveedor ya procesados: hace idempotente el webhook.
CREATE TABLE IF NOT EXISTS webhook_events (
    event_id    TEXT PRIMARY KEY,
    payment_id  UUID NOT NULL,
    recibido_en TIMESTAMPTZ NOT NULL DEFAULT now()
);
