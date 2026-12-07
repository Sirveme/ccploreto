"""app/routers/mega_consultas.py — Mega Módulo de Consultas (tanda 50, etapa 1). 100 % LECTURA.

Rutas:
  GET /admin/consultas/{clave}                 página (tabla común, tema oscuro)
  GET /api/mega-consultas/{clave}/opciones     definición + listas dinámicas de filtros
  GET /api/mega-consultas/{clave}              una página de resultados (25 filas, en servidor)

Permisos: cada consulta declara sus roles (`roles_ver`). Sin sesión: la página redirige al
inicio (como el resto del sistema) y la API responde 401. Rol sin permiso: 403.
Filtros/orden fuera de la lista blanca: 400 sin ejecutar SQL.
Ninguna ruta escribe en la base (la exportación y su Auditoría llegan en las etapas 2 y 3).
"""
import logging

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import Member
from app.routers.dashboard import get_current_member
from app.services import consultas as _consultas
from app.services.consultas.motor import puede_ver
from app.utils.sesion_api import sesion_api
from app.utils.templates import templates

logger = logging.getLogger(__name__)

router = APIRouter(tags=["mega-consultas"])


def _consulta_o_404(clave: str):
    c = _consultas.obtener(clave)
    if c is None:
        raise HTTPException(404, "Consulta inexistente")
    return c


def _exigir_ver(c, member: Member):
    if not puede_ver(c, getattr(member, "role", None)):
        raise HTTPException(403, "Tu rol no puede ver esta consulta")


def _crudos(request: Request) -> dict:
    """Parámetros de la URL como dict: un valor -> str; repetidos (?estado=a&estado=b) -> list."""
    out = {}
    for k in request.query_params.keys():
        vals = request.query_params.getlist(k)
        out[k] = vals if len(vals) > 1 else vals[0]
    return out


def _org(member: Member) -> int:
    return int(getattr(member, "organization_id", None) or 1)


@router.get("/admin/consultas/{clave}", response_class=HTMLResponse)
async def pagina_consulta(clave: str, request: Request,
                          member: Member = Depends(get_current_member),
                          db: Session = Depends(get_db)):
    c = _consulta_o_404(clave)
    _exigir_ver(c, member)
    return templates.TemplateResponse("pages/admin/consultas_tabla.html", {
        "request": request,
        "clave": c.clave,
        "titulo": c.titulo,
        "descripcion": c.descripcion,
        "role": member.role,
        # Volver: el cajero no entra al techo de Reportes; vuelve a Caja.
        "volver": "/caja" if member.role == "cajero" else "/admin/reportes",
    })


@router.get("/api/mega-consultas/{clave}/opciones")
async def opciones_consulta(clave: str, request: Request,
                            member: Member = Depends(sesion_api),
                            db: Session = Depends(get_db)):
    c = _consulta_o_404(clave)
    _exigir_ver(c, member)
    try:
        return _consultas.opciones(clave, db, _org(member), _crudos(request))
    finally:
        db.rollback()      # solo lectura: no deja nada abierto


@router.get("/api/mega-consultas/{clave}")
async def datos_consulta(clave: str, request: Request,
                         member: Member = Depends(sesion_api),
                         db: Session = Depends(get_db)):
    c = _consulta_o_404(clave)
    _exigir_ver(c, member)
    try:
        return _consultas.ejecutar(clave, db, _org(member), _crudos(request))
    except ValueError as e:
        raise HTTPException(400, str(e))
    finally:
        db.rollback()      # solo lectura: no deja nada abierto
