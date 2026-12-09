# Evaluación Unidad 2 — Backend seguro (Nikkei Roll)

Etapa 1: infraestructura (PostgreSQL + Vault + redes) y servicios **auth** y **clients**.
Etapa 2: servicio **inventory** (catálogo y stock) y **API Gateway** (único puerto público, 8080).
Etapa 3: servicios **orders** (pedidos) y **payments** (pagos con proveedor simulado y webhook firmado).
Etapa 4: **GraphQL Gateway** (capa privada de agregación, solo lectura).
Etapa 5: servicio **analytics** (indicadores de ventas, solo lectura, para DUENO y ADMIN).
Siguiente etapa: frontend integrado.

## Requisitos
- Docker Desktop (con `docker compose`)
- Python 3.11+ (solo para generar el `.env` y correr las pruebas)

## Puesta en marcha
```bash
cd evaluacion2
python scripts/generar_env.py        # crea .env con secretos aleatorios (no se sube a git)
docker compose -f docker-compose.yml -f docker-compose.dev.yml up --build -d
docker compose ps                    # todos "healthy"; vault-init termina en "Exited (0)"
```
El **API Gateway** queda en `http://127.0.0.1:8080` (único puerto público del sistema).
`docker-compose.dev.yml` publica además auth (8001), clients (8002) e inventory (8003) en 127.0.0.1
**solo para pruebas** (comprobar que los servicios rechazan el acceso directo). En producción no se usa.
(También se publican orders en 8004, payments en 8005 y graphql en 8006.)

Si actualizas desde una etapa anterior, regenera todo (hay secretos nuevos):
```bash
docker compose -f docker-compose.yml -f docker-compose.dev.yml down -v
del .env            # en Linux/Mac: rm .env
python scripts/generar_env.py
```

## Pruebas
```bash
pip install -r tests/requirements.txt
pytest -v tests/
```
`tests/test_auth_clients.py` (12 pruebas, etapa 1), `tests/test_gateway_inventory.py` (20, etapa 2)
`tests/test_orders_payments.py` (21, etapa 3), `tests/test_graphql.py` (14, etapa 4) y `tests/test_analytics.py` (8, etapa 5): 75 en total.
Etapa 1 cubre: registro y login, correo duplicado, validación de contraseña, mensaje idéntico ante
usuario inexistente/clave errónea, rotación y reutilización de refresh token, logout,
rechazo de acceso directo sin credencial de servicio, credencial de otro tramo, rol sin
permiso y acceso a direcciones de otro cliente.

Etapa 2 cubre: catálogo público sin stock exacto, allowlist de rutas (404/405), 401 sin token / token
basura / expirado / firma ajena / `alg: none` / refresh usado como access, 403 por rol, cabeceras de
identidad falsificadas por el cliente (se ignoran), direcciones ajenas (404), CRUD de inventario del
ADMIN, validaciones (422), servicio de inventario inaccesible sin credencial del gateway, CORS
(origen permitido vs. desconocido), cuerpo > 64 KB (413), cabeceras de seguridad y límite de intentos
de login (429; esta prueba bloquea el login del gateway ~1 minuto).

Etapa 3 cubre: el total sale del precio REAL de inventory (el cliente no puede fijar precio, total
ni estado: 422), reserva de stock todo-o-nada, 409 por stock insuficiente, cancelación que libera el
stock, pedidos ajenos (404), imposibilidad de marcar un pedido como pagado desde el cliente, flujo
completo pedido → pago → PAGADO, pago rechazado y reintento, creación de pago idempotente, y webhook
firmado: sin firma / firma inválida / cuerpo alterado / timestamp viejo (401), monto distinto (422),
evento repetido (idempotente) y evento contradictorio posterior (ignorado).

Etapa 4 cubre: GraphQL exige token y solo acepta POST; rechaza llamadas directas (sin credencial, inventada
o de otro tramo); el catálogo no expone stock; **RC3**: el cliente ve sus pedidos con datos de catálogo
unidos; un cliente no ve pedidos de otro (`pedido` ajeno = `null`); el perfil agrega clients + orders +
inventory; el esquema no expone `userId`; la identidad falsificada se ignora; el ADMIN ve el catálogo pero
no perfil ni pedidos de clientes ("No autorizado"); no hay mutaciones; introspección desactivada; límite de
alias y de tamaño de consulta; consulta inválida sin detalles internos.

## GraphQL Gateway (agregación privada)
`POST /api/graphql` (cualquier usuario autenticado). El API Gateway valida el JWT y reenvía la identidad;
el servicio GraphQL no es accesible desde fuera y exige su propia credencial.

| Consulta | Combina | Quién |
|---|---|---|
| `productos(categoria)`, `producto(id)` | inventory | cualquier rol autenticado |
| `perfil { direcciones, pedidos { items { producto } } }` | clients + orders + inventory | CLIENTE |
| `misPedidos { items { producto } }`, `pedido(id)` | orders + inventory | CLIENTE (solo los propios) |

Ejemplo:
```graphql
{ misPedidos { id estado total items { nombre cantidad producto { precio disponible } } } }
```
Decisiones: **solo lectura** (las escrituras siguen en REST con sus reglas); autorización por campo; los
servicios de datos **siguen filtrando por dueño** (GraphQL no es una puerta trasera) y le dan al GraphQL una
credencial propia que solo vale para GET; esquema **sin ciclos**, profundidad ≤ 6, ≤ 15 alias, ≤ 1000 tokens,
consulta ≤ 4000 caracteres; **introspección y GraphiQL desactivados**; errores internos y de validación se
devuelven como "Unexpected error." (no se filtran detalles). Una sola llamada a inventory por consulta (sin N+1).

## Pago: qué es real y qué es simulado
No existe pasarela real. El **proveedor es un doble de prueba**, declarado como tal:
`POST /api/payments/{id}/simulate-provider` (solo si `PAYMENT_PROVIDER_MODE=test`) firma un webhook
y lo procesa por **el mismo código** que el webhook público `POST /api/webhooks/payments`
(HMAC-SHA256 del texto `timestamp.cuerpo`, tolerancia de 5 min, secreto en Vault). El pedido pasa a
`PAGADO` únicamente cuando payments lo ordena a orders tras un webhook válido.

## Rutas expuestas por el gateway (`/api/...`)
| Ruta | Quién |
|---|---|
| `POST /auth/register`, `/auth/login`, `/auth/refresh`, `/auth/logout` | público (login/registro con límite de 10/min por IP) |
| `GET /products`, `GET /products/{id}` | público |
| `GET/POST /admin/products`, `PUT /admin/products/{id}`, `PATCH /admin/products/{id}/stock` | ADMIN |
| `POST /orders`, `GET /orders`, `GET /orders/{id}`, `POST /orders/{id}/cancel` | CLIENTE (solo sus pedidos) |
| `POST /payments`, `POST /payments/{id}/simulate-provider` | CLIENTE (solo sus pagos; la simulación solo en modo test) |
| `POST /webhooks/payments` | público, pero exige firma HMAC válida |
| `POST /graphql` | cualquier usuario autenticado (autorización por campo en el servicio) |
| `GET /analytics/resumen`, `/analytics/ventas-por-dia`, `/analytics/productos-mas-vendidos` | DUENO y ADMIN (solo lectura; parámetros `dias` 1–365 y `limite` 1–20) |
| `GET/PUT /clients/me`, `GET/POST /clients/me/addresses`, `PUT/DELETE /clients/me/addresses/{id}` | CLIENTE |

Cualquier otra ruta o método responde 404/405: no existe un "proxy genérico".

## Analytics (etapa 5)
Servicio privado **sin base de datos propia**: pide agregados a orders por rutas internas de solo lectura
(`/internal/stats/*`) con una credencial propia (`orders-caller-analytics`), así cada base mantiene un solo dueño.
Calcula ventas por día (fecha de Chile), productos más vendidos, ingresos, ticket promedio y tasa de cancelación,
solo sobre pedidos PAGADOS (los cancelados y pendientes no cuentan como ingreso). Es SQL de agregación, no big data.
Actualizar desde la etapa 4 exige regenerar el `.env` (hay dos secretos nuevos) y recrear los volúmenes (`down -v`).
El archivo `docker-compose.dev.yml` publica además el puerto 8007 solo para las pruebas.

## Detener
```bash
docker compose -f docker-compose.yml -f docker-compose.dev.yml down      # conserva datos
docker compose -f docker-compose.yml -f docker-compose.dev.yml down -v   # borra datos (necesario si regeneras .env)
```

## Seguridad implementada en esta etapa
| Aspecto | Cómo |
|---|---|
| Contraseñas | bcrypt (costo 12), nunca se devuelven |
| Sesiones | access token 15 min + refresh 7 días con rotación y revocación; reutilización revoca todas las sesiones |
| Secretos | en Vault; cada servicio tiene un token con política de solo lectura de **sus** secretos |
| Credenciales entre servicios | una por tramo (`clients-caller-auth`, `clients-caller-gateway`), comparación en tiempo constante |
| Datos por servicio | una base y un rol de BD por servicio; ninguno accede a la base de otro |
| Propiedad de recursos | clients filtra siempre por el cliente autenticado (recurso ajeno → 404) |
| Red | `private_net` es `internal`: sin entrada ni salida hacia fuera; solo el gateway toca además `public_net` |
| Gateway | valida JWT (firma, expiración, tipo), autoriza por rol, descarta `X-User-*`/`X-Service-Token` del cliente y reenvía la identidad verificada |
| Defensa en profundidad | inventory y clients vuelven a exigir credencial de servicio y rol; no confían en el navegador ni en el gateway a ciegas |
| Abuso | límite por IP, cuerpo máx. 64 KB, timeout 5 s, CORS con lista de orígenes, cabeceras de seguridad |
| Datos expuestos | el catálogo público no revela el stock exacto, solo `disponible` |

## Limitaciones conocidas (a resolver en etapas siguientes)
- Vault en modo desarrollo (datos en memoria, token raíz solo para el arranque). En producción: almacenamiento persistente, TLS y AppRole.
- JWT con HS256 (clave compartida con el gateway); evolución posible: RS256 con clave pública.
- Falta TLS entre componentes. El gateway genera `X-Request-ID` pero aún no hay logging estructurado.
- Reserva de stock y creación del pedido son dos pasos (no una transacción distribuida): si el pedido no se
  puede guardar, se compensa liberando el stock. Si un pago se aprueba cuando el pedido ya fue cancelado, queda
  en `REQUIERE_REVISION` (falta el flujo de reembolso). Reservas de pedidos sin pagar no expiran todavía.
- GraphQL no tiene consultas para el personal (los reportes del dueño van por REST en `/analytics/*`) ni paginación
  (`misPedidos` devuelve los 50 más recientes).
- Falta gestión de estados posteriores (preparación, reparto, entrega) y la vista de personal.
- En la demo local el gateway permite 300 solicitudes/min por IP (`RATE_LIMIT_GENERAL`; el valor por defecto del código es 120).
- Límite de solicitudes en memoria (válido con 1 réplica; con varias iría en Redis).
- Para que el navegador acepte CORS, el frontend debe servirse desde un origen permitido
  (por defecto `http://localhost:5500`): `python -m http.server 5500` dentro de `frontend/`.
  Otros orígenes: variable `CORS_ORIGINS` (lista separada por comas).
- El `.env` contiene las contraseñas de BD para inicializar Postgres; los servicios las leen desde Vault.
