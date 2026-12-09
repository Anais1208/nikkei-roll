# Nikkei Roll — Frontend integrado con la API

Frontend estático (HTML, CSS y JavaScript sin dependencias) conectado al backend de la Evaluación 2
(`evaluacion2/`). Todo el tráfico va al **API Gateway** (`http://127.0.0.1:8080/api`); el navegador no conoce
ningún servicio interno.

## Cómo verlo

1. Levantar el backend (ver `evaluacion2/README.md`).
2. Servir esta carpeta desde un origen permitido por CORS (por defecto `http://localhost:5500`):

   ```
   python -m http.server 5500
   ```

3. Abrir `http://localhost:5500`. No abras los HTML con doble clic: sin ese origen el navegador bloquea las llamadas.

Para apuntar a otra API, define `window.NIKKEI_API` antes de cargar `js/api.js`.

## Páginas y qué consumen

| Página | Quién | Datos |
|---|---|---|
| `index.html` | Todos | `GET /products` (favoritos) |
| `catalogo.html` | Todos | `GET /products`; filtros según las categorías reales |
| `login.html` | Todos | `POST /auth/register`, `POST /auth/login` |
| `carrito.html` | CLIENTE para pedir | `GET /clients/me/addresses`, `POST /orders`, `POST /payments`, `POST /payments/{id}/simulate-provider` |
| `pedidos.html` | CLIENTE | **GraphQL** `misPedidos` (une pedidos y catálogo); `POST /orders/{id}/cancel`, pago |
| `perfil.html` | CLIENTE | **GraphQL** `perfil` (cliente + direcciones); `PUT /clients/me`, direcciones por REST |
| `reportes.html` | DUENO y ADMIN | `GET /analytics/resumen`, `/ventas-por-dia`, `/productos-mas-vendidos` |

## Decisiones de seguridad en el navegador

- **El navegador no decide nada.** El carrito solo guarda id y cantidad. Al pedir se envían únicamente id y
  cantidad: precio, nombre, total y estado los fija el servidor (un precio enviado desde aquí se rechaza con 422).
- **El rol del token solo muestra u oculta menús.** Si alguien edita el rol en el navegador, el servidor
  responde 403 igual (comprobado en `e2e/flujo_completo.py`).
- **Texto de la API siempre escapado** (`esc()` en `js/api.js`) antes de pintarlo: protege contra XSS.
- **Sesión en `sessionStorage`** (se borra al cerrar la pestaña). Compromiso declarado: un XSS podría leerla; se
  mitiga con el escapado y con la CSP del gateway. Alternativa más fuerte (cookie `HttpOnly`) queda como mejora.
- El token de acceso dura 15 minutos; si vence, el frontend usa el refresh token una vez y reintenta; si falla,
  vuelve al login.
- El pago es un **doble de prueba**: los botones "Simular pago" disparan el aviso firmado del proveedor simulado
  (solo existe con `PAYMENT_PROVIDER_MODE=test`).
- Las fotos de stock se reemplazaron por íconos por categoría: la API aún no guarda imágenes.

## Prueba de extremo a extremo

`e2e/flujo_completo.py` (Playwright) recorre: catálogo → registro → carrito → pedido → pago aprobado → mis pedidos
(GraphQL) → perfil → intento de cliente en reportes (403) → rol falsificado (403) → login del dueño → reportes.
Las capturas de la última ejecución están en `evidencia/`.

## Pendiente

- Detalle de producto, panel de administración de productos y gestión de estados de reparto (S17, S20).
- Fotografías reales de los platos y subirlas desde el panel.
