"""Prueba de extremo a extremo del frontend contra el sistema real (Playwright).

Prerrequisitos: sistema levantado (docker compose up), frontend servido en http://localhost:5500
(python -m http.server 5500 dentro de frontend/), `pip install playwright` y `playwright install chromium`.
Ejecutar desde la carpeta frontend/:  SEED_STAFF_PASSWORD=... python e2e/flujo_completo.py
Guarda capturas en evidencia/.
"""
import re, sys, uuid
from playwright.sync_api import sync_playwright, expect
import os
BASE = os.environ.get("FRONT_URL", "http://localhost:5500")
STAFF = os.environ["SEED_STAFF_PASSWORD"]
correo = f"anais-{uuid.uuid4().hex[:6]}@example.com"
errores = []
with sync_playwright() as p:
    b = p.chromium.launch()
    ctx = b.new_context(viewport={"width": 1200, "height": 800}, device_scale_factor=1)
    pg = ctx.new_page()
    pg.on("console", lambda m: errores.append(m.text) if m.type == "error" else None)
    pg.on("pageerror", lambda e: errores.append(str(e)))

    pg.goto(f"{BASE}/catalogo.html")
    expect(pg.locator(".tarjeta-producto").first).to_be_visible()
    n = pg.locator(".tarjeta-producto").count(); print("catalogo tarjetas:", n)
    pg.screenshot(path="evidencia/01-catalogo.png")

    # registro
    pg.goto(f"{BASE}/login.html"); pg.click("button[data-vista=registro]")
    pg.fill("#r-nombre", "Anais Prueba"); pg.fill("#r-correo", correo); pg.fill("#r-clave", "Clave-Prueba-123")
    pg.click("#form-registro button[type=submit]")
    pg.wait_for_url("**/catalogo.html"); print("registro + login OK ->", pg.url)
    expect(pg.locator("#nav-links")).to_contain_text("Mis pedidos")

    # carrito
    pg.locator(".boton-agregar").first.click(); pg.locator(".boton-agregar").first.click()
    pg.goto(f"{BASE}/carrito.html")
    expect(pg.locator(".tabla")).to_contain_text("Acevichado")
    pg.fill("#d-calle", "Av. Ficticia"); pg.fill("#d-numero", "123"); pg.fill("#d-comuna", "Santiago")
    pg.screenshot(path="evidencia/02-carrito.png")
    pg.click("#boton-pedir")
    expect(pg.locator("#caja-pago")).to_contain_text("creado"); 
    pg.screenshot(path="evidencia/03-pago.png")
    pg.click("#pagar-ok")
    expect(pg.locator("#mensaje")).to_contain_text("Pago aprobado"); print("pago aprobado OK")

    # mis pedidos (GraphQL)
    pg.goto(f"{BASE}/pedidos.html")
    expect(pg.locator(".pedido").first).to_contain_text("Pagado")
    expect(pg.locator(".pedido").first).to_contain_text("17.980")
    pg.screenshot(path="evidencia/04-pedidos.png"); print("mis pedidos (GraphQL) OK")

    # perfil
    pg.goto(f"{BASE}/perfil.html"); expect(pg.locator("#p-nombre")).to_have_value("Anais Prueba")
    pg.fill("#p-tel", "+56912345678"); pg.click("#form-perfil button[type=submit]")
    expect(pg.locator("#mensaje")).to_contain_text("Datos guardados"); pg.wait_for_timeout(1000)
    pg.fill("#n-calle", "Calle Falsa"); pg.fill("#n-numero", "742"); pg.fill("#n-comuna", "Providencia"); pg.check("#n-principal")
    pg.click("#form-dir button[type=submit]")
    expect(pg.locator(".lista-dir")).to_contain_text("Calle Falsa")
    pg.screenshot(path="evidencia/05-perfil.png"); print("perfil OK")

    # un cliente no entra a reportes (el servidor lo rechaza aunque la página se abra)
    pg.goto(f"{BASE}/reportes.html"); expect(pg.locator("main")).to_contain_text("Sin acceso"); print("cliente sin acceso a reportes OK")
    r = pg.evaluate("""async () => { const s = JSON.parse(sessionStorage.getItem('nikkei_sesion')); const x = await fetch(API_BASE + '/analytics/resumen', {headers: {Authorization: 'Bearer ' + s.access}}); return x.status; }""")
    print("API analytics con token de cliente:", r); assert r == 403
    # falsificar el rol en el navegador no da permisos
    pg.evaluate("""() => { const s = JSON.parse(sessionStorage.getItem('nikkei_sesion')); s.rol = 'DUENO'; sessionStorage.setItem('nikkei_sesion', JSON.stringify(s)); }""")
    pg.goto(f"{BASE}/reportes.html"); expect(pg.locator("#mensaje")).to_contain_text("permiso"); print("rol falsificado: el servidor responde 403 OK")

    # salir y entrar como dueño
    pg.evaluate("sessionStorage.clear()")
    pg.goto(f"{BASE}/login.html"); pg.fill("#e-correo", "dueno@nikkeiroll.cl"); pg.fill("#e-clave", STAFF)
    pg.click("#form-entrar button[type=submit]"); pg.wait_for_url("**/reportes.html")
    expect(pg.locator(".kpi").first).to_be_visible(); expect(pg.locator("#top")).to_contain_text("Acevichado")
    pg.screenshot(path="evidencia/06-reportes.png"); print("reportes del dueño OK")

    # movil
    m = b.new_context(viewport={"width": 390, "height": 800}, device_scale_factor=2).new_page()
    m.goto(f"{BASE}/catalogo.html"); expect(m.locator(".tarjeta-producto").first).to_be_visible()
    m.screenshot(path="evidencia/07-movil.png")
    b.close()
print("errores de consola:", [e for e in errores if "403" not in e])
