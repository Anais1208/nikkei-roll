/**
 * Cliente de la API de Nikkei Roll (compartido por todas las páginas).
 *
 * - Todo pasa por el API Gateway (único puerto público). El navegador NO conoce los servicios internos.
 * - La sesión (tokens) se guarda en sessionStorage: se borra al cerrar la pestaña.
 *   Compromiso declarado: un XSS podría leerla; por eso TODO texto que viene de la API se escapa
 *   antes de mostrarse (función esc) y el gateway envía una CSP restrictiva en sus respuestas.
 * - El rol que se lee del token sirve solo para mostrar u ocultar menús. La autorización real
 *   la hace el servidor en cada llamada: cambiar el rol en el navegador no da ningún permiso.
 */
const API_BASE = window.NIKKEI_API || "http://127.0.0.1:8080/api";

/* ---------- utilidades ---------- */
function esc(valor) {
  return String(valor ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

function formatearPrecio(numero) {
  return Number(numero).toLocaleString("es-CL", { style: "currency", currency: "CLP" });
}

const ESTADOS = { PENDIENTE_PAGO: "Pendiente de pago", PAGADO: "Pagado", CANCELADO: "Cancelado" };

/* ---------- sesión ---------- */
const Sesion = {
  leer() {
    try {
      return JSON.parse(sessionStorage.getItem("nikkei_sesion") || "null");
    } catch (e) {
      return null;
    }
  },
  guardar(tokens) {
    const claims = decodificar(tokens.access_token);
    sessionStorage.setItem(
      "nikkei_sesion",
      JSON.stringify({ access: tokens.access_token, refresh: tokens.refresh_token, rol: claims.rol })
    );
  },
  borrar() {
    sessionStorage.removeItem("nikkei_sesion");
  },
  rol() {
    const s = this.leer();
    return s ? s.rol : null;
  },
  activa() {
    return !!this.leer();
  },
};

function decodificar(jwt) {
  try {
    const payload = jwt.split(".")[1].replace(/-/g, "+").replace(/_/g, "/");
    return JSON.parse(decodeURIComponent(escape(atob(payload))));
  } catch (e) {
    return {};
  }
}

/* ---------- llamadas ---------- */
class ErrorApi extends Error {
  constructor(status, mensaje) {
    super(mensaje);
    this.status = status;
  }
}

function mensajeDeError(status, cuerpo) {
  const d = cuerpo && cuerpo.detail;
  if (typeof d === "string") return d;
  if (Array.isArray(d)) return "Revisa los datos ingresados: " + d.map((e) => (e.msg || "").replace(/^Value error, /, "")).join("; ");
  if (status === 429) return "Demasiadas solicitudes, espera un momento.";
  if (status >= 500) return "El servicio no está disponible, intenta nuevamente.";
  return "No se pudo completar la operación.";
}

let refrescando = null;
async function refrescarSesion() {
  const s = Sesion.leer();
  if (!s) return false;
  if (!refrescando) {
    refrescando = fetch(API_BASE + "/auth/refresh", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ refresh_token: s.refresh }),
    })
      .then(async (r) => {
        if (!r.ok) return false;
        Sesion.guardar(await r.json());
        return true;
      })
      .catch(() => false)
      .finally(() => {
        refrescando = null;
      });
  }
  return refrescando;
}

async function api(metodo, ruta, { cuerpo, auth = true, params } = {}, reintento = true) {
  const headers = {};
  if (cuerpo !== undefined) headers["Content-Type"] = "application/json";
  const s = Sesion.leer();
  if (auth && s) headers["Authorization"] = "Bearer " + s.access;
  let url = API_BASE + ruta;
  if (params) url += "?" + new URLSearchParams(params).toString();
  let resp;
  try {
    resp = await fetch(url, { method: metodo, headers, body: cuerpo !== undefined ? JSON.stringify(cuerpo) : undefined });
  } catch (e) {
    throw new ErrorApi(0, "No se pudo conectar con el servidor. ¿Está levantado el sistema?");
  }
  if (resp.status === 401 && auth && s && reintento) {
    if (await refrescarSesion()) return api(metodo, ruta, { cuerpo, auth, params }, false);
    Sesion.borrar();
    window.location.href = "login.html?expirada=1";
    throw new ErrorApi(401, "Tu sesión expiró.");
  }
  let datos = null;
  if (resp.status !== 204) {
    try {
      datos = await resp.json();
    } catch (e) {
      datos = null;
    }
  }
  if (!resp.ok) throw new ErrorApi(resp.status, mensajeDeError(resp.status, datos));
  return datos;
}

async function graphql(consulta, variables) {
  const r = await api("POST", "/graphql", { cuerpo: { query: consulta, variables: variables || {} } });
  if (r.errors && r.errors.length) throw new ErrorApi(400, r.errors[0].message === "No autorizado" ? "No autorizado" : "No se pudo obtener la información.");
  return r.data;
}

/* ---------- carrito (se guarda en el navegador; los precios SIEMPRE los fija el servidor) ---------- */
const Carrito = {
  leer() {
    try {
      const c = JSON.parse(localStorage.getItem("nikkei_carrito") || "[]");
      return Array.isArray(c) ? c : [];
    } catch (e) {
      return [];
    }
  },
  guardar(items) {
    try {
      localStorage.setItem("nikkei_carrito", JSON.stringify(items));
    } catch (e) {}
    actualizarContadorCarrito();
  },
  agregar(id) {
    const items = this.leer();
    const existente = items.find((i) => i.id === id);
    if (existente) existente.cantidad = Math.min(existente.cantidad + 1, 50);
    else items.push({ id, cantidad: 1 });
    this.guardar(items);
  },
  cambiar(id, cantidad) {
    let items = this.leer();
    if (cantidad <= 0) items = items.filter((i) => i.id !== id);
    else items.forEach((i) => i.id === id && (i.cantidad = Math.min(cantidad, 50)));
    this.guardar(items);
  },
  vaciar() {
    this.guardar([]);
  },
  total() {
    return this.leer().reduce((a, i) => a + i.cantidad, 0);
  },
};

/* ---------- navegación y avisos ---------- */
function renderNav(activa) {
  const ul = document.getElementById("nav-links");
  if (!ul) return;
  const rol = Sesion.rol();
  const links = [["index", "index.html", "Inicio"], ["catalogo", "catalogo.html", "Catálogo"]];
  links.push(["carrito", "carrito.html", 'Carrito <span class="contador" id="contador-carrito"></span>']);
  if (rol === "CLIENTE") links.push(["pedidos", "pedidos.html", "Mis pedidos"], ["perfil", "perfil.html", "Mi perfil"]);
  if (rol === "DUENO" || rol === "ADMIN") links.push(["reportes", "reportes.html", "Reportes"]);
  links.push(rol ? ["salir", "#", "Salir"] : ["login", "login.html", "Iniciar sesión"]);
  ul.innerHTML = links
    .map(([id, href, texto]) => `<li><a href="${href}" ${id === activa ? 'class="activo"' : ""} ${id === "salir" ? 'id="boton-salir"' : ""}>${texto}</a></li>`)
    .join("");
  const salir = document.getElementById("boton-salir");
  if (salir)
    salir.addEventListener("click", async (e) => {
      e.preventDefault();
      const s = Sesion.leer();
      if (s) {
        try {
          await fetch(API_BASE + "/auth/logout", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ refresh_token: s.refresh }) });
        } catch (err) {}
      }
      Sesion.borrar();
      window.location.href = "index.html";
    });
  actualizarContadorCarrito();
}

function actualizarContadorCarrito() {
  const el = document.getElementById("contador-carrito");
  if (!el) return;
  const n = Carrito.total();
  el.textContent = n > 0 ? n : "";
  el.style.display = n > 0 ? "inline-block" : "none";
}

function aviso(texto, tipo = "ok") {
  let caja = document.getElementById("avisos");
  if (!caja) {
    caja = document.createElement("div");
    caja.id = "avisos";
    caja.setAttribute("role", "status");
    caja.setAttribute("aria-live", "polite");
    document.body.appendChild(caja);
  }
  const d = document.createElement("div");
  d.className = "aviso aviso-" + tipo;
  d.textContent = texto;
  caja.appendChild(d);
  setTimeout(() => d.remove(), 5000);
}

function exigirSesion(rolesPermitidos) {
  const rol = Sesion.rol();
  if (!rol) {
    window.location.href = "login.html?destino=" + encodeURIComponent(location.pathname.split("/").pop());
    return false;
  }
  if (rolesPermitidos && !rolesPermitidos.includes(rol)) {
    document.querySelector("main").innerHTML = '<div class="contenedor seccion"><div class="vacio"><h2>Sin acceso</h2><p>Tu cuenta no tiene permiso para ver esta página.</p></div></div>';
    return false;
  }
  return true;
}

function iconoCategoria(c) {
  return { Rolls: "🍣", Ceviches: "🐟" }[c] || "🍱";
}

/* ---------- tarjeta de producto (datos del catálogo REAL) ---------- */
function crearTarjetaProducto(p) {
  return `
    <article class="tarjeta-producto">
      <div class="imagen-producto" aria-hidden="true">${iconoCategoria(p.categoria)}</div>
      <div class="info">
        <span class="categoria">${esc(p.categoria)}</span>
        <h3>${esc(p.nombre)}</h3>
        <p class="descripcion">${esc(p.descripcion)}</p>
        <div class="precio-fila">
          <span class="precio">${formatearPrecio(p.precio)}</span>
          ${p.disponible ? `<button class="boton-agregar" data-id="${esc(p.id)}">Agregar</button>` : `<span class="etiqueta-agotado">Agotado</span>`}
        </div>
      </div>
    </article>`;
}

function conectarBotonesAgregar(contenedor) {
  contenedor.addEventListener("click", (e) => {
    const b = e.target.closest(".boton-agregar");
    if (!b) return;
    Carrito.agregar(b.dataset.id);
    aviso("Agregado al carrito");
  });
}

function inicializarMenu() {
  const boton = document.querySelector(".boton-menu");
  const enlaces = document.querySelector(".nav-links");
  if (boton && enlaces) boton.addEventListener("click", () => enlaces.classList.toggle("abierto"));
}
document.addEventListener("DOMContentLoaded", inicializarMenu);
