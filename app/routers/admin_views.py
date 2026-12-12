"""
Router: Vistas Admin (HTML)
"""

from fastapi import APIRouter, Depends, Request, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from app.utils.templates import templates
from sqlalchemy.orm import Session
from sqlalchemy import func, text

from app.database import get_db
from app.models import Organization, Colegiado, Payment, Member
from app.routers.dashboard import get_current_member  # <-- Importar de dashboard

router = APIRouter(tags=["admin-views"])


@router.get("/admin", response_class=HTMLResponse)
async def admin_home_page(
    request: Request,
    member: Member = Depends(get_current_member),
    db: Session = Depends(get_db),
):
    """Panel principal del Administrador: home_admin.html con las 3 tarjetas.
    (Antes /admin caía en admin_config_page → admin-config.html; se separó.)"""
    org = getattr(request.state, 'org', None)
    if not org:
        org_obj = db.query(Organization).filter(
            Organization.id == member.organization_id
        ).first()
        org = {
            "id": org_obj.id,
            "name": org_obj.name,
            "slug": org_obj.slug,
            "config": org_obj.config or {},
        } if org_obj else None

    # Contexto compatible con home_admin.html (user.user.name, user.organization.name).
    # profiles=[] → el selector de perfiles no se renderiza (no requiere user.id).
    user_ctx = {
        "user": {"name": member.user.name if member.user else "Admin"},
        "organization": {"name": org["name"] if org else ""},
    }
    # Contador de solicitudes de pago externo PENDIENTES (para la tarjeta). Tolerante:
    # si la tabla no existiera aún, cae a 0 sin romper el panel.
    pagos_ext_pendientes = 0
    try:
        pagos_ext_pendientes = db.execute(text(
            "SELECT count(*) FROM solicitud_pago_externo "
            "WHERE organization_id = :o AND estado = 'pendiente'"
        ), {"o": member.organization_id}).scalar() or 0
    except Exception:
        pagos_ext_pendientes = 0

    return templates.TemplateResponse("pages/admin/home_admin.html", {
        "request": request,
        "user": user_ctx,
        "profiles": [],
        "pagos_ext_pendientes": pagos_ext_pendientes,
        # Tarjeta «Cuentas del personal y soporte» (/sote): solo admin.
        "es_admin": member.role == "admin",
    })


@router.get("/admin/parametros", response_class=HTMLResponse)
async def admin_parametros_page(
    request: Request,
    member: Member = Depends(get_current_member),
    db: Session = Depends(get_db),
):
    """Panel de Parámetros del Sistema. Sección Fraccionamiento.
    TEMPORAL: 'sote' (mantenedor) accede igual que 'admin' durante el desarrollo;
    revertir a solo 'admin' al cerrar el módulo."""
    if member.role not in ("admin", "sote"):
        raise HTTPException(403, "Acceso restringido a administración")
    return templates.TemplateResponse("pages/admin/parametros_admin.html", {
        "request": request,
    })


@router.get("/admin/reportes", response_class=HTMLResponse)
async def admin_reportes_techo(
    request: Request,
    member: Member = Depends(get_current_member),
    db: Session = Depends(get_db),
):
    """Techo del Mega Módulo de Consultas/Reportes/Descargas (landing por dominios).
    Rol (1-A): admin + secretaría + directivos (decano, tesorero); sote = mantenedor.
    NO incluye cajero ni emisor_carnes. Abrir la PUERTA del techo no cambia el guard
    interno de cada reporte: Ventas sigue admin+secretaría, clásico igual, Aportes con
    su propio guard (admin/decano/tesorero/sote). Un rol sin permiso al reporte ve la
    tarjeta pero recibe el 403 normal al abrirlo (no un error feo del sistema)."""
    if member.role not in ("admin", "secretaria", "decano", "tesorero", "sote"):
        raise HTTPException(403, "Acceso restringido a administración/secretaría/directivos")
    return templates.TemplateResponse("pages/admin/reportes_techo.html", {"request": request})


@router.get("/admin/reportes/clasico", response_class=HTMLResponse)
async def admin_reportes_clasico(
    request: Request,
    member: Member = Depends(get_current_member),
    db: Session = Depends(get_db),
):
    """Pantalla clásica (Registro de Ventas 14.1 SUNAT / Reporte de Caja / Resumen Mensual).
    Se conserva tal cual; se llega desde el techo. Se pasa org para el título correcto."""
    if member.role not in ("admin", "secretaria", "sote", "tesorero", "decano"):   # tanda 23: + tesorero, decano (lectura)
        raise HTTPException(403, "Acceso restringido a administración/secretaría")
    org = getattr(request.state, "org", None)
    return templates.TemplateResponse("pages/reportes.html", {
        "request": request,
        "user": {"organization": {"name": (org or {}).get("name", "CCPL")}} if org else None,
    })


@router.get("/admin/reportes/ventas", response_class=HTMLResponse)
async def admin_reporte_ventas_page(
    request: Request,
    member: Member = Depends(get_current_member),
    db: Session = Depends(get_db),
):
    """Reporte de Ventas por Rango (módulo piloto Consultas/Reportes). 100% lectura.
    Rol: admin + secretaría (D5); sote = mantenedor. NO cajero (ya tiene su reporte del día)."""
    if member.role not in ("admin", "secretaria", "sote", "tesorero", "decano"):   # tanda 23: + tesorero, decano (lectura)
        raise HTTPException(403, "Acceso restringido a administración/secretaría")
    return templates.TemplateResponse("pages/admin/reporte_ventas.html", {
        "request": request,
        "role": member.role,
    })


@router.get("/admin/reportes/colegiados", response_class=HTMLResponse)
async def admin_reporte_colegiados_page(
    request: Request,
    member: Member = Depends(get_current_member),
    db: Session = Depends(get_db),
):
    """Dominio Colegiados — padrón vivo (composición + lista filtrable + export). 100% lectura.
    Guard = el del techo: admin + secretaría + directivos (decano, tesorero); sote = mantenedor.
    Independiente de Aportes Junta; no toca la condición de nadie."""
    if member.role not in ("admin", "secretaria", "decano", "tesorero", "sote"):
        raise HTTPException(403, "Acceso restringido a administración/secretaría/directivos")
    return templates.TemplateResponse("pages/admin/reporte_colegiados.html", {
        "request": request,
        "role": member.role,
    })


@router.get("/admin/reportes/fraccionamientos", response_class=HTMLResponse)
async def admin_reporte_fraccionamientos_page(
    request: Request,
    member: Member = Depends(get_current_member),
    db: Session = Depends(get_db),
):
    """Dominio Fraccionamientos (tanda 12) — fraccionables, perdidos, refinanciar, atrasados. 100% lectura."""
    if member.role not in ("admin", "secretaria", "decano", "tesorero", "sote"):
        raise HTTPException(403, "Acceso restringido a administración/secretaría/directivos")
    return templates.TemplateResponse("pages/admin/reporte_fraccionamientos.html", {
        "request": request,
        "role": member.role,
    })


@router.get("/admin/config", response_class=HTMLResponse)
async def admin_config_page(
    request: Request,
    member: Member = Depends(get_current_member),  # <-- Usar la dependencia
    db: Session = Depends(get_db)
):
    """Panel de configuración del colegio"""
    
    # Org desde el middleware
    org = getattr(request.state, 'org', None)
    if not org:
        org_obj = db.query(Organization).filter(
            Organization.id == member.organization_id
        ).first()
        org = {
            "id": org_obj.id,
            "name": org_obj.name,
            "slug": org_obj.slug,
            "config": org_obj.config or {}
        } if org_obj else None
    
    config = org.get("config", {}) if org else {}
    
    # Stats rápidas
    stats = {"total_colegiados": 0, "habiles": 0, "morosos": 0, "pagos_pendientes": 0}
    org_id = org.get("id") if org else member.organization_id
    
    if org_id:
        total = db.query(func.count(Colegiado.id)).filter(
            Colegiado.organization_id == org_id
        ).scalar() or 0
        
        habiles = db.query(func.count(Colegiado.id)).filter(
            Colegiado.organization_id == org_id,
            Colegiado.condicion == 'habil'
        ).scalar() or 0
        
        pendientes = db.query(func.count(Payment.id)).filter(
            Payment.organization_id == org_id,
            Payment.status == 'review'
        ).scalar() or 0
        
        stats = {
            "total_colegiados": total,
            "habiles": habiles,
            "morosos": total - habiles,
            "porcentaje_habiles": round(habiles / total * 100, 1) if total > 0 else 0,
            "pagos_pendientes": pendientes
        }
    
    return templates.TemplateResponse(
    "pages/admin/admin-config.html",
    {
        "request": request,
        "user": {
            "id": member.id,
            "name": member.user.name if member.user else "Admin",
            "role": member.role
        },
        "org": org,
        "config": config,
        "stats": stats
    }
)


# Tanda 27 — Acuerdo 007: pendientes y fallidos (lista para admin y tesorero; sote = mantenedor)
@router.get("/admin/acuerdo-007", response_class=HTMLResponse)
async def admin_acuerdo007_page(
    request: Request,
    member: Member = Depends(get_current_member),
    db: Session = Depends(get_db),
):
    if member.role not in ("admin", "tesorero", "sote"):
        raise HTTPException(403, "Acceso restringido a administración y tesorería")
    return templates.TemplateResponse("pages/admin/acuerdo007.html", {"request": request, "role": member.role})


# ════════════════════════════════════════════════════════════════════════════
# Tanda 32 — «Posibles vitalicios» (solo consulta). La declaración sigue siendo MANUAL; no condona nada.
# ════════════════════════════════════════════════════════════════════════════
from app.utils.sesion_api import exigir_roles as _t32_exigir_roles

_T32_ROLES = ("admin", "sote", "decano")


@router.get("/admin/vitalicios", response_class=HTMLResponse)
async def admin_vitalicios_page(
    request: Request,
    member: Member = Depends(get_current_member),
):
    if member.role not in _T32_ROLES:
        raise HTTPException(403, "Acceso restringido a administración, soporte y decanato")
    return templates.TemplateResponse("pages/admin/vitalicios.html", {"request": request, "role": member.role})


@router.get("/api/vitalicios/posibles")
def api_posibles_vitalicios(
    criterio: str = None,
    member: Member = Depends(_t32_exigir_roles(*_T32_ROLES)),
    db: Session = Depends(get_db),
):
    from app.services.vitalicio_service import posibles_vitalicios
    return posibles_vitalicios(db, member.organization_id or 1, criterio=criterio)


@router.get("/api/vitalicios/posibles.csv")
def api_posibles_vitalicios_csv(
    criterio: str = None,
    member: Member = Depends(_t32_exigir_roles(*_T32_ROLES)),
    db: Session = Depends(get_db),
):
    from fastapi.responses import Response
    from app.services.vitalicio_service import csv_posibles, posibles_vitalicios
    datos = posibles_vitalicios(db, member.organization_id or 1, criterio=criterio)
    return Response(content=("﻿" + csv_posibles(datos)).encode("utf-8"), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="posibles_vitalicios_%s.csv"' % datos["hoy"]})
