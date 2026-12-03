"""
app/routers/pronto_pago.py — Tanda 45: campaña de pronto pago (ver app/services/pronto_pago_service.py).

  Caja (cajero/admin/sote):
    GET  /api/pronto-pago/estado/{colegiado_id}   aviso y meses disponibles (también tesorero/decano/secretaria: solo ver)
    POST /api/pronto-pago/preparar                {colegiado_id, meses} → ids de las cuotas al precio neto, para el cobro
  Portal (el propio colegiado; se paga solo con OpenPay):
    GET  /api/pronto-pago/mi-estado
    POST /api/pronto-pago/mi-preparar             {meses} → ids para /pagos/openpay/iniciar (flujo de deudas)
  Tanda 48: con «exigir el año completo» = Sí, «meses» puede omitirse (= el paquete completo); cualquier otro número que no
  sea el paquete completo → 409.
"""
from fastapi import APIRouter, Body, Depends, HTTPException
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import Colegiado, Member
from app.services import pronto_pago_service as svc
from app.utils.sesion_api import exigir_roles, sesion_api

router = APIRouter(prefix="/api/pronto-pago", tags=["pronto-pago"])


def _colegiado(db: Session, colegiado_id: int) -> Colegiado:
    col = db.query(Colegiado).filter(Colegiado.id == colegiado_id).first()
    if not col:
        raise HTTPException(404, "Colegiado no encontrado")
    return col


def _mi_colegiado(db: Session, member: Member) -> Colegiado:
    col = db.query(Colegiado).filter(Colegiado.member_id == member.id).first()
    if not col:
        raise HTTPException(404, "Tu usuario no está vinculado a un colegiado")
    return col


def _salida_estado(e: dict) -> dict:
    # Para la pantalla: sin los objetos internos; los meses solo con lo necesario.
    return {k: v for k, v in e.items() if k != "meses"} | {
        "meses": [{"periodo": m["periodo"], "etiqueta": m["etiqueta"], "estado": m["estado"], "deuda_id": m.get("deuda_id")}
                  for m in e.get("meses") or []]}


@router.get("/estado/{colegiado_id}")
def estado_caja(colegiado_id: int, db: Session = Depends(get_db),
                member: Member = Depends(exigir_roles(*svc.ROLES_CONSULTA))):
    return _salida_estado(svc.estado(db, _colegiado(db, colegiado_id)))


@router.post("/preparar")
def preparar_caja(payload: dict = Body(...), db: Session = Depends(get_db),
                  member: Member = Depends(exigir_roles(*svc.ROLES_CAJA,
                                                        mensaje="Tu rol no puede cobrar en Caja"))):
    col = _colegiado(db, int(payload.get("colegiado_id") or 0))
    try:
        r = svc.preparar(db, col, payload.get("meses"), actor_user_id=member.user_id, actor_rol=member.role, canal="caja")
    except ValueError as e:
        db.rollback()
        raise HTTPException(409, str(e))
    db.commit()
    return r


@router.get("/mi-estado")
def mi_estado(db: Session = Depends(get_db), member: Member = Depends(sesion_api)):
    col = db.query(Colegiado).filter(Colegiado.member_id == member.id).first()
    if not col:
        return {"disponible": False, "motivo": None, "pct": 0}
    return _salida_estado(svc.estado(db, col))


@router.post("/mi-preparar")
def mi_preparar(payload: dict = Body(...), db: Session = Depends(get_db), member: Member = Depends(sesion_api)):
    col = _mi_colegiado(db, member)
    try:
        r = svc.preparar(db, col, payload.get("meses"), actor_user_id=member.user_id, actor_rol=member.role,
                         canal="portal_openpay")
    except ValueError as e:
        db.rollback()
        raise HTTPException(409, str(e))
    db.commit()
    return r
