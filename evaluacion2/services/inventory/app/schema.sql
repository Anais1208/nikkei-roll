CREATE TABLE IF NOT EXISTS products (
    id          TEXT PRIMARY KEY,
    nombre      TEXT    NOT NULL,
    descripcion TEXT    NOT NULL DEFAULT '',
    categoria   TEXT    NOT NULL,
    precio      INTEGER NOT NULL CHECK (precio > 0),
    stock       INTEGER NOT NULL DEFAULT 0 CHECK (stock >= 0),
    activo      BOOLEAN NOT NULL DEFAULT TRUE,
    creado_en   TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE SEQUENCE IF NOT EXISTS product_seq START 4;

-- Datos de prueba ficticios (Supuesto de diseño: precios en CLP, sin IVA aparte)
INSERT INTO products (id, nombre, descripcion, categoria, precio, stock) VALUES
  ('P-001', 'Acevichado Roll',  'Roll de pescado blanco con salsa acevichada (producto ficticio de prueba)', 'Rolls', 8990, 20),
  ('P-002', 'Ebi Furai Roll',   'Roll de camarón apanado con palta (producto ficticio de prueba)',          'Rolls', 9490, 15),
  ('P-003', 'Nikkei Especial',  'Roll de salmón, ají amarillo y cebollín (producto ficticio de prueba)',     'Rolls', 10990, 5)
ON CONFLICT (id) DO NOTHING;
