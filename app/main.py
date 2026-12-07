import json
import os

# Ambiente de prueba: con ENVIRONMENT=sandbox bloquea toda comunicación externa ANTES
# de importar los routers. Fuera del sandbox no hace nada.
from app.utils import sandbox as _sandbox
_sandbox.activar_temprano()
# Tanda 20: candado de Facturalo. Fuera de ENVIRONMENT=production redirige al simulador cualquier llamada
# al Facturalo real. En producción no hace nada.
from app.utils import candado_facturalo as _candado
_candado.activar_temprano()

from fastapi import FastAPI, Request, Depends
from fastapi.concurrency import asynccontextmanager
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from fastapi.responses import FileResponse, RedirectResponse, HTMLResponse, JSONResponse
from sqlalchemy.orm import Session
from app.database import get_db

from datetime import timezone, timedelta

from jose import jwt
from .utils.security import ALGORITHM # <--- Importar ALGO

from .database import engine, SessionLocal
from .models import Organization
from .config import redis_client, DEFAULT_THEME, THEMES, SECRET_KEY
# Importamos todos los routers
from .routers import auth, dashboard, ws, api, admin, security, pets, finanzas, services, partners, directory, public, pagos_publicos, colegiado, avisos, verificacion

from app.routers import pagos_colegiado

from app.routers.public import router, router_landing
#from app.routers.api_colegiado import router as api_colegiado_router
from app.routers.admin_config_router import router as admin_config_router
from app.routers.admin_views import router as admin_views_router
from app.routers.parametros_admin import router as parametros_admin_router
from app.routers.condiciones_admin import router as condiciones_admin_router
from app.routers import router_certificados
from app.routers import api_publico
from app.routers.caja import (
    router as caja_router,
    page_router as caja_page_router,
    admin_caja_router,
)

from app.routers.reportes import router as reportes_router
from app.routers.mega_consultas import router as mega_consultas_router   # tanda 50: Mega Módulo de Consultas
from app.routers.conciliacion import router as conciliacion_router
from app.routers.finanzas import router as finanzas_router, ws_finanzas
from app.routers.finanzas import router_views as finanzas_views

from app.routers.portal_colegiado import router as portal_router
from app.routers.portal_pagos import router as portal_pagos_router
from app.routers.portal_admin import router as portal_admin_router

from app.routers.fragments import router as fragments_router
from app.routers.api_colegiado_pagos import router as api_colegiado_pagos_router
from app.routers import consulta

from app.routers.partials import router_partials

from app.routers.sote import router as router_sote
from app.routers.decano import router as router_decano
from app.routers.aportes_junta import router as router_aportes_junta
from app.routers.junta import router as router_junta
from app.routers.anulaciones import router as router_anulaciones
from app.routers.mesa_partes import router as router_mesa_partes
from app.routers.secretaria import router as secretaria_router, page_router as secretaria_page_router
from app.routers.pagos_externos import router as pagos_externos_router, page_router as pagos_externos_page_router
from app.routers.openpay import router as openpay_router

from app.routers.legal import router as legal_router

from app.routers.asistente import router as asistente_router

from app.routers.api_comunicados import router as comunicados_router

from app.routers.api_notif import router as api_notif_router  # zClaude-97n
from app.routers.notif_page import router as notif_page_router  # zClaude-97o
from app.routers.api_asambleas import router as asambleas_router, page_router as asambleas_page_router  # zClaude-97p
from app.routers.asambleas_admin import router as asambleas_admin_router  # zClaude-97p
from app.routers.mis_asambleas import router as mis_asambleas_router  # zClaude-97p resto

from app.utils.templates import templates

from .utils.versioning import asset_v
templates.env.globals["asset_v"] = asset_v

from contextlib import asynccontextmanager
from app.services.fomo_scheduler import iniciar_scheduler

from app.routers.api_generador import router as generador_router
from app.routers.api_tienda import router as tienda_router, router_paginas as tienda_paginas_router
from app.routers.cms import (
    router as cms_router,
    page_router as cms_page_router,
    public_router as cms_public_router,
)
from app.routers.catalogo import (
    router as catalogo_router,
    page_router as catalogo_page_router,
)
from app.routers.seo import router as seo_router

# CARNETs PARA COLEGIADOS 
from app.routers import credenciales
from app.routers import asamblea

@asynccontextmanager
async def lifespan(app: FastAPI):
    iniciar_scheduler()
    yield

app = FastAPI(title="Multi-Tenant SaaS", lifespan=lifespan)

app.mount("/static", StaticFiles(directory="static"), name="static")


# --- "Sin acceso" con el diseño del sistema (en vez de JSON crudo) ---
# Solo cambia la respuesta de un 403 cuando quien pide es una PERSONA navegando una
# página (GET, acepta HTML, no es /api ni HTMX). Todo lo demás — redirecciones de
# sesión (302), 401, 404, y cualquier 403 de API — sigue exactamente igual.
from starlette.exceptions import HTTPException as _StarletteHTTPException
from fastapi.exception_handlers import http_exception_handler as _http_exception_handler


@app.exception_handler(_StarletteHTTPException)
async def _sin_acceso_handler(request: Request, exc: _StarletteHTTPException):
    es_pagina = (
        exc.status_code == 403
        and request.method == "GET"
        and "text/html" in (request.headers.get("accept") or "")
        and not request.url.path.startswith("/api/")
        and not request.headers.get("hx-request")
    )
    if not es_pagina:
        return await _http_exception_handler(request, exc)
    try:
        from app.utils.paneles import panel_de_rol, rol_de_la_sesion
        from app.utils.templates import templates as _tpl
        url, etiqueta = panel_de_rol(rol_de_la_sesion(request))
        org = getattr(request.state, "org", None) or {}
        return _tpl.TemplateResponse("pages/errors/sin_acceso.html", {
            "request": request,
            "detalle": str(exc.detail) if isinstance(exc.detail, str) else "Tu rol no puede ver esta sección.",
            "panel_url": url, "panel_etiqueta": etiqueta,
            "org_nombre": org.get("name") or "Colegio",
        }, status_code=403)
    except Exception:
        return await _http_exception_handler(request, exc)


# --- MIDDLEWARE INTELIGENTE (Redis + DB) ---
@app.middleware("http")
async def tenant_middleware(request: Request, call_next):
    # 1. Normalizar el Hostname (Quitar puerto y www)
    raw_host = request.headers.get("host", "").lower()
    hostname = raw_host.split(":")[0] # Quita el :8000 si existe
    if hostname.startswith("www."):
        hostname = hostname[4:] # Quita el www.

    org_data = None
    
    # 2. INTENTO A: Consultar Caché (Redis) - Velocidad Extrema
    if redis_client:
        try:
            # Usamos el hostname limpio como llave
            cached_org = redis_client.get(f"tenant:{hostname}")
            if cached_org:
                org_data = json.loads(cached_org)
        except Exception as e:
            print(f"⚠️ Redis Error (Skipping): {e}")

    # 3. INTENTO B: Consultar Base de Datos (Si no estaba en caché)
    if not org_data:
        db = SessionLocal()
        try:
            slug_to_search = None
            
            # --- REGLAS DE ENRUTAMIENTO (Mapping) ---
            # Aquí defines qué dominio apunta a qué cliente
            
            # Caso 1: Colegio de Contadores (Producción y Demo)
            if hostname == "ccploreto.org.pe" or hostname.endswith("duilio.store"):
                slug_to_search = "ccp-loreto"
            
            # Caso 2: Condominios (Tu SaaS)
            elif "leavisamos" in hostname:
                slug_to_search = "las-palmeras"
            
            # Caso 3: Condominios (Tu SaaS)
            elif "metraes.com" in hostname: 
                slug_to_search = "ccp-loreto" # <--- Apuntamos al mismo cliente/BD
            
            # Caso 4: Desarrollo Local
            elif hostname in ["localhost", "127.0.0.1"]:
                # CAMBIA ESTO SEGÚN LO QUE QUIERAS PROBAR HOY:
                slug_to_search = "ccp-loreto" 
                # slug_to_search = "las-palmeras"
            
            # Consulta SQL
            if slug_to_search:
                org = db.query(Organization).filter(Organization.slug == slug_to_search).first()
                if org:
                    # Serializar para guardar en Redis y en el Request
                    # Convertimos el objeto SQLAlchemy a un diccionario puro
                    org_data = {
                        "id": org.id,
                        "name": org.name,
                        "type": org.type,
                        "slug": org.slug,
                        "theme_color": org.theme_color,
                        "logo_url": org.logo_url,
                        "config": org.config or {} # Asegurar que no sea None
                    }
                    
                    # Guardar en Redis (TTL 10 minutos = 600 segundos)
                    if redis_client:
                        try:
                            redis_client.setex(f"tenant:{hostname}", 600, json.dumps(org_data))
                        except Exception as e:
                            print(f"⚠️ No se pudo guardar en Redis: {e}")
                        
        except Exception as e:
            print(f"❌ Error Crítico DB Middleware: {e}")
        finally:
            db.close()

    # 4. Inyectar Contexto en el Request (Vital para que no fallen los templates)
    if org_data:
        request.state.org = org_data
        
        # Construir el tema dinámico
        request.state.theme = {
            "site_name": org_data["name"],
            "primary_color": org_data["theme_color"],
            "logo": org_data["logo_url"],
            "tone": "formal" if org_data["type"] == "colegio_prof" else "friendly",
            "modules": org_data["config"].get("modules", {})
        }
    else:
        # Fallback: Si el dominio no existe en BD, cargamos default para mostrar Landing
        request.state.org = None
        request.state.theme = DEFAULT_THEME

    response = await call_next(request)
    return response

# --- RUTAS ---
app.include_router(auth.router)
app.include_router(dashboard.router)
app.include_router(ws.router)
app.include_router(api.router)
app.include_router(admin.router)
app.include_router(security.router)
app.include_router(pets.router)
app.include_router(services.router)
app.include_router(partners.router)
app.include_router(directory.router)
app.include_router(public.router)
app.include_router(pagos_publicos.router)
app.include_router(colegiado.router)
app.include_router(router)

app.include_router(router_landing)
app.include_router(avisos.router)
app.include_router(avisos.router_sunat)
app.include_router(verificacion.router)
app.include_router(consulta.router)
app.include_router(admin_config_router)
app.include_router(admin_views_router)
app.include_router(parametros_admin_router)
app.include_router(condiciones_admin_router)   # Presets de Condiciones/Exoneraciones (lectura, Paso 4)
app.include_router(pagos_colegiado.router)
app.include_router(router_certificados.router)
app.include_router(api_publico.router)
app.include_router(caja_router)
app.include_router(caja_page_router)
app.include_router(admin_caja_router)
app.include_router(reportes_router)
app.include_router(mega_consultas_router)   # tanda 50 (lectura)
app.include_router(conciliacion_router)
app.include_router(finanzas_router)
app.include_router(finanzas_views) 
app.websocket("/ws/finanzas")(ws_finanzas)
app.include_router(portal_router)
app.include_router(fragments_router)
app.include_router(api_colegiado_pagos_router)
app.include_router(openpay_router)
app.include_router(router_partials)

app.include_router(router_sote)
app.include_router(router_decano)
app.include_router(router_aportes_junta)
app.include_router(router_junta)
app.include_router(router_anulaciones)

#CARNETs PARA COLEGIADOS
app.include_router(
    credenciales.router
)

# ASISTENCIA A ASAMBLEA (mesa + lista pública + proyección)
app.include_router(asamblea.router)
# Asistencia y multas por inasistencia (tanda 10): completa el módulo de Asambleas.
from app.routers.asamblea_multas import router as asamblea_multas_router, page_router as asamblea_multas_page_router  # noqa: E402
app.include_router(asamblea_multas_router)
app.include_router(asamblea_multas_page_router)

# ════════════════════════════════════════════════════════════════
# PIEZA J — Blindaje de rutas para el rol junta_jdccpp.
# El representante de la JDCCPP solo puede acceder a /junta/*, al flujo de sesión
# (/auth/*: login, logout, cambiar-clave), a /static y a la raíz. Cualquier otra
# ruta se rechaza (403); /dashboard redirige a /junta/reporte.
# ════════════════════════════════════════════════════════════════
@app.middleware("http")
async def junta_jdccpp_guard(request: Request, call_next):
    token = request.cookies.get("access_token")
    if token:
        try:
            tv = token.split()[1] if " " in token else token
            payload = jwt.decode(tv, SECRET_KEY, algorithms=[ALGORITHM])
            if payload.get("role") == "junta_jdccpp":
                path = request.url.path
                permitido = (
                    path.startswith("/junta")
                    or path.startswith("/static")
                    or path.startswith("/auth/")
                    or path in ("/", "/favicon.ico", "/service-worker.js",
                                "/sw.js", "/manifest.json")
                )
                if not permitido:
                    # Todo lo demás (incl. /dashboard, /admin/*, /caja/*) → su reporte.
                    return RedirectResponse(url="/junta/reporte", status_code=302)
        except Exception:
            pass  # token inválido/expirado → que lo maneje la auth normal
    return await call_next(request)
app.include_router(router_mesa_partes)
app.include_router(secretaria_router)
app.include_router(secretaria_page_router)
app.include_router(pagos_externos_router)          # Módulo Pagos Externos (Fase 1)
app.include_router(pagos_externos_page_router)     # Módulo Pagos Externos (página)
# La marca de aportes a la Junta sigue a la condición (el import activa el oyente).
# OJO: usar "from ... import" — un "import app.services..." pisaría la variable `app`.
from app.services import aportes_marca_service as _aportes_marca  # noqa: F401,E402

# Conciliación de deuda por acta con firmas (requiere sql/zClaude-conciliacion.sql)
from app.routers.conciliacion_deuda import router as conciliacion_deuda_router, page_router as conciliacion_deuda_page_router
app.include_router(conciliacion_deuda_router)
app.include_router(conciliacion_deuda_page_router)
# Tanda 45: campaña de pronto pago (Caja y Portal/OpenPay). Apagada hasta encenderla en Parámetros.
from app.routers.pronto_pago import router as pronto_pago_router
app.include_router(pronto_pago_router)

app.include_router(legal_router)

app.include_router(asistente_router)

app.include_router(portal_pagos_router)
app.include_router(portal_admin_router)

app.include_router(comunicados_router)
app.include_router(api_notif_router)  # zClaude-97n
app.include_router(notif_page_router)  # zClaude-97o
app.include_router(asambleas_router)        # zClaude-97p
app.include_router(asambleas_page_router)   # zClaude-97p
app.include_router(asambleas_admin_router)  # zClaude-97p
app.include_router(mis_asambleas_router)    # zClaude-97p resto

app.include_router(generador_router)

app.include_router(tienda_router)
app.include_router(tienda_paginas_router)
app.include_router(cms_router)
app.include_router(cms_page_router)
app.include_router(cms_public_router)
app.include_router(catalogo_router)
app.include_router(catalogo_page_router)
app.include_router(seo_router)


# Agrega esto TEMPORALMENTE en main.py, justo después de todos los include_router:
for route in app.routes:
    if "finanzas" in str(route.path):
        print(f"RUTA REGISTRADA: {route.path}")

# --- RUTAS BASE ---
@app.get("/service-worker.js")
async def get_service_worker():
    return FileResponse("static/service-worker.js", media_type="application/javascript")

@app.get("/manifest.json")
async def get_manifest():
    return FileResponse("static/manifest.json", media_type="application/json")

@app.get("/")
async def home(request: Request):
    # 1. Obtener cookie
    token = request.cookies.get("access_token")
    current_org = getattr(request.state, "org", None)

    # 2. VALIDAR SI EL TOKEN ES DE ESTA ORGANIZACIÓN
    should_redirect = False

    if token and current_org:
        try:
            # Limpiar "Bearer " si existe
            token_clean = token.replace("Bearer ", "")
            # Decodificar sin verificar firma a fondo (solo lectura rápida)
            payload = jwt.decode(token_clean, SECRET_KEY, algorithms=[ALGORITHM])

            # ¿El token tiene el nombre de esta organización?
            token_org = payload.get("org_name")

            if token_org == current_org['name']:
                should_redirect = True
            else:
                print(f"🚫 Token de '{token_org}' no sirve en '{current_org['name']}'")
        except Exception as e:
            print(f"⚠️ Token inválido en Home: {e}")
            pass # Si falla, asumimos no logueado

    if should_redirect:
        return RedirectResponse(url="/dashboard")

    # 3. Si no redirige, mostramos contenido público

    # Caso A: Landing Page de Venta (Dominio desconocido)
    if not current_org:
        return templates.TemplateResponse("landing/resumen.html", {"request": request})

    # Caso B: Portal del Cliente (Ej: ccp-loreto.html)
    template_path = f"sites/{current_org['slug']}.html"
    if os.path.exists(os.path.join("app", "templates", template_path)):
        # zClaude-55: contenido dinámico desde BD (carrusel, comunicados, convenios,
        # capacitaciones, ambientes). En el template usar:
        #   {% for s in cms.carrusel_slides %}{{ s.imagen_url }}{% endfor %}
        # Si la BD no tiene datos, las listas llegan vacías y el home cae al hardcoded.
        cms_ctx = {
            "carrusel_slides": [],
            "comunicados":     [],
            "capacitaciones":  [],
            "convenios":       [],
            "ambientes":       [],
        }
        try:
            from app.database import SessionLocal
            from app.routers.cms import get_home_context
            db = SessionLocal()
            try:
                cms_ctx = get_home_context(db, organization_id=current_org.get('id') or 1)
            finally:
                db.close()
        except Exception as e:
            print(f"⚠️ home cms_ctx: {e}")

        return templates.TemplateResponse(template_path, {
            "request": request,
            "org": current_org,
            "theme": request.state.theme,
            "cms": cms_ctx,
        })

    # Caso C: Login por defecto
    return templates.TemplateResponse("pages/login.html", {
        "request": request, "theme": request.state.theme
    })


# RUTA EXPLÍCITA PARA EL LOGIN (Para enlazar desde el Portal)
@app.get("/login")
async def login_page(request: Request):
    # Si ya está logueado, al dashboard
    if request.cookies.get("access_token"):
        return RedirectResponse(url="/dashboard")

    #return templates.TemplateResponse("/dashboard", {
    return templates.TemplateResponse("pages/login.html", {
        "request": request,
        "theme": request.state.theme
    })

@app.get("/resumen")
async def resumen(request: Request):
    return templates.TemplateResponse("landing/resumen.html", {"request": request})

@app.get("/demo/ads")
async def demo_ads(request: Request):
    return templates.TemplateResponse("landing/demo_ads.html", {"request": request})



# ==============================================================
# Agregar RUTAS PARA TERMINOS Y POLITICAS DE PRIVACIDAD PÚBLICAS
# ==============================================================
# ============================================================
# AGREGAR a app/routers/public.py (o app/main.py)
# Rutas para páginas legales
# ============================================================

# Línea 244 - cambiar router → app
@app.get("/politica-privacidad/", response_class=HTMLResponse)
@app.get("/politica-privacidad", response_class=HTMLResponse)
async def politica_privacidad(request: Request):
    return templates.TemplateResponse("pages/politica_privacidad.html", {
        "request": request,
        "org": getattr(request.state, 'org', None),
    })

# Línea 254 - cambiar router → app
@app.get("/terminos/", response_class=HTMLResponse)
@app.get("/terminos", response_class=HTMLResponse)
async def terminos_condiciones(request: Request):
    return templates.TemplateResponse("pages/terminos.html", {
        "request": request,
        "org": getattr(request.state, 'org', None),
    })

# Tanda 22 B: páginas con inicio de sesión + rol (sin sesión → 302 a "/"; rol ajeno → 403). NUNCA caja abierta.
from fastapi import HTTPException as _T22HTTPException
from app.routers.dashboard import get_current_member as _t22_gcm
_T22_ROLES_CONSULTA = ("cajero", "secretaria", "tesorero", "admin", "sote", "decano")
_T22_ROLES_FINANZAS = ("secretaria", "tesorero", "admin", "sote", "decano")

@app.get("/admin/comprobantes")
async def admin_comprobantes(request: Request, db: Session = Depends(get_db), member=Depends(_t22_gcm)):
    if member.role not in _T22_ROLES_CONSULTA:
        raise _T22HTTPException(403, "Acceso restringido")
    org = db.query(Organization).filter(Organization.id == 1).first()
    # Tanda 22 B: la plantilla vive en pages/ (con "admin_comprobantes.html" la página daba 500)
    return templates.TemplateResponse("pages/admin_comprobantes.html", {"request": request, "org": org})

# /admin/reportes y /admin/reportes/clasico viven en admin_views.py (con guard de rol).


@app.get("/tesoreria")
async def tesoreria_page(request: Request, member=Depends(_t22_gcm)):
    if member.role not in _T22_ROLES_FINANZAS:
        raise _T22HTTPException(403, "Acceso restringido")
    return templates.TemplateResponse("dashboard_finanzas.html", {"request": request})

@app.get("/portal/inactivo")
async def portal_inactivo_page(request: Request):
     token = request.cookies.get("access_token")
     if not token:
         return RedirectResponse(url="/")
     return templates.TemplateResponse("portal_inactivo.html", {"request": request})


@app.get("/finanzas/guia")
async def guia_finanzas(request: Request):
    return templates.TemplateResponse("pages/finanzas/guia.html", {"request": request})


# GUBER2026
@app.get("/gestion2026")
async def gestion2026(request: Request):
    return FileResponse("app/templates/guber2026.html")


# VIDEOS - COMUNICACIÓN - LANZAMIENTO
@app.get("/darwin")
async def darwin(request: Request):
    return FileResponse("app/templates/darwin.html")


if os.getenv("ENVIRONMENT", "development") != "production":
    from app.routers.dev_tools import router as dev_router
    app.include_router(dev_router)

# Ambiente de prueba (debe ir AL FINAL: su middleware queda como el más externo).
# Fuera de ENVIRONMENT=sandbox no hace nada.
_sandbox.instalar(app)
_candado.instalar(app)   # tanda 20: simulador en local; en producción no hace nada