"""
app/routers/secretaria.py
Endpoints para panel de secretaria — actualización rápida de pagos.
Rutas:
  GET  /api/secretaria/buscar-colegiado  -> busca por matrícula/DNI/nombre
  GET  /api/secretaria/deudas/{id}       -> deudas pendientes del colegiado
  POST /api/secretaria/registrar-pago    -> marca deudas pagadas + actualiza condición
  GET  /secretaria                       -> página HTML del panel
"""
from datetime import datetime, timezone, timedelta, date
from typing import Optional, List, Dict
from decimal import Decimal
import logging

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Body, UploadFile, File
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session
from sqlalchemy import or_, func, text
from pydantic import BaseModel, Field

from app.database import get_db
from app.models import (
    Colegiado, Payment, Member, Organization, ConfiguracionFacturacion,
    Comprobante,
)
from app.models_debt_management import Debt, Fraccionamiento, FraccionamientoCuota
from app.utils.deuda_fracc_filtro import excluir_absorbidas_por_fracc_activo
from app.models_audit_finanzas import log_audit_finanzas, AuditLogFinanzas
from app.routers.dashboard import get_current_member
from app.utils.templates import templates
from app.services.evaluar_habilidad import sincronizar_condicion
from app.services.facturacion import FacturacionService
from app.utils.notas_pago import descripcion_legible, mapa_deudas_para_notas, conceptos_detalle
from app.utils.habilidad_fecha import fecha_habilidad, fin_de_mes, fmt_habilidad, vence_hasta  # tanda 8
from app.utils.sesion_api import exigir_roles  # tanda 14: pérdida solo admin/sote

logger = logging.getLogger(__name__)

PERU_TZ = timezone(timedelta(hours=-5))


def a_lima(dt, fmt: str = "%d/%m/%Y %H:%M"):
    """Convierte un datetime a hora Lima (UTC-5) y formatea para frontend."""
    if dt is None:
        return None
    if getattr(dt, "tzinfo", None) is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(PERU_TZ).strftime(fmt)


ROLES_SECRETARIA = ("secretaria", "cajero", "tesorero", "admin", "sote")
# Tanda 14: declarar la pérdida de un fraccionamiento solo lo hace el Administrador (y Soporte).
# Refinanciar sigue con ROLES_SECRETARIA (incluye cajero).
ROLES_PERDIDA = ("admin", "sote")
MSG_SOLO_ADMIN_PERDIDA = ("Declarar la pérdida de un fraccionamiento lo hace solo el Administrador. "
                          "Si el caso lo amerita, avísele para que lo revise.")

# ============================================================
# ROUTER API
# ============================================================
router = APIRouter(prefix="/api/secretaria", tags=["Secretaria"])

# Router para la página HTML (sin prefix)
page_router = APIRouter(tags=["Secretaria"])


def require_secretaria(current_member: Member = Depends(get_current_member)):
    if current_member.role not in ROLES_SECRETARIA:
        raise HTTPException(status_code=403, detail="Acceso restringido")
    return current_member


def require_sote(current_member: Member = Depends(get_current_member)):
    """Herramientas de migración/soporte (importadores masivos). Solo Duilio (SOTE)."""
    if current_member.role != "sote":
        raise HTTPException(status_code=403, detail="Solo SOTE (herramienta de migración/soporte)")
    return current_member


def require_gestion(current_member: Member = Depends(get_current_member)):
    """Decisiones de gestión (condonar — zona Acuerdo 007). admin/tesorero/sote."""
    if current_member.role not in ("admin", "tesorero", "sote"):
        raise HTTPException(status_code=403, detail="Solo gestión (admin/tesorero) puede condonar")
    return current_member


def require_correccion(current_member: Member = Depends(get_current_member)):
    """Correcciones de dinero (revertir pago / editar deuda-pago-fracc). admin/sote."""
    if current_member.role not in ("admin", "sote"):
        raise HTTPException(status_code=403, detail="Solo admin/sote pueden revertir/editar")
    return current_member


# ============================================================
# SCHEMAS
# ============================================================

class BuscarColegiadoResponse(BaseModel):
    id: int
    dni: str
    codigo_matricula: Optional[str] = None
    apellidos_nombres: str
    email: Optional[str] = None
    telefono: Optional[str] = None
    condicion: Optional[str] = None
    habilidad_vence: Optional[str] = None
    total_deuda: float = 0
    deudas_pendientes: int = 0

    class Config:
        from_attributes = True


class DeudaResponse(BaseModel):
    id: int
    concepto: Optional[str] = None
    periodo: Optional[str] = None
    monto: float
    monto_pagado: float = 0
    saldo: float = 0
    fecha_vencimiento: Optional[str] = None
    estado: str
    debt_type: Optional[str] = None

    class Config:
        from_attributes = True


class RegistrarPagoRequest(BaseModel):
    colegiado_id: int
    deuda_ids: List[int]
    metodo_pago: str = "yape"
    nro_operacion: Optional[str] = None
    fecha_pago: Optional[str] = None
    nota: Optional[str] = None
    monto_pagado: Optional[float] = None  # Pago parcial (solo válido para 1 sola deuda)
    emitir_comprobante: bool = False
    tipo_comprobante: str = "03"
    forzar_condicion: Optional[str] = None  # null | "habil" | "inhabil"
    habilidad_vence: Optional[str] = None   # "2026-12-31"


class RegistrarPagoResponse(BaseModel):
    success: bool
    mensaje: str
    payment_id: Optional[int] = None
    deudas_actualizadas: int = 0
    total_pagado: float = 0
    nueva_condicion: Optional[str] = None
    habilidad_vence: Optional[str] = None
    nota_habilidad: Optional[str] = None
    comprobante_emitido: Optional[bool] = None
    comprobante_numero: Optional[str] = None
    comprobante_pdf: Optional[str] = None
    comprobante_mensaje: Optional[str] = None


# ============================================================
# PÁGINA HTML
# ============================================================

@page_router.get("/secretaria", response_class=HTMLResponse)
async def panel_secretaria(
    request: Request,
    current_member: Member = Depends(require_secretaria),
):
    return templates.TemplateResponse("pages/secretaria.html", {
        "request": request,
        "user_role": current_member.role,
    })


# ============================================================
# ENDPOINTS API
# ============================================================

@router.get("/buscar-colegiado")
async def buscar_colegiado(
    q: str = Query(..., min_length=2, description="DNI, matrícula o nombre"),
    db: Session = Depends(get_db),
    current_member: Member = Depends(require_secretaria),
):
    """Busca colegiados por DNI, código de matrícula o nombre."""
    # Tanda 30: buscador ÚNICO (matrícula con cualquier prefijo, DNI y nombre parciales).
    from app.services.buscador_colegiado import buscar_colegiados
    colegiados = buscar_colegiados(db, q, limit=20)

    # Tanda 9: la deuda del buscador es LA misma que la ficha y la habilidad
    # (deuda_total_colegiado). Antes sumaba el monto ORIGINAL de toda deuda pendiente,
    # incluidas las absorbidas por un plan, y no contaba el saldo del plan.
    from app.services.conciliacion_deuda_service import _detalle_deuda
    resultados = []
    for col in colegiados:
        _det = _detalle_deuda(db, col.id, col.organization_id or 1)
        _n = len(_det["deuda_ids"]) + (1 if _det.get("plan_activo") else 0)

        resultados.append(BuscarColegiadoResponse(
            id=col.id,
            dni=col.dni or "",
            codigo_matricula=col.codigo_matricula or "",
            apellidos_nombres=col.apellidos_nombres or "",
            email=col.email,
            telefono=col.telefono,
            condicion=col.condicion,
            habilidad_vence=fmt_habilidad(col.habilidad_vence) if col.habilidad_vence else None,
            total_deuda=float(_det["total"] or 0),
            deudas_pendientes=_n,
        ))

    return resultados


@router.get("/deudas/{colegiado_id}")
async def obtener_deudas(
    colegiado_id: int,
    db: Session = Depends(get_db),
    current_member: Member = Depends(require_secretaria),
):
    """Obtiene las deudas pendientes de un colegiado."""
    colegiado = db.query(Colegiado).filter(Colegiado.id == colegiado_id).first()
    if not colegiado:
        raise HTTPException(404, detail="Colegiado no encontrado")

    deudas = db.query(Debt).filter(
        Debt.colegiado_id == colegiado_id,
        Debt.status.in_(["pending", "partial"]),
        excluir_absorbidas_por_fracc_activo(),   # fix doble conteo fracc
    ).order_by(Debt.periodo.asc()).all()

    resultado = []
    for d in deudas:
        monto = float(d.amount or 0)
        saldo = float(d.balance or 0)
        resultado.append(DeudaResponse(
            id=d.id,
            concepto=d.concept or "Cuota",
            periodo=str(d.periodo) if d.periodo else None,
            monto=monto,
            monto_pagado=monto - saldo,
            saldo=saldo,
            fecha_vencimiento=d.due_date.strftime("%d/%m/%Y") if d.due_date else None,
            estado=d.status,
            debt_type=d.debt_type,
        ))

    return {
        "colegiado": {
            "id": colegiado.id,
            "dni": colegiado.dni,
            "codigo_matricula": colegiado.codigo_matricula,
            "apellidos_nombres": colegiado.apellidos_nombres,
            "condicion": colegiado.condicion,
            "habilidad_vence": fmt_habilidad(colegiado.habilidad_vence) if colegiado.habilidad_vence else None,
        },
        "deudas": resultado,
        "total_deuda": sum(d.saldo for d in resultado),
    }


MESES_NOMBRE = {
    1: "Enero", 2: "Febrero", 3: "Marzo", 4: "Abril",
    5: "Mayo", 6: "Junio", 7: "Julio", 8: "Agosto",
    9: "Septiembre", 10: "Octubre", 11: "Noviembre", 12: "Diciembre",
}


@router.get("/deudas-completas/{colegiado_id}")
async def deudas_completas(
    colegiado_id: int,
    db: Session = Depends(get_db),
    current_member: Member = Depends(require_secretaria),
):
    """
    Retorna TODAS las deudas del colegiado separadas en dos grupos:
    - hasta_2025: deudas con periodo <= '2025-12'
    - anio_2026: deudas con periodo >= '2026-01' (incluye virtuales para meses sin deuda)
    """
    colegiado = db.query(Colegiado).filter(Colegiado.id == colegiado_id).first()
    if not colegiado:
        raise HTTPException(404, detail="Colegiado no encontrado")

    # Todas las deudas (excluir condonada/compensada ya resueltas)
    # Tanda 33: las ANULADAS o REEMPLAZADAS no van en «2026» ni en «Hasta 2025»: solo en Auditoría
    # (/api/secretaria/anuladas/{id}, con la nota «Reemplazada por …»). No se borra ni modifica nada.
    deudas = db.query(Debt).filter(
        Debt.colegiado_id == colegiado_id,
        ~Debt.estado_gestion.in_(["compensada"]),
        ~Debt.status.in_(T33_STATUS_ANULADA),
        ~func.coalesce(Debt.estado_gestion, "").in_(T33_GESTION_ANULADA),
    ).order_by(Debt.periodo.asc()).all()

    # ── Último log de audit_log_finanzas por deuda (una sola query) ──
    deuda_ids = [d.id for d in deudas if d.id]
    ultimo_log_por_deuda: Dict[int, AuditLogFinanzas] = {}
    if deuda_ids:
        try:
            logs = (
                db.query(AuditLogFinanzas)
                .filter(
                    AuditLogFinanzas.entidad_tipo == "debts",
                    AuditLogFinanzas.entidad_id.in_(deuda_ids),
                )
                .order_by(AuditLogFinanzas.created_at.desc())
                .all()
            )
            for log in logs:
                if log.entidad_id not in ultimo_log_por_deuda:
                    ultimo_log_por_deuda[log.entidad_id] = log
        except Exception as e:
            logger.warning("Error consultando audit_log_finanzas para deudas: %s", e)

    def _ultimo_cambio_dict(deuda_id):
        log = ultimo_log_por_deuda.get(deuda_id)
        if not log:
            return None
        detalle = log.detalle or {}
        motivo = detalle.get("motivo") if isinstance(detalle, dict) else None
        if not motivo:
            return None
        return {
            "motivo": motivo,
            "usuario": log.actor_nombre or (f"user#{log.actor_id}" if log.actor_id else None),
            "fecha": a_lima(log.created_at),
        }

    hasta_2025 = []
    anio_2026 = {}
    extras_2026 = []  # deudas del año 2026 que NO encajan en uno de los 12 slots mensuales

    import re as _re_periodo
    _RX_YYYY_MM = _re_periodo.compile(r"^(\d{4})-(\d{2})$")
    _RX_YYYY_PREFIX = _re_periodo.compile(r"^(\d{4})")

    def _anio_de_deuda(d) -> Optional[str]:
        """Extrae el año (YYYY) de una deuda usando periodo, due_date, fecha_generacion o created_at."""
        per = str(d.periodo or "")
        m = _RX_YYYY_PREFIX.match(per)
        if m:
            return m.group(1)
        for f in (d.due_date, d.fecha_generacion, d.created_at):
            if f:
                return str(f.year)
        return None

    _t35_mes = datetime.now(PERU_TZ).strftime("%Y-%m")
    _t35_planes = {r.id: r.numero_solicitud for r in db.query(Fraccionamiento.id, Fraccionamiento.numero_solicitud)
                   .filter(Fraccionamiento.colegiado_id == colegiado_id).all()}
    for d in deudas:
        item = {
            "id": d.id,
            "gestion_texto": ("Incluida en el plan %s" % (_t35_planes.get(d.fraccionamiento_id) or "")
                              if (d.estado_gestion or "") == "fraccionada" and d.fraccionamiento_id else
                              ("Por vencer" if (d.debt_type or "") == "cuota_ordinaria" and d.status in ("pending", "partial")
                               and _RX_YYYY_MM.match(str(d.periodo or "")) and str(d.periodo) >= _t35_mes else None)),   # tanda 35
            "concept": d.concept or "Cuota",
            "period_label": d.period_label or (str(d.periodo) if d.periodo else ""),
            "periodo": str(d.periodo) if d.periodo else "",
            "amount": float(d.amount or 0),
            "balance": float(d.balance or 0),
            "status": d.status,
            "estado_gestion": d.estado_gestion or "vigente",
            "debt_type": d.debt_type or "cuota_ordinaria",
            "fraccionamiento_id": d.fraccionamiento_id,
            "ultimo_cambio": _ultimo_cambio_dict(d.id),
        }

        periodo = str(d.periodo or "")
        m = _RX_YYYY_MM.match(periodo)
        # Tanda 13: solo las cuotas ORDINARIAS ocupan una fila de mes. Otras deudas con periodo AAAA-MM
        # (p. ej. «Saldo por pérdida de fraccionamiento FRACC-…», que nace con el mes de la pérdida) iban
        # a la fila de ese mes y TAPABAN la cuota ordinaria; ahora van a «Otros 2026» con su nombre completo.
        # Las cuotas espejo de los planes (debt_type 'fraccionamiento') NO van a la ficha de deudas: tapaban
        # la cuota ordinaria del mes; se ven en la pestaña «Fraccionamientos» (decisión de Duilio, tanda 13).
        if (d.debt_type or "") == "fraccionamiento":
            continue
        if m and m.group(1) == "2026" and (d.debt_type or "cuota_ordinaria") == "cuota_ordinaria":
            anio_2026[periodo] = item
            continue

        anio = _anio_de_deuda(d)
        if anio == "2026":
            extras_2026.append(item)
        else:
            hasta_2025.append(item)

    # Generar filas virtuales para meses 2026 sin deuda
    anio_2026_lista = []
    for mes in range(1, 13):
        periodo_key = f"2026-{mes:02d}"
        if periodo_key in anio_2026:
            anio_2026_lista.append(anio_2026[periodo_key])
        else:
            anio_2026_lista.append({
                "id": None,
                "concept": f"Cuota Ordinaria {MESES_NOMBRE[mes]} 2026",
                "period_label": f"{MESES_NOMBRE[mes]} 2026",
                "periodo": periodo_key,
                "amount": 0,
                "balance": 0,
                "status": "no_generada",
                "estado_gestion": "no_generada",
                "debt_type": "cuota_ordinaria",
            })

    return {
        "colegiado": {
            "id": colegiado.id,
            "dni": colegiado.dni,
            "codigo_matricula": colegiado.codigo_matricula,
            "apellidos_nombres": colegiado.apellidos_nombres,
            "condicion": colegiado.condicion,
            "habilidad_vence": fmt_habilidad(colegiado.habilidad_vence) if colegiado.habilidad_vence else None,
        },
        "hasta_2025": hasta_2025,
        "anio_2026": anio_2026_lista,
        "extras_2026": extras_2026,
        # Tanda 13: con plan activo, la ficha avisa arriba de la grilla (sus cuotas están en «Fraccionamientos»).
        "tiene_plan_activo": db.query(Fraccionamiento.id).filter(
            Fraccionamiento.colegiado_id == colegiado.id, Fraccionamiento.estado == "activo").first() is not None,
        # Tanda 34: propuesta pendiente de la inicial (aviso en la ficha; la deuda total no suma la inicial).
        "propuesta": _t34_info_propuesta(db, colegiado.id),
    }


def _t34_info_propuesta(db, colegiado_id):
    from app.services.fraccionamiento_propuesta import info_colegiado
    try:
        return info_colegiado(db, colegiado_id)
    except Exception as e:
        logger.warning("No se pudo leer la propuesta del colegiado %s: %s", colegiado_id, e)
        return None


# ════════════════════════════════════════════════════════════════════════════
# Tanda 34 — Propuestas de fraccionamiento: lista y botón «Activar plan» (cuando la inicial ya está pagada)
# ════════════════════════════════════════════════════════════════════════════
_T34_ROLES = ("cajero", "secretaria", "tesorero", "admin", "sote")


@router.get("/propuestas")
async def t34_listar_propuestas(member: Member = Depends(exigir_roles(*_T34_ROLES)), db: Session = Depends(get_db)):
    from app.services.fraccionamiento_propuesta import listar
    return {"propuestas": listar(db, member.organization_id or 1)}


@router.get("/propuestas/colegiado/{colegiado_id}")
async def t34_propuesta_colegiado(colegiado_id: int, member: Member = Depends(exigir_roles(*_T34_ROLES, "decano")),
                                  db: Session = Depends(get_db)):
    """Aviso de la ficha (Caja y Secretaría): propuesta pendiente de la inicial del colegiado, o null."""
    return {"propuesta": _t34_info_propuesta(db, colegiado_id)}


@router.post("/propuestas/{fracc_id}/activar")
async def t34_activar_propuesta(fracc_id: int, member: Member = Depends(exigir_roles(*_T34_ROLES)),
                                db: Session = Depends(get_db)):
    from app.services.fraccionamiento_propuesta import activar
    r = activar(db, fracc_id, member.user_id, origen="botón")
    if not r.get("ok") and r.get("estado") in ("sin_inicial", "sin_aprobacion", "fallido", "ocupado_o_inexistente"):
        raise HTTPException(409, r.get("mensaje"))
    return r


@router.post("/registrar-pago", response_model=RegistrarPagoResponse)
async def registrar_pago(
    pago: RegistrarPagoRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_member: Member = Depends(require_secretaria),
):
    """
    Registra pagos reportados por WhatsApp/transferencia SIN sesión de caja.
    1. Valida que las deudas pertenecen al colegiado y están pending
    2. Crea Payment con status='approved'
    3. Marca deudas como paid, balance=0
    4. Llama sincronizar_condicion para recalcular condición
    5. Si emitir_comprobante=true: emite comprobante vía FacturacionService
    6. Retorna resumen
    """
    ahora = datetime.now(PERU_TZ)

    org = db.query(Organization).first()
    if not org:
        raise HTTPException(500, detail="Sin organización configurada")

    colegiado = db.query(Colegiado).filter(
        Colegiado.id == pago.colegiado_id
    ).first()
    if not colegiado:
        raise HTTPException(404, detail="Colegiado no encontrado")

    # ── Validar deudas ──
    if not pago.deuda_ids:
        raise HTTPException(400, detail="Debe seleccionar al menos una deuda")

    deudas = db.query(Debt).filter(
        Debt.id.in_(pago.deuda_ids),
        Debt.colegiado_id == pago.colegiado_id,
        Debt.status.in_(["pending", "partial"]),
    ).all()

    if len(deudas) != len(pago.deuda_ids):
        encontradas = {d.id for d in deudas}
        faltantes = set(pago.deuda_ids) - encontradas
        raise HTTPException(
            400,
            detail=f"Deudas no válidas o ya pagadas: {list(faltantes)}"
        )

    # ── Determinar si es pago parcial (solo aceptado para 1 sola deuda) ──
    es_pago_parcial = False
    monto_parcial = None
    if pago.monto_pagado is not None:
        if len(deudas) != 1:
            raise HTTPException(
                400,
                detail="El pago parcial solo se permite para una sola deuda a la vez"
            )
        monto_parcial = float(pago.monto_pagado)
        if monto_parcial <= 0:
            raise HTTPException(400, detail="El monto pagado debe ser mayor a 0")

        saldo_actual = float(deudas[0].balance or deudas[0].amount or 0)
        if monto_parcial > saldo_actual + 0.009:
            raise HTTPException(
                400,
                detail=f"Monto (S/ {monto_parcial:.2f}) supera el saldo pendiente (S/ {saldo_actual:.2f})"
            )
        # Si es menor al saldo → parcial; si es igual o prácticamente igual → total
        if monto_parcial < saldo_actual - 0.009:
            es_pago_parcial = True

    # ── Calcular total cobrado ──
    if es_pago_parcial:
        total = monto_parcial
    else:
        total = sum(float(d.balance or d.amount or 0) for d in deudas)

    # ── Descripción del pago ──
    descripciones = [
        f"{d.concept or 'Cuota'} {d.periodo or ''}".strip()
        for d in deudas
    ]
    descripcion_pago = "; ".join(descripciones[:5])
    if len(descripciones) > 5:
        descripcion_pago += f" (+{len(descripciones) - 5} más)"
    if es_pago_parcial:
        descripcion_pago += " [PARCIAL]"

    # ── Nota completa con identificación del operador ──
    operador_dni = ""
    if current_member and current_member.user:
        operador_dni = getattr(current_member.user, "public_id", "") or ""
    # ── Fecha de pago escrita por quien registra (antes se recibía y se ignoraba) ──
    # Se guarda en payments.paid_at y en la nota. created_at sigue siendo el momento
    # del REGISTRO (no se retrocede: es la huella de cuándo se digitó).
    fecha_pago_real = None
    if pago.fecha_pago and str(pago.fecha_pago).strip():
        try:
            fecha_pago_real = datetime.strptime(str(pago.fecha_pago).strip()[:10], "%Y-%m-%d").date()
        except ValueError:
            raise HTTPException(400, detail="Fecha de pago inválida (usar AAAA-MM-DD)")
        if fecha_pago_real > ahora.date():
            raise HTTPException(400, detail="La fecha de pago no puede ser futura")

    nota_payment = f"[SECRETARIA] DNI:{operador_dni} {ahora.strftime('%d/%m/%Y %H:%M')} - {descripcion_pago}"
    if fecha_pago_real and fecha_pago_real != ahora.date():
        nota_payment += f" | Fecha de pago: {fecha_pago_real.strftime('%d/%m/%Y')}"
    if pago.nro_operacion:
        nota_payment += f" | Op: {pago.nro_operacion}"
    if pago.nota:
        nota_payment += f" | {pago.nota}"
    # Incluir IDs de deudas en notes para reconstruir en facturación
    ids_deudas = [str(d.id) for d in deudas]
    ids_str = ",".join(ids_deudas)
    nota_payment += f" [DEBT_IDS:{ids_str}]"

    # ── CREAR PAYMENT ──
    payment = Payment(
        organization_id=org.id,
        colegiado_id=pago.colegiado_id,
        amount=Decimal(str(total)),
        payment_method=pago.metodo_pago,
        operation_code=pago.nro_operacion,
        notes=nota_payment,
        status="approved",
        reviewed_at=ahora,
        reviewed_by=current_member.id,   # quién registró el pago (members.id)
    )
    db.add(payment)
    db.flush()
    # Fecha de pago real (columna payments.paid_at, no mapeada en el ORM). Si no se
    # escribió fecha, es la del registro.
    _paid_at = (datetime.combine(fecha_pago_real, datetime.min.time())
                if fecha_pago_real else ahora.replace(tzinfo=None))
    db.execute(text("UPDATE payments SET paid_at = :f WHERE id = :p"), {"f": _paid_at, "p": payment.id})

    _saldos_antes = {d.id: float(d.balance or d.amount or 0) for d in deudas}

    # ── MARCAR DEUDAS COMO PAGADAS (o parcial si aplica) ──
    if es_pago_parcial:
        deuda = deudas[0]
        saldo_actual = float(deuda.balance or deuda.amount or 0)
        nuevo_saldo = round(saldo_actual - monto_parcial, 2)
        deuda.status = "partial"
        deuda.balance = Decimal(str(nuevo_saldo))
        deuda.updated_by = current_member.user_id
        deuda.notes = (deuda.notes or "") + (
            f"\n[SECRETARIA:{operador_dni}] Pago parcial S/ {monto_parcial:.2f} "
            f"({ahora.strftime('%d/%m/%Y %H:%M')}) — saldo S/ {nuevo_saldo:.2f}"
        )
        deuda.notes = deuda.notes.strip()
    else:
        for deuda in deudas:
            deuda.status = "paid"
            deuda.balance = 0
            deuda.updated_by = current_member.user_id
            deuda.notes = (deuda.notes or "") + f"\n[SECRETARIA:{operador_dni}] Pagado {ahora.strftime('%d/%m/%Y %H:%M')}"
            deuda.notes = deuda.notes.strip()

    # ── Registro de auditoría (misma transacción que el pago) ──
    await log_audit_finanzas(
        db,
        organization_id=org.id,
        accion="registrar_pago_secretaria",
        entidad_tipo="payments",
        entidad_id=payment.id,
        current_user=current_member,
        cambios={
            "deudas": [{"id": d.id, "saldo_antes": _saldos_antes.get(d.id),
                        "saldo_despues": float(d.balance or 0), "estado": d.status} for d in deudas],
            "metodo_pago": pago.metodo_pago,
            "nro_operacion": pago.nro_operacion,
            "fecha_pago": fecha_pago_real.isoformat() if fecha_pago_real else ahora.date().isoformat(),
            "parcial": bool(es_pago_parcial),
            "con_comprobante": bool(pago.emitir_comprobante),
        },
        motivo=(pago.nota or "Pago registrado desde Secretaría")[:300],
        colegiado_id=pago.colegiado_id,
        monto=float(total),
    )

    db.commit()

    # ── EVALUAR HABILIDAD ──
    org_data = getattr(request.state, "org", None) or {}
    cambio = sincronizar_condicion(db, colegiado, org_data, origen="secretaria.registrar_pago")
    if cambio:
        db.commit()

    # ── Tanda 51: «HÁBIL HASTA» con la función única (cualquier año, sin huecos; año completo sin multas → 31/03
    #    del año siguiente; nunca acorta). Reemplaza la regla anterior de «diciembre pagado → 31/03». ──
    nota_habilidad_extra = None
    if any((getattr(d, "debt_type", None) == "cuota_ordinaria") for d in deudas):
        from app.utils.habilidad_hasta import extender_tras_pago
        _ext = extender_tras_pago(db, colegiado, ahora.date())
        if _ext.get("aplicada"):
            db.commit()
            nota_habilidad_extra = _ext["leyenda"]
            logger.info(f"SECRETARIA hábil hasta extendido para colegiado {colegiado.id}: {_ext['habil_hasta']}")

    # ── FORZAR CONDICIÓN (si se solicitó) ──
    if pago.forzar_condicion in ("habil", "inhabil"):
        colegiado.condicion = pago.forzar_condicion
        colegiado.fecha_actualizacion_condicion = ahora
        if pago.forzar_condicion == "habil" and pago.habilidad_vence:
            try:
                colegiado.habilidad_vence = vence_hasta(datetime.strptime(pago.habilidad_vence, "%Y-%m-%d").date())
            except ValueError:
                pass
        elif pago.forzar_condicion == "inhabil":
            colegiado.habilidad_vence = None
        # Tanda 51 (decisión 2): inhabilitar a mano pone la marca «inhabilitación manual»; habilitar a mano la quita.
        from app.services.evaluar_habilidad import poner_marca_manual, quitar_marca_manual
        if pago.forzar_condicion == "inhabil":
            poner_marca_manual(db, colegiado, motivo="Forzado desde Secretaría (registrar pago)",
                               actor_user_id=getattr(current_member, "user_id", None))
        else:
            quitar_marca_manual(db, colegiado, actor_user_id=getattr(current_member, "user_id", None))
        db.commit()
        logger.info(f"SECRETARIA forzó condición={pago.forzar_condicion} para colegiado {colegiado.id} por operador DNI:{operador_dni}")

    db.refresh(colegiado)
    nueva_condicion = colegiado.condicion

    # ── EMITIR COMPROBANTE ──
    comprobante_info = {}
    if pago.emitir_comprobante:
        try:
            service = FacturacionService(db, org.id)
            if service.esta_configurado():
                tipo = pago.tipo_comprobante or "03"
                resultado = await service.emitir_comprobante_por_pago(
                    payment_id=payment.id,
                    tipo=tipo,
                    sede_id="1",
                    forma_pago="contado",
                )
                logger.info(f"SECRETARIA FACTURALO RESULTADO: {resultado}")
                comprobante_info = {
                    "comprobante_emitido": resultado.get("success", False),
                    "comprobante_numero": resultado.get("numero_formato"),
                    "comprobante_pdf": resultado.get("pdf_url"),
                    "comprobante_mensaje": resultado.get("error"),
                }
            else:
                comprobante_info = {
                    "comprobante_emitido": False,
                    "comprobante_mensaje": "Facturación no configurada",
                }
        except Exception as e:
            logger.error(f"Error facturación secretaria: {e}", exc_info=True)
            comprobante_info = {
                "comprobante_emitido": False,
                "comprobante_mensaje": f"Error: {str(e)[:100]}",
            }

    mensaje_pago = (
        f"Pago parcial registrado: S/ {total:.2f} ({pago.metodo_pago})"
        if es_pago_parcial
        else f"Pago registrado: S/ {total:.2f} ({pago.metodo_pago})"
    )

    habilidad_vence_str = (
        fmt_habilidad(colegiado.habilidad_vence)
        if colegiado.habilidad_vence
        else None
    )

    return RegistrarPagoResponse(
        success=True,
        mensaje=mensaje_pago,
        payment_id=payment.id,
        deudas_actualizadas=len(deudas),
        total_pagado=total,
        nueva_condicion=nueva_condicion,
        habilidad_vence=habilidad_vence_str,
        nota_habilidad=nota_habilidad_extra,
        **comprobante_info,
    )


# ============================================================
# ACTUALIZAR CONDICIÓN (independiente de pagos)
# ============================================================

class ActualizarCondicionRequest(BaseModel):
    colegiado_id: int
    condicion: str  # "habil" | "inhabil"
    habilidad_vence: Optional[str] = None  # "2026-12-31"
    motivo: Optional[str] = None


@router.post("/actualizar-condicion")
async def actualizar_condicion(
    datos: ActualizarCondicionRequest,
    db: Session = Depends(get_db),
    current_member: Member = Depends(require_secretaria),
):
    """
    Actualiza condición de habilidad de un colegiado.
    Independiente del registro de pagos.
    """
    ahora = datetime.now(PERU_TZ)

    CONDICIONES_VALIDAS = {"habil", "inhabil", "fallecido", "vitalicio"}
    if datos.condicion not in CONDICIONES_VALIDAS:
        raise HTTPException(
            400,
            detail=f"Condición inválida. Permitidas: {sorted(CONDICIONES_VALIDAS)}",
        )
    motivo = (datos.motivo or "").strip()
    if datos.condicion in ("fallecido", "vitalicio") and not motivo:
        raise HTTPException(
            400,
            detail=f"Motivo es obligatorio para marcar como {datos.condicion.upper()}",
        )

    colegiado = db.query(Colegiado).filter(Colegiado.id == datos.colegiado_id).first()
    if not colegiado:
        raise HTTPException(404, detail="Colegiado no encontrado")

    operador_dni = ""
    if current_member and current_member.user:
        operador_dni = getattr(current_member.user, "public_id", "") or ""

    condicion_anterior = colegiado.condicion

    # ── Actualizar condición ──
    colegiado.condicion = datos.condicion
    colegiado.fecha_actualizacion_condicion = ahora

    if datos.condicion == "habil":
        if datos.habilidad_vence:
            try:
                colegiado.habilidad_vence = vence_hasta(datetime.strptime(
                    datos.habilidad_vence, "%Y-%m-%d"
                ).date())
            except ValueError:
                raise HTTPException(400, detail="Formato de fecha inválido (usar YYYY-MM-DD)")
        else:
            # 31 de diciembre del año en curso (antes: 2026 fijo).
            colegiado.habilidad_vence = vence_hasta(date(ahora.year, 12, 31))
        colegiado.motivo_inhabilidad = None
    elif datos.condicion in ("fallecido", "vitalicio"):
        # Sin caducidad. No tocar deudas.
        colegiado.habilidad_vence = None
        colegiado.motivo_inhabilidad = motivo
    else:  # inhabil
        colegiado.habilidad_vence = None
        colegiado.motivo_inhabilidad = datos.motivo
    # Tanda 51 (decisión 2): inhabilitar a mano pone la marca «inhabilitación manual» (la revisión automática no la
    # deshace); habilitar a mano (o fallecido/vitalicio) la quita.
    from app.services.evaluar_habilidad import poner_marca_manual, quitar_marca_manual
    if datos.condicion == "inhabil":
        poner_marca_manual(db, colegiado, motivo=(datos.motivo or "Inhabilitado desde Secretaría"),
                           actor_user_id=getattr(current_member, "user_id", None))
    else:
        quitar_marca_manual(db, colegiado, actor_user_id=getattr(current_member, "user_id", None))

    # ── Auditoría ──
    vence_str = fmt_habilidad(colegiado.habilidad_vence) if colegiado.habilidad_vence else "—"
    nota_audit = (
        f"[SECRETARIA:{operador_dni}] Condición: {condicion_anterior}→{datos.condicion}"
        f" hasta {vence_str}."
    )
    if datos.motivo:
        nota_audit += f" Motivo: {datos.motivo}"

    logger.info(nota_audit + f" | colegiado_id={colegiado.id}")

    # Persistir en caja_correccion_log para consistencia con /caja
    try:
        from sqlalchemy import text as _text_cc
        db.execute(_text_cc("""
            INSERT INTO caja_correccion_log
                (organization_id, colegiado_id, member_id, motivo, cambios, created_at)
            VALUES
                (:org, :col, :mem, :motivo, :cambios, NOW())
        """), {
            "org":     current_member.organization_id,
            "col":     colegiado.id,
            "mem":     current_member.id,
            "motivo":  motivo or "(sin motivo)",
            "cambios": f"condicion: {condicion_anterior} → {datos.condicion} (vía /secretaria)",
        })
    except Exception as _e:
        # No bloquear el cambio por fallo de auditoría; queda en logger.info
        logger.warning(f"[SECRETARIA] No se pudo escribir caja_correccion_log: {_e}")

    db.commit()
    db.refresh(colegiado)

    return {
        "ok": True,
        "condicion": colegiado.condicion,
        "habilidad_vence": fmt_habilidad(colegiado.habilidad_vence) if colegiado.habilidad_vence else None,
        "mensaje": f"Condición actualizada a {datos.condicion.upper()}"
                   + (f" hasta {vence_str}" if datos.condicion == "habil" else ""),
    }


# ============================================================
# JUSTIFICAR DEUDA (multas)
# ============================================================

class JustificarDeudaRequest(BaseModel):
    deuda_id: int
    motivo: str
    nro_documento: Optional[str] = None


@router.post("/justificar-deuda")
async def justificar_deuda(
    datos: JustificarDeudaRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_member: Member = Depends(require_secretaria),
):
    """Justifica una deuda (multa). La marca como pagada con estado_gestion='justificada'."""
    ahora = datetime.now(PERU_TZ)

    deuda = db.query(Debt).filter(
        Debt.id == datos.deuda_id,
        Debt.status.in_(["pending", "partial"]),
    ).first()
    if not deuda:
        raise HTTPException(404, detail="Deuda no encontrada o ya pagada")

    operador_dni = ""
    if current_member and current_member.user:
        operador_dni = getattr(current_member.user, "public_id", "") or ""

    deuda.status = "paid"
    deuda.balance = 0
    deuda.estado_gestion = "justificada"
    deuda.updated_by = current_member.user_id

    nota_doc = f" Doc: {datos.nro_documento}" if datos.nro_documento else ""
    deuda.notes = (
        (deuda.notes or "")
        + f"\n[SECRETARIA:{operador_dni}] Justificada: {datos.motivo}.{nota_doc}"
    ).strip()
    await log_audit_finanzas(   # tanda 35
        db, organization_id=deuda.organization_id, accion="justificar_deuda", entidad_tipo="debts", entidad_id=deuda.id,
        current_user=current_member, colegiado_id=deuda.colegiado_id, monto=float(deuda.amount or 0),
        motivo="%s%s" % (datos.motivo, nota_doc),
        cambios={"concepto": {"antes": deuda.concept, "despues": deuda.concept},
                 "estado_gestion": {"antes": "vigente", "despues": "justificada"}},
        ip_address=(request.client.host if request.client else None), user_agent=request.headers.get("user-agent"))

    db.commit()

    # Recalcular condición
    colegiado = db.query(Colegiado).filter(Colegiado.id == deuda.colegiado_id).first()
    if colegiado:
        org_data = getattr(request.state, "org", None) or {}
        cambio = sincronizar_condicion(db, colegiado, org_data)
        if cambio:
            db.commit()
        db.refresh(colegiado)

    return {
        "ok": True,
        "mensaje": f"Deuda justificada: {deuda.concept or 'Cuota'} {deuda.periodo or ''}",
        "nueva_condicion": colegiado.condicion if colegiado else None,
    }


# ============================================================
# CONDONAR DEUDA
# ============================================================

class CondonarDeudaRequest(BaseModel):
    deuda_id: int
    tipo_condona: str  # Acuerdo de Directiva, Asamblea, Resolución, Otro
    nro_acuerdo: Optional[str] = None
    observaciones: Optional[str] = None


@router.post("/condonar-deuda")
async def condonar_deuda(
    datos: CondonarDeudaRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_member: Member = Depends(require_gestion),
):
    """Condona una deuda. La marca como pagada con estado_gestion='condonada'."""
    ahora = datetime.now(PERU_TZ)

    # Tanda 34: el motivo es obligatorio (mínimo 10 caracteres) y la condonación queda en Auditoría.
    motivo_t34 = (datos.observaciones or "").strip()
    if len(motivo_t34) < 10:
        raise HTTPException(400, detail="Escriba el motivo de la condonación (mínimo 10 caracteres).")

    deuda = db.query(Debt).filter(
        Debt.id == datos.deuda_id,
        Debt.status.in_(["pending", "partial"]),
    ).first()
    if not deuda:
        raise HTTPException(404, detail="Deuda no encontrada o ya pagada")

    operador_dni = ""
    if current_member and current_member.user:
        operador_dni = getattr(current_member.user, "public_id", "") or ""

    _t34_saldo_antes = float(deuda.balance or 0)
    _t34_estado_antes = deuda.estado_gestion or "vigente"
    deuda.status = "paid"
    deuda.balance = 0
    deuda.estado_gestion = "condonada"
    deuda.updated_by = current_member.user_id

    nro = f" {datos.nro_acuerdo}" if datos.nro_acuerdo else ""
    obs = f" {datos.observaciones}" if datos.observaciones else ""
    deuda.notes = (
        (deuda.notes or "")
        + f"\n[SECRETARIA:{operador_dni}] Condonada: {datos.tipo_condona}{nro}.{obs}"
    ).strip()
    await log_audit_finanzas(
        db, organization_id=deuda.organization_id, accion="condonar_deuda", entidad_tipo="debts",
        entidad_id=deuda.id, current_user=current_member, colegiado_id=deuda.colegiado_id, monto=_t34_saldo_antes,
        motivo="%s%s — %s" % (datos.tipo_condona, nro, motivo_t34),
        cambios={"concepto": {"antes": deuda.concept, "despues": deuda.concept},
                 "saldo": {"antes": _t34_saldo_antes, "despues": 0},
                 "estado_gestion": {"antes": _t34_estado_antes, "despues": "condonada"}},
        ip_address=(request.client.host if request.client else None),
        user_agent=request.headers.get("user-agent"))

    db.commit()

    # Recalcular condición
    colegiado = db.query(Colegiado).filter(Colegiado.id == deuda.colegiado_id).first()
    if colegiado:
        org_data = getattr(request.state, "org", None) or {}
        cambio = sincronizar_condicion(db, colegiado, org_data)
        if cambio:
            db.commit()
        db.refresh(colegiado)

    return {
        "ok": True,
        "mensaje": f"Deuda condonada: {deuda.concept or 'Cuota'} {deuda.periodo or ''}",
        "nueva_condicion": colegiado.condicion if colegiado else None,
    }


# ============================================================
# FRACCIONAMIENTOS
# ============================================================

from app.models_debt_management import Fraccionamiento, FraccionamientoCuota
from app.services.fraccionamiento_service import (
    crear_fraccionamiento as _crear_fraccionamiento_helper,
    pagar_cuota_fraccionamiento as _pagar_cuota_helper,
)


class RegistrarFraccionamientoRequest(BaseModel):
    colegiado_id: int
    n_cuotas: int
    monto_cuota_inicial: float
    monto_cuota_mensual: Optional[float] = None
    deuda_ids: List[int]
    nota: Optional[str] = None


class RegistrarPagoCuotaFraccRequest(BaseModel):
    fraccionamiento_id: int
    n_cuota: int
    monto: float
    metodo_pago: str = "yape"
    nro_operacion: Optional[str] = None
    nota: Optional[str] = None
    # Tanda 19 (opcionales; sin ellos el pago se registra como antes, sin comprobante):
    tipo_comprobante: Optional[str] = None     # '03' boleta | '01' factura
    ruc: Optional[str] = None                  # obligatorio para factura (11 dígitos)
    razon_social: Optional[str] = None         # obligatorio para factura


from app.utils.sesion_api import exigir_roles as _t26_exigir_roles   # tanda 26


@router.get("/fraccionamiento/condiciones-vigentes")
async def condiciones_vigentes_fracc(
    db: Session = Depends(get_db),
    # Tanda 26: «Condiciones vigentes» la leen los 6 roles de consulta (antes faltaba el decano).
    current_member: Member = Depends(_t26_exigir_roles("cajero", "secretaria", "tesorero", "admin", "sote", "decano")),
):
    """Tanda 14 — bloque «Condiciones vigentes» (Caja, Secretaría, Refinanciar). Solo lectura.
    Valores desde _resolver_parametros_fracc + dia_vencimiento_plan (nada fijo)."""
    from app.services.condiciones_fracc_service import condiciones_vigentes
    return condiciones_vigentes(db, current_member.organization_id or 1)


@router.get("/fraccionamientos/por-revisar")
async def fraccionamientos_por_revisar(
    request: Request,
    db: Session = Depends(get_db),
    current_member: Member = Depends(require_secretaria),
):
    """Read-only: fraccionamientos ACTIVOS que cumplen la condición de pérdida
    (>= cuotas_impagas_perdida consecutivas). Modo MANUAL (perdida_automatica=FALSE):
    NO ejecuta nada — solo lista candidatos para que una persona decida y use el
    botón 'Marcar perdido' (que reusa POST /fraccionamientos/{id}/marcar-perdido).

    Declarado ANTES de /fraccionamientos/{colegiado_id} para que el segmento
    'por-revisar' no sea capturado por ese path param entero.
    """
    from app.services.fraccionamiento_perdida_service import detectar_candidatos_perdida
    org = getattr(request.state, "org", None)
    org_id = (
        (org.get("id") if isinstance(org, dict) else getattr(org, "id", None))
        or getattr(current_member, "organization_id", None)
        or 1
    )
    # ejecutar=False SIEMPRE aquí: la vista nunca dispara pérdidas.
    # solo_sanos=True: filtra por distinct_venc>1 → deja fuera el batch sin conciliar,
    # solo muestra candidatos reales entre los fraccionamientos operables.
    # Tanda 13: el lote migrado se lista aparte («requiere conciliación», sin botón de pérdida).
    return detectar_candidatos_perdida(db, org_id, ejecutar=False, solo_sanos=True, incluir_lote=True)


@router.get("/fraccionamientos/{colegiado_id}")
async def listar_fraccionamientos_colegiado(
    colegiado_id: int,
    db: Session = Depends(get_db),
    current_member: Member = Depends(require_secretaria),
):
    """Lista los fraccionamientos de un colegiado con sus cuotas y resumen."""
    colegiado = db.query(Colegiado).filter(Colegiado.id == colegiado_id).first()
    if not colegiado:
        raise HTTPException(404, "Colegiado no encontrado")

    planes = (
        db.query(Fraccionamiento)
        .filter(Fraccionamiento.colegiado_id == colegiado_id)
        .order_by(Fraccionamiento.fecha_solicitud.desc())
        .all()
    )

    resultado = []
    for p in planes:
        cuotas = (
            db.query(FraccionamientoCuota)
            .filter(FraccionamientoCuota.fraccionamiento_id == p.id)
            .order_by(FraccionamientoCuota.numero_cuota.asc())
            .all()
        )
        cuotas_list = []
        hoy = date.today()
        # Tanda 19 (opción A): id de la deuda espejo de cada cuota (debt_type='fraccionamiento', notes «num:N»),
        # para abrir el cobro normal de Caja con esa cuota cargada. Solo lectura.
        _espejo = {}
        for _d in db.query(Debt.id, Debt.notes, Debt.status).filter(
                Debt.fraccionamiento_id == p.id, Debt.debt_type == "fraccionamiento").all():
            _m = _re.search(r"num:(\d+)", _d.notes or "")
            if _m and _d.status in ("pending", "partial"):
                _espejo[int(_m.group(1))] = _d.id
        for c in cuotas:
            vencida = (
                (not c.pagada)
                and c.fecha_vencimiento
                and c.fecha_vencimiento < hoy
            )
            estado = (
                "pagada" if c.pagada
                else ("descartada" if (p.estado or "") == "descartada"     # tanda 39: no se cobra, no vence
                      else ("vencida" if vencida else "pendiente"))
            )
            cuotas_list.append({
                "id": c.id,
                "deuda_id": _espejo.get(c.numero_cuota),     # tanda 19: cobro en Caja
                "n_cuota": c.numero_cuota,
                "es_inicial": c.numero_cuota == 0,
                "monto": float(c.monto or 0),
                "fecha_vencimiento": c.fecha_vencimiento.isoformat() if c.fecha_vencimiento else None,
                "fecha_pago": c.fecha_pago.isoformat() if c.fecha_pago else None,
                "pagada": bool(c.pagada),
                "estado": estado,
                "habilidad_hasta": c.habilidad_hasta.isoformat() if c.habilidad_hasta else None,
            })

        cuotas_pagadas = sum(1 for c in cuotas if c.pagada)
        cuotas_pendientes = len(cuotas) - cuotas_pagadas

        proxima = next(
            (c for c in cuotas if not c.pagada),
            None,
        )
        resultado.append({
            "id": p.id,
            "numero_solicitud": p.numero_solicitud,
            "estado": p.estado,
            "fecha_solicitud": p.fecha_solicitud.isoformat() if p.fecha_solicitud else None,
            "fecha_inicio": p.fecha_inicio.isoformat() if p.fecha_inicio else None,
            "fecha_fin_estimada": p.fecha_fin_estimada.isoformat() if p.fecha_fin_estimada else None,
            "deuda_total_original": float(p.deuda_total_original or 0),
            "cuota_inicial": float(p.cuota_inicial or 0),
            "cuota_inicial_pagada": bool(p.cuota_inicial_pagada),
            "saldo_a_fraccionar": float(p.saldo_a_fraccionar or 0),
            "num_cuotas": p.num_cuotas,
            "monto_cuota": float(p.monto_cuota or 0),
            "cuotas_pagadas": cuotas_pagadas,
            "cuotas_pendientes": cuotas_pendientes,
            "saldo_pendiente": float(p.saldo_pendiente or 0),
            # Próxima = primera cuota IMPAGA del cronograma (tanda 8). La cabecera del plan
            # (proxima_cuota_*) puede quedar desactualizada; solo se usa si no hay cronograma.
            "proxima_cuota_numero": (proxima.numero_cuota if proxima is not None
                                     else (None if cuotas else p.proxima_cuota_numero)),
            "proxima_cuota_fecha": ((proxima.fecha_vencimiento.isoformat() if proxima.fecha_vencimiento else None)
                                    if proxima is not None
                                    else (None if cuotas else (p.proxima_cuota_fecha.isoformat() if p.proxima_cuota_fecha else None))),
            "base_legal_referencia": p.base_legal_referencia,
            "cuotas": cuotas_list,
            "refinanciamiento": _t37_info_plan(db, p),     # tanda 37: «2.º refinanciamiento — viene de …»
        })

    return {
        "colegiado_id": colegiado_id,
        "fraccionamientos": resultado,
        "tiene_plan_activo": any(p["estado"] == "activo" for p in resultado),
    }


@router.post("/registrar-fraccionamiento")
async def registrar_fraccionamiento(
    datos: RegistrarFraccionamientoRequest,
    db: Session = Depends(get_db),
    current_member: Member = Depends(require_secretaria),
):
    """Secretaria otorga un plan de fraccionamiento a un colegiado."""
    colegiado = db.query(Colegiado).filter(
        Colegiado.id == datos.colegiado_id
    ).first()
    if not colegiado:
        raise HTTPException(404, "Colegiado no encontrado")

    ahora = datetime.now(PERU_TZ)
    operador_dni = ""
    if current_member and current_member.user:
        operador_dni = getattr(current_member.user, "public_id", "") or ""

    nota_audit = (
        f"[SECRETARIA:{operador_dni}] Fraccionamiento otorgado "
        f"{ahora.strftime('%d/%m/%Y %H:%M')}"
    )
    if datos.nota:
        nota_audit += f" — {datos.nota}"

    resultado = _crear_fraccionamiento_helper(
        db=db,
        colegiado=colegiado,
        deuda_ids=datos.deuda_ids,
        n_cuotas=datos.n_cuotas,
        monto_cuota_inicial=datos.monto_cuota_inicial,
        monto_cuota_mensual=datos.monto_cuota_mensual,
        created_by_user_id=current_member.user_id,
        nota_audit=nota_audit,
        aplicar_acuerdo_007=True,
        propuesta=True,          # tanda 34: se guarda una PROPUESTA; el plan se activa al pagarse la inicial
    )

    fracc = resultado.fraccionamiento
    if (fracc.estado or "") == "propuesta":
        return {
            "ok": True, "propuesta": True,
            "fraccionamiento_id": fracc.id,
            "numero_solicitud": None,
            "cronograma": resultado.cronograma,
            "condona_007": resultado.condona_detalle,
            "cuotas_creadas": 1, "cuotas_omitidas": 0,
            "cuota_inicial_debt_id": resultado.cuota_inicial_debt_id,
            "cuota_inicial_monto": float(fracc.cuota_inicial or 0),
            "advertencia_inicial": resultado.advertencia_inicial,
            "mensaje": (
                f"Propuesta de fraccionamiento registrada (sin número todavía). Cuota inicial "
                f"S/ {float(fracc.cuota_inicial):.2f}: cóbrela hoy. Al pagarse, el plan se activa y recibe su número; "
                f"si no se paga hoy, la propuesta se descarta sola al cierre del día."
            ),
        }
    return {
        "ok": True,
        "fraccionamiento_id": fracc.id,
        "numero_solicitud": fracc.numero_solicitud,
        "cronograma": resultado.cronograma,
        "condona_007": resultado.condona_detalle,
        # zClaude-84: filas espejo en `debts` + cuota inicial cobrable
        "cuotas_creadas": resultado.cuotas_debts_creadas,
        "cuotas_omitidas": resultado.cuotas_debts_omitidas,
        "cuota_inicial_debt_id": resultado.cuota_inicial_debt_id,
        "cuota_inicial_monto": float(fracc.cuota_inicial or 0),
        # Regla 20%-no-bloquea: constancia de excepción si el inicial fue < mínimo.
        "advertencia_inicial": resultado.advertencia_inicial,
        "mensaje": (
            f"Plan {fracc.numero_solicitud} creado. "
            f"Cuota inicial S/ {float(fracc.cuota_inicial):.2f}, "
            f"{fracc.num_cuotas} cuotas de S/ {float(fracc.monto_cuota):.2f}."
        ),
    }


@router.post("/registrar-pago-cuota-fracc")
async def registrar_pago_cuota_fracc(
    datos: RegistrarPagoCuotaFraccRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_member: Member = Depends(require_secretaria),
):
    """Registra el pago de una cuota puntual del fraccionamiento.
    Tanda 19: si llega `tipo_comprobante`, emite Boleta/Factura después de guardar el pago. Real o SIMULADO
    según app/utils/modo_comprobante.py (default seguro: simula). Si el comprobante falla, el pago queda."""
    if datos.monto <= 0:
        raise HTTPException(400, "El monto debe ser mayor a 0")
    # Tanda 19: validar el comprobante ANTES de crear el pago (un dato mal escrito no deja un pago a medias).
    import re
    tipo_cp =(datos.tipo_comprobante or "").strip() or None
    # Tanda 19 (opción A): en PRODUCCIÓN este endpoint NO emite comprobante, como antes de la tanda 19 — el cobro
    # con Boleta/Factura se hace en Caja (/caja?…&deuda=…). Se ignora tipo_comprobante/RUC/razón social.
    import os as _os_t19
    if _os_t19.getenv("ENVIRONMENT", "").strip().lower() == "production":
        tipo_cp = None
    ruc_cp = re.sub(r"\D", "", datos.ruc or "")
    razon_cp = (datos.razon_social or "").strip()
    if tipo_cp not in (None, "03", "01"):
        raise HTTPException(400, "Tipo de comprobante no válido: use Boleta o Factura.")
    if tipo_cp == "01":
        if len(ruc_cp) != 11 or ruc_cp[:2] not in ("10", "15", "17", "20"):
            raise HTTPException(400, "Para factura, escriba un RUC de 11 dígitos (empieza con 10 o 20).")
        if len(razon_cp) < 3:
            raise HTTPException(400, "Para factura, escriba la razón social.")
    # Tanda 19c: en PRODUCCIÓN sin MODO_DEMO (o ambigua) no se simula ni se emite: se rechaza sin crear nada.
    if tipo_cp:
        from app.utils.modo_comprobante import modo_comprobante as _modo_cp
        _m_cp = _modo_cp()
        if _m_cp.get("bloqueado"):
            raise HTTPException(503, _m_cp["motivo"])

    fracc = db.query(Fraccionamiento).filter(
        Fraccionamiento.id == datos.fraccionamiento_id
    ).first()
    if not fracc:
        raise HTTPException(404, "Fraccionamiento no encontrado")
    # Tanda 13: las cuotas de un plan que ya no está vigente (anulado, perdido, refinanciado…) no se cobran.
    # Tanda 34: de una PROPUESTA solo se cobra la cuota inicial (y eso la activa).
    if (fracc.estado or "") == "propuesta" and datos.n_cuota != 0:
        raise HTTPException(409, "Es una propuesta: solo se cobra la cuota inicial; al pagarla, el plan se activa.")
    if (fracc.estado or "") not in ("activo", "propuesta"):
        raise HTTPException(409, f"Este plan está {fracc.estado}: sus cuotas ya no se cobran.")

    colegiado = db.query(Colegiado).filter(
        Colegiado.id == fracc.colegiado_id
    ).first()
    if not colegiado:
        raise HTTPException(404, "Colegiado del fraccionamiento no encontrado")

    org = db.query(Organization).first()
    if not org:
        raise HTTPException(500, "Sin organización configurada")

    ahora = datetime.now(PERU_TZ)
    operador_dni = ""
    if current_member and current_member.user:
        operador_dni = getattr(current_member.user, "public_id", "") or ""

    nota_payment = (
        f"[SECRETARIA:{operador_dni}] {ahora.strftime('%d/%m/%Y %H:%M')} "
        f"- Cuota #{datos.n_cuota} fracc {fracc.numero_solicitud or ('propuesta #%d' % fracc.id)}"
    )
    if datos.nro_operacion:
        nota_payment += f" | Op: {datos.nro_operacion}"
    if datos.nota:
        nota_payment += f" | {datos.nota}"

    payment = Payment(
        organization_id=org.id,
        colegiado_id=colegiado.id,
        amount=Decimal(str(datos.monto)),
        payment_method=datos.metodo_pago,
        operation_code=datos.nro_operacion,
        notes=nota_payment,
        status="approved",
        reviewed_at=ahora,
    )
    db.add(payment)
    db.flush()

    info_cuota = _pagar_cuota_helper(
        db=db,
        fraccionamiento_id=datos.fraccionamiento_id,
        numero_cuota=datos.n_cuota,
        monto=datos.monto,
        metodo_pago=datos.metodo_pago,
        operador_nota=nota_payment,
        payment_obj=payment,
    )

    await log_audit_finanzas(   # tanda 35
        db, organization_id=org.id, accion="pago_cuota_fraccionamiento", entidad_tipo="payments", entidad_id=payment.id,
        current_user=current_member, colegiado_id=colegiado.id, monto=float(datos.monto),
        motivo="Cuota #%s del plan %s · %s%s" % (datos.n_cuota, info_cuota.get("numero_solicitud") or fracc.numero_solicitud
                                                  or "propuesta", datos.metodo_pago,
                                                  (" · Op. %s" % datos.nro_operacion) if datos.nro_operacion else ""),
        cambios={"plan": {"antes": "—", "despues": info_cuota.get("numero_solicitud") or fracc.numero_solicitud},
                 "cuota": {"antes": "pendiente", "despues": "pagada"}},
        ip_address=(request.client.host if request.client else None), user_agent=request.headers.get("user-agent"))

    # Habilidad del colegiado:
    # - Cuota inicial → hábil hasta fin de mes actual como mínimo
    # - Cuota mensual → habilidad_hasta definida en la cuota
    nota_habilidad = None
    if info_cuota["es_inicial"]:
        # Hábil hasta fin del mes en curso
        fin_mes = fin_de_mes(ahora)                          # día, en hora de Lima
        colegiado.condicion = "habil"
        colegiado.habilidad_vence = vence_hasta(fin_mes)     # fecha sin hora (00:00 UTC)
        colegiado.fecha_actualizacion_condicion = ahora
        nota_habilidad = (
            f"Cuota inicial pagada — colegiado HÁBIL hasta "
            f"{fin_mes.strftime('%d/%m/%Y')}"
        )
    elif info_cuota["habilidad_hasta"]:
        nueva = datetime.strptime(info_cuota["habilidad_hasta"], "%Y-%m-%d").date()
        # Tanda 16: una cuota adelantada no da habilidad más allá de lo que cubre el plan,
        # y la fecha nunca se acorta si ya era mayor por otro motivo (app/utils/habilidad_plan.py).
        from app.utils.habilidad_plan import limitar as _limitar_hab_plan, no_acortar as _no_acortar
        nueva = _no_acortar(colegiado.habilidad_vence,
                            _limitar_hab_plan(db, datos.fraccionamiento_id, nueva, ahora.date()))
        colegiado.condicion = "habil"
        colegiado.habilidad_vence = vence_hasta(nueva)
        colegiado.fecha_actualizacion_condicion = ahora
        nota_habilidad = (
            f"Cuota {datos.n_cuota} pagada — habilidad extendida hasta "
            f"{nueva.strftime('%d/%m/%Y')}"
        )

    db.commit()
    db.refresh(colegiado)
    db.refresh(fracc)
    # Tanda 34: si este pago activó una propuesta, el Acuerdo 007 se aplica ahora (transacción propia, idempotente).
    acuerdo_007_t34 = None
    if info_cuota.get("activado"):
        from app.services.condona_007_tras_inicial import aplicar_plan as _t34_007
        acuerdo_007_t34 = _t34_007(db, fracc.id, current_member.user_id, origen="activacion")
        db.refresh(fracc)

    # ── Tanda 19: comprobante (después de guardar el pago; si falla, el pago queda registrado) ──
    comprobante = None
    if tipo_cp:
        comprobante = await _comprobante_cuota_fracc(db, org, payment, colegiado, fracc, info_cuota,
                                                     tipo_cp, ruc_cp, razon_cp)

    return {
        "ok": True,
        "mensaje": f"Cuota #{datos.n_cuota} registrada (S/ {datos.monto:.2f})",
        "payment_id": payment.id,
        "cuota": info_cuota,
        "plan_completado": info_cuota["completado"],
        "nueva_condicion": colegiado.condicion,
        "habilidad_vence": fmt_habilidad(colegiado.habilidad_vence) if colegiado.habilidad_vence else None,
        "nota_habilidad": nota_habilidad,
        "comprobante": comprobante,
        "plan_activado": info_cuota.get("numero_solicitud") if info_cuota.get("activado") else None,
        "acuerdo_007": acuerdo_007_t34,
        "colegiado": {"matricula": colegiado.codigo_matricula, "nombre": colegiado.apellidos_nombres,
                      "telefono": colegiado.telefono, "email": colegiado.email},
        "monto": round(float(datos.monto), 2),
    }


async def _comprobante_cuota_fracc(db, org, payment, colegiado, fracc, info_cuota, tipo, ruc, razon):
    """Tanda 19: Boleta/Factura del pago de una cuota de plan. Real (FacturacionService → Facturalo, misma
    serie que el flujo de Secretaría/Caja Oficina: sede '1') o SIMULADA (DEMO-000001, tabla propia, cero llamadas
    a Facturalo/SUNAT), según modo_comprobante() — único lugar donde se decide."""
    from app.utils.modo_comprobante import modo_comprobante
    from app.services.comprobante_simulado import emitir_simulado
    modo = modo_comprobante()
    cuota_txt = "Cuota inicial" if info_cuota.get("es_inicial") else f"Cuota N° {info_cuota.get('numero_cuota') or ''}".strip()
    descripcion = f"{cuota_txt} — plan de fraccionamiento {fracc.numero_solicitud or fracc.id}"
    from app.utils.modo_comprobante import ROTULO_DEMO
    out = {"solicitado": True, "tipo": tipo, "emitido": False, "simulado": not modo["real"], "modo": modo["motivo"],
           "rotulo": None if modo["real"] else ROTULO_DEMO,
           "numero": None, "comprobante_id": None, "pdf": None, "pdf_publico": None, "mensaje": None}
    if modo.get("bloqueado"):        # tanda 19c: nunca simular en producción mal configurada
        out.update(simulado=False, rotulo=None, mensaje=modo["motivo"])
        return out
    try:
        if modo["real"]:
            service = FacturacionService(db, org.id)
            if not service.esta_configurado():
                out["mensaje"] = "Facturación no configurada: el pago quedó registrado sin comprobante."
                return out
            forzar = ({"tipo_doc": "6", "num_doc": ruc, "nombre": razon, "direccion": None, "email": None}
                      if tipo == "01" else None)
            res = await service.emitir_comprobante_por_pago(payment_id=payment.id, tipo=tipo, forzar_datos_cliente=forzar,
                                                            sede_id="1", forma_pago="contado")
        else:
            cliente = ({"tipo_doc": "6", "num_doc": ruc, "nombre": razon} if tipo == "01"
                       else {"tipo_doc": "1", "num_doc": colegiado.dni, "nombre": colegiado.apellidos_nombres})
            res = emitir_simulado(db, payment, tipo, cliente, descripcion)
        out["emitido"] = bool(res.get("success"))
        out["numero"] = res.get("numero_formato")
        out["comprobante_id"] = res.get("comprobante_id")
        out["pdf_publico"] = res.get("pdf_url")
        if out["comprobante_id"] and out["emitido"]:
            out["pdf"] = (f"/api/secretaria/comprobante/{out['comprobante_id']}/pdf" if modo["real"]
                          else f"/api/secretaria/comprobante-demo/{out['comprobante_id']}/pdf")
        if not out["emitido"]:
            out["mensaje"] = "El pago quedó registrado, pero el comprobante no se emitió: %s" % (res.get("error") or "error desconocido")
    except Exception as e:
        logger.error(f"Comprobante de cuota de plan (pago {payment.id}): {e}", exc_info=True)
        out["mensaje"] = "El pago quedó registrado, pero el comprobante no se emitió (error interno)."
    return out


@router.get("/comprobante/modo")
async def modo_comprobante_secretaria(current_member: Member = Depends(require_secretaria)):
    """Tanda 19: ¿los comprobantes de cuotas de plan se emiten de verdad o se simulan? (para la pantalla)."""
    from app.utils.modo_comprobante import modo_comprobante, PREFIJO_DEMO, ROTULO_DEMO
    m = modo_comprobante()
    bloq = bool(m.get("bloqueado"))
    return {"real": m["real"], "bloqueado": bloq, "motivo": m["motivo"],
            "numeracion": None if (m["real"] or bloq) else PREFIJO_DEMO + "-000001",
            "rotulo": None if (m["real"] or bloq) else ROTULO_DEMO}


@router.get("/comprobante/{comprobante_id}/pdf")
async def pdf_comprobante_secretaria(
    comprobante_id: int,
    db: Session = Depends(get_db),
    current_member: Member = Depends(require_secretaria),
):
    """Tanda 19: PDF de un comprobante REAL → el PDF de Facturalo. (Los simulados van por /comprobante-demo/.)"""
    from fastapi.responses import RedirectResponse
    from app.models import Comprobante
    comp = db.query(Comprobante).filter(Comprobante.id == comprobante_id).first()
    if not comp:
        raise HTTPException(404, "Comprobante no encontrado")
    if comp.pdf_url:
        return RedirectResponse(comp.pdf_url, status_code=302)
    raise HTTPException(404, "El comprobante no tiene PDF disponible")


@router.get("/comprobante-demo/{comprobante_id}/pdf")
async def pdf_comprobante_demo(
    comprobante_id: int,
    db: Session = Depends(get_db),
    current_member: Member = Depends(require_secretaria),
):
    """Tanda 19: PDF de un comprobante SIMULADO (tabla comprobantes_simulados), con «DEMOSTRACIÓN — SIN VALOR TRIBUTARIO»."""
    from fastapi.responses import Response
    from app.services.comprobante_simulado import obtener, pdf_simulado
    comp = obtener(db, comprobante_id)
    if not comp:
        raise HTTPException(404, "Comprobante simulado no encontrado")
    org = db.query(Organization).filter(Organization.id == comp.organization_id).first()
    return Response(pdf_simulado(comp, org.name if org else ""), media_type="application/pdf",
                    headers={"Content-Disposition": 'inline; filename="%s.pdf"' % comp.numero_formato})


@router.get("/fraccionamiento/{fraccionamiento_id}/cronograma-pdf")
async def cronograma_pdf(
    fraccionamiento_id: int,
    db: Session = Depends(get_db),
    current_member: Member = Depends(require_secretaria),
):
    """Genera un PDF con el cronograma de cuotas del fraccionamiento."""
    from fastapi.responses import Response
    from app.services.pdf_cronograma_fracc import generar_cronograma_pdf

    fracc = db.query(Fraccionamiento).filter(
        Fraccionamiento.id == fraccionamiento_id
    ).first()
    if not fracc:
        raise HTTPException(404, "Fraccionamiento no encontrado")

    colegiado = db.query(Colegiado).filter(
        Colegiado.id == fracc.colegiado_id
    ).first()
    if not colegiado:
        raise HTTPException(404, "Colegiado no encontrado")

    # Tanda 34: la propuesta solo tiene guardada la cuota 0; las demás se muestran como quedarán al activarse.
    from app.services.fraccionamiento_propuesta import cuotas_cronograma
    cuotas = cuotas_cronograma(db, fracc)

    _t37 = _t37_info_plan(db, fracc)
    pdf_bytes = generar_cronograma_pdf(fracc, colegiado, cuotas, cadena_texto=(_t37 or {}).get("cadena_texto"))
    filename = f"cronograma_{fracc.numero_solicitud or ('propuesta_%d' % fracc.id)}.pdf"
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'inline; filename="{filename}"',
        },
    )


# ============================================================
# zClaude-83 — FRACCIONAMIENTOS: DETALLE ESTRUCTURADO + MARCAR PERDIDO
# ============================================================

class MarcarPerdidoSchema(BaseModel):
    motivo: str = Field(..., min_length=10, max_length=500)


# ── Tanda 38: aviso de diferencias con cifras ───────────────────────────────────────────────────────────
# Plan MIGRADO = creado antes del 1-ago-2026 Y sin deudas enlazadas (decisión de Duilio, 30-nov): no hay detalle de
# sus deudas; no es una diferencia. Propuesta (tanda 34): sus deudas se enlazan al pagar la inicial; tampoco lo es.
# No son diferencias: céntimos de planes antiguos con cuotas decimales (< S/ 1) ni la cuota inicial que los planes
# antiguos no guardaban entre sus cuotas (la diferencia es exactamente la inicial). Solo lectura: no cambia cifras.
_T38_CORTE_MIGRADO = date(2026, 8, 1)
_T38_NOTA_MIGRADO = "Plan migrado, sin detalle de deudas."
_T38_NOTA_PROPUESTA = "Propuesta: las deudas se enlazan al pagar la cuota inicial."
_T39_NOTA_DESCARTADA = "Propuesta descartada: la cuota inicial no se pagó; el plan no tuvo efectos."   # tanda 39
_T38_TOL_CENTIMOS = 1.00


def _t38_sol(x) -> str:
    v = round(float(x or 0), 2)
    return "S/ " + ("{:,.0f}".format(v) if v == int(v) else "{:,.2f}".format(v))


def _t38_dif(tipo, que, plan_txt, plan, otra_txt, otra, unidad="soles"):
    dif = round(float(otra) - float(plan), 2)
    if unidad == "soles":
        texto = "%s: %s %s · %s %s · diferencia %s" % (que, plan_txt, _t38_sol(plan), otra_txt, _t38_sol(otra),
                                                       _t38_sol(abs(dif)))
    else:
        texto = "%s: %s %d · %s %d · diferencia %d" % (que, plan_txt, int(plan), otra_txt, int(otra), int(abs(dif)))
    return {"tipo": tipo, "texto": texto, "cifra_plan": round(float(plan), 2), "cifra_comparada": round(float(otra), 2),
            "diferencia": dif, "unidad": unidad}


def _t38_es_migrado(fr, originales) -> bool:
    creado = getattr(fr, "created_at", None)
    if creado is None or originales:
        return False
    creado = creado.date() if hasattr(creado, "date") else creado
    return creado < _T38_CORTE_MIGRADO


def _t38_nota(fr, originales):
    if (fr.estado or "") == "propuesta":
        return _T38_NOTA_PROPUESTA
    if (fr.estado or "") == "descartada":
        return _T39_NOTA_DESCARTADA
    if _t38_es_migrado(fr, originales):
        return _T38_NOTA_MIGRADO
    return None


def _t38_diferencias(fr, originales, cuotas, header_total, suma_cuotas, suma_originales, suma_originales_saldo):
    if (fr.estado or "") in ("propuesta", "descartada"):
        return []          # la propuesta solo guarda la inicial y enlaza sus deudas al activarse (tanda 39: y la descartada)
    difs = []
    inicial = round(float(fr.cuota_inicial or 0), 2)
    if header_total > 0 and cuotas and abs(suma_cuotas - header_total) > 0.01:
        centimos = abs(suma_cuotas - header_total) < _T38_TOL_CENTIMOS
        inicial_sin_cuota = inicial > 0 and abs(suma_cuotas + inicial - header_total) <= 0.01
        if not centimos and not inicial_sin_cuota:
            difs.append(_t38_dif("cuotas", "Total del plan y suma de sus cuotas", "plan", header_total,
                                 "cuotas", suma_cuotas))
    if header_total > 0 and originales and abs(suma_originales - header_total) > 0.01 \
            and abs(suma_originales_saldo - header_total) > 0.01:
        difs.append(_t38_dif("deudas", "Total del plan y deudas enlazadas", "plan", header_total,
                             "deudas enlazadas", suma_originales))
    if (fr.num_cuotas or 0) == 0 and cuotas:
        difs.append(_t38_dif("num_cuotas", "Número de cuotas", "el plan dice", 0, "registradas", len(cuotas),
                             unidad="cuotas"))
    if not originales and not _t38_es_migrado(fr, originales):
        difs.append(_t38_dif("sin_deudas", "El plan no tiene enlazadas las deudas que reemplazó", "plan",
                             header_total, "deudas enlazadas", 0))
    return difs


@router.get("/fraccionamientos-detalle/{colegiado_id}")
async def fraccionamientos_detalle(
    colegiado_id: int,
    db: Session = Depends(get_db),
    current_member: Member = Depends(require_secretaria),
):
    """
    Devuelve TODOS los fraccionamientos del colegiado con:
    - Header del fracc
    - Deudas originales vinculadas (via fraccionamiento_id_origen)
    - Cuotas generadas por el fracc (via fraccionamiento_id)
    - Totales calculados
    - Inconsistencias detectadas (4 tipos), con cifras (tanda 38); nota aparte para plan migrado o propuesta
    """
    fraccs = db.execute(text("""
        SELECT id, numero_solicitud, deuda_total_original, cuota_inicial,
               cuota_inicial_pagada, num_cuotas, monto_cuota,
               cuotas_pagadas, cuotas_atrasadas, saldo_pendiente,
               estado, fecha_inicio, fecha_fin_estimada, fecha_solicitud,
               fecha_perdida, motivo_perdida, created_at
        FROM fraccionamientos
        WHERE colegiado_id = :cid
        ORDER BY created_at DESC
    """), {"cid": colegiado_id}).fetchall()

    # Tanda 38 (decisión de Duilio, 30-nov): TODOS los roles ven qué difiere y por cuánto (antes, tanda 8, solo
    # admin/sote). El plan migrado y la propuesta no son diferencias: llevan un texto aparte, sin ⚠.
    AVISO_SIMPLE = "Este plan tiene diferencias en sus cifras; consulte con Administración."

    resultado = []
    for fr in fraccs:
        # Deudas ORIGINALES que absorbió el plan. Se enlazan de dos formas: los planes
        # nuevos ponen fraccionamiento_id (y gestión 'fraccionada'); algunos antiguos usan
        # fraccionamiento_id_origen. Las cuotas espejo (debt_type='fraccionamiento') NO son
        # originales. (Antes se sumaban originales + espejos como "cuotas": doble conteo.)
        originales = db.execute(text("""
            SELECT id, periodo, debt_type, concept, amount, balance,
                   status, estado_gestion
            FROM debts
            WHERE (fraccionamiento_id_origen = :fid
               OR (fraccionamiento_id = :fid AND debt_type <> 'fraccionamiento'))
              -- Tanda 13: la deuda «Saldo por pérdida» también apunta al plan, pero NO la absorbió
              -- (nació de él): antes se sumaba y el aviso decía 1.998 en un plan de 1.124.
              AND coalesce(debt_type, '') <> 'saldo_perdida_fraccionamiento'
            ORDER BY periodo NULLS LAST, id
        """), {"fid": fr.id}).fetchall()

        cuotas = db.execute(text("""
            SELECT id, periodo, concept, amount, balance, status,
                   estado_gestion, notes
            FROM debts
            WHERE fraccionamiento_id = :fid AND debt_type = 'fraccionamiento'
            ORDER BY id
        """), {"fid": fr.id}).fetchall()

        suma_originales = sum(float(o.amount or 0) for o in originales)
        suma_originales_saldo = sum(float(o.balance or 0) for o in originales)
        suma_cuotas = sum(float(c.amount or 0) for c in cuotas)
        header_total = float(fr.deuda_total_original or 0)

        # Tanda 38: cada diferencia dice qué se compara, la cifra del plan, la otra cifra y la diferencia.
        diferencias = _t38_diferencias(fr, originales, cuotas, header_total, suma_cuotas,
                                       suma_originales, suma_originales_saldo)
        nota = _t38_nota(fr, originales)
        inconsistencias = [d["texto"] for d in diferencias]
        hay_diferencias = bool(diferencias)

        resultado.append({
            "id": fr.id,
            "numero_solicitud": fr.numero_solicitud,
            "estado": fr.estado,
            "fecha_solicitud": (
                fr.fecha_solicitud.isoformat()
                if fr.fecha_solicitud else None
            ),
            "fecha_inicio": (
                fr.fecha_inicio.isoformat() if fr.fecha_inicio else None
            ),
            "fecha_fin_estimada": (
                fr.fecha_fin_estimada.isoformat()
                if fr.fecha_fin_estimada else None
            ),
            "fecha_perdida": (
                fr.fecha_perdida.isoformat() if fr.fecha_perdida else None
            ),
            "motivo_perdida": fr.motivo_perdida,
            "header": {
                "deuda_total_original": header_total,
                "cuota_inicial": float(fr.cuota_inicial or 0),
                "cuota_inicial_pagada": bool(fr.cuota_inicial_pagada),
                "num_cuotas": int(fr.num_cuotas or 0),
                "monto_cuota": float(fr.monto_cuota or 0),
                "cuotas_pagadas": int(fr.cuotas_pagadas or 0),
                "cuotas_atrasadas": int(fr.cuotas_atrasadas or 0),
                "saldo_pendiente": float(fr.saldo_pendiente or 0),
            },
            "deudas_originales": [
                {
                    "id": o.id,
                    "periodo": o.periodo,
                    "concepto": o.concept,
                    "tipo": o.debt_type,
                    "monto": float(o.amount or 0),
                    "balance": float(o.balance or 0),
                    "status": o.status,
                    "estado_gestion": o.estado_gestion,
                }
                for o in originales
            ],
            "cuotas_fracc": [
                {
                    "id": c.id,
                    "periodo": c.periodo,
                    "concepto": c.concept,
                    "monto": float(c.amount or 0),
                    "balance": float(c.balance or 0),
                    "status": c.status,
                    "estado_gestion": c.estado_gestion,
                }
                for c in cuotas
            ],
            "totales_calculados": {
                "suma_originales": round(suma_originales, 2),
                "suma_cuotas": round(suma_cuotas, 2),
                "cuotas_pagadas_monto": round(sum(
                    float(c.amount or 0) - float(c.balance or 0)
                    for c in cuotas
                ), 2),
            },
            "inconsistencias": inconsistencias,
            "diferencias": diferencias,            # tanda 38: estructurado (cifra del plan, la otra cifra, diferencia)
            "hay_diferencias": hay_diferencias,
            "aviso": AVISO_SIMPLE if hay_diferencias else None,
            "nota": nota,                          # tanda 38: plan migrado / propuesta (texto aparte, no es diferencia)
            "migrado": nota == _T38_NOTA_MIGRADO,
        })

    return {
        "colegiado_id": colegiado_id,
        "fraccionamientos": resultado,
    }


@router.post("/fraccionamientos/{fracc_id}/marcar-perdido")
async def marcar_fracc_perdido(
    fracc_id: int,
    payload: MarcarPerdidoSchema,
    db: Session = Depends(get_db),
    current_member: Member = Depends(exigir_roles(*ROLES_PERDIDA, mensaje=MSG_SOLO_ADMIN_PERDIDA)),
):
    """
    Marca un fraccionamiento como perdido:
    1. Bloquea el fracc (FOR UPDATE) y valida estado.
    2. Restaura deudas originales vinculadas (idempotente).
    3. Aplica pagos previos a cuotas sobre originales (orden cronológico).
    4. Cancela cuotas del fracc (status='cancelled').
    5. Cambia estado del fracc a 'perdido' con fecha y motivo.
    """
    # Pérdida APAGADA por defecto (decisión del Colegio). Reversible: se habilita con
    # el parámetro fraccionamiento.perdida_habilitada = TRUE en parametros_sistema.
    # Sin la fila (o ante cualquier fallo de lectura) queda deshabilitada.
    from app.services import parametros_service as _PS
    try:
        _perdida_on = bool(_PS.get_param(db, "fraccionamiento", "perdida_habilitada", default=False))
    except Exception:
        _perdida_on = False
    if not _perdida_on:
        raise HTTPException(
            409,
            "La pérdida de fraccionamiento está deshabilitada por decisión del Colegio. "
            "Use Refinanciar o registre el pago."
        )

    # Lógica extraída a servicio reutilizable (mismo comportamiento). El endpoint
    # solo deriva el user_id y traduce el error de dominio a HTTPException.
    from app.services.fraccionamiento_perdida_service import (
        marcar_fracc_perdido_core, FraccPerdidoError,
    )
    user_id = current_member.user_id if current_member.user_id else current_member.id
    try:
        return marcar_fracc_perdido_core(db, fracc_id, payload.motivo, user_id)
    except FraccPerdidoError as e:
        raise HTTPException(e.status_code, e.detail)


@router.get("/fraccionamientos/{fracc_id}/perdida-preview")
async def perdida_preview(
    fracc_id: int,
    db: Session = Depends(get_db),
    current_member: Member = Depends(exigir_roles(*ROLES_PERDIDA, mensaje=MSG_SOLO_ADMIN_PERDIDA)),
):
    """Tanda 12 — vista previa de la pérdida (solo lectura): ya pagado, cuotas impagas que se
    cierran, deudas originales que se cierran, la deuda única que nace y la condición después."""
    from app.services import parametros_service as _PS
    try:
        _perdida_on = bool(_PS.get_param(db, "fraccionamiento", "perdida_habilitada", default=False))
    except Exception:
        _perdida_on = False
    if not _perdida_on:
        raise HTTPException(409, "La pérdida de fraccionamiento está deshabilitada por decisión del Colegio.")
    from app.services.fraccionamiento_perdida_service import previsualizar_perdida, FraccPerdidoError
    try:
        return previsualizar_perdida(db, fracc_id)
    except FraccPerdidoError as e:
        raise HTTPException(e.status_code, e.detail)


# ============================================================
# REFINANCIAMIENTO (reusa refinanciar_core; alcance = fracc SANOS)
# ============================================================

class RefinanciarRequest(BaseModel):
    monto_inicial: float
    num_cuotas: int
    deudas_adicionales_ids: List[int] = []
    metodo_pago_inicial: str = "efectivo"
    operacion_inicial: Optional[str] = None
    monto_cuota_mensual: Optional[float] = None
    acepta_riesgo: bool = False                 # tanda 43: plan migrado con saldo incierto (Parámetros = advertir)
    motivo_riesgo: Optional[str] = None


def _adicionales_exigibles(db, colegiado_id, solo_ids=None, organization_id=1, excluir_origen=None):
    """Deudas FUERA del plan que se pueden sumar a un refinanciamiento: vivas, con saldo, sin plan, pending/partial.
    Tanda 43: con las MISMAS reglas que Fraccionamiento (fraccionamiento_reglas.evaluar_deuda: no entran las del
    Acuerdo 007, las ordinarias futuras ni los tipos/conceptos excluidos en Parámetros). Antes exigía
    estado_notificacion = notificada/notif_tacita, que ninguna deuda tiene (todas no_notificada): la lista salía
    siempre vacía. excluir_origen: el «Saldo por pérdida» del propio plan (entra solo, no como adicional).
    Devuelve [(deuda, evaluación)]."""
    from app.services.fraccionamiento_reglas import evaluar_deuda
    from app.services.fraccionamiento_refinanciar_service import reglas_refinanciamiento
    q = db.query(Debt).filter(
        Debt.colegiado_id == colegiado_id,
        Debt.fraccionamiento_id == None,  # noqa: E711
        Debt.estado_gestion.in_(["vigente", "en_cobranza"]),
        Debt.status.in_(["pending", "partial"]),
        Debt.balance > 0,
    )
    if excluir_origen is not None:
        # fraccionamiento_id_origen no está mapeada en el ORM: SQL crudo
        _excl = [r[0] for r in db.execute(text("SELECT id FROM debts WHERE fraccionamiento_id_origen = :f"),
                                          {"f": excluir_origen}).fetchall()]
        if _excl:
            q = q.filter(~Debt.id.in_(_excl))
    if solo_ids is not None:
        q = q.filter(Debt.id.in_(solo_ids))
    R = reglas_refinanciamiento(db, organization_id or 1)
    hoy = datetime.now(PERU_TZ).date()
    out = []
    for d in q.order_by(Debt.periodo.asc().nullslast(), Debt.id.asc()).all():
        e = evaluar_deuda(d, R, hoy)
        if e.get("mostrar", True) and e.get("fraccionable", True):
            out.append((d, e))
    return out


@router.get("/fraccionamientos/{fracc_id}/refinanciar-preview")
async def refinanciar_preview(
    fracc_id: int,
    inicial: Optional[float] = Query(None),
    cuotas: Optional[int] = Query(None),
    adicionales: str = Query(""),
    db: Session = Depends(get_db),
    current_member: Member = Depends(require_secretaria),
):
    """Read-only: alimenta el modal. Devuelve saldo del viejo, si es SANO, la lista
    de deudas adicionales EXIGIBLES (checkboxes), y — si se pasan inicial+cuotas —
    el plan (`_planificar_refinanciamiento`, sin escrituras) con total/mensual/adv 20%."""
    from app.services.fraccionamiento_refinanciar_service import (
        _planificar_refinanciamiento, _es_sano, RefinanciarError,
        apto_para_refinanciar as _t41_apto,
        configuracion as _t37_cfg, verificar_elegible as _t37_eleg, saldo_base as _t37_saldo,
        reglas_refinanciamiento as _t37_reglas, tipo_plan as _t37_tipo, TIPO_TXT as _T37_TIPO_TXT,
        requiere_aprobacion as _t37_req, cadena as _t37_cadena, texto_cadena as _t37_texto_cadena,
        ordinal as _t37_ordinal,
    )
    from app.services.fraccionamiento_reglas import inicial_minima as _t37_ini_min
    old = db.query(Fraccionamiento).filter(Fraccionamiento.id == fracc_id).first()
    if not old:
        raise HTTPException(404, "Fraccionamiento no encontrado")
    # Tanda 37: ¿se puede refinanciar según Parámetros (tipo de plan, máximo por deuda, otro plan)?
    _cfg = _t37_cfg(db, old.organization_id)
    bloqueo = None
    _incierto = None
    try:
        _incierto = (_t37_eleg(db, old, _cfg) or {}).get("saldo_incierto")     # tanda 43
    except RefinanciarError as e:
        bloqueo = e.detail
    _tipo = _t37_tipo(old)

    # Tanda 43: las deudas fuera del plan se marcan como en Fraccionamiento (mismas reglas: ordinarias vencidas y
    # multas marcadas; las ordinarias vencidas del año, obligatorias si Parámetros lo dice; no se muestran las que no
    # entran: futuras, Acuerdo 007, tipos o conceptos excluidos).
    disponibles = []
    for d, _e in _adicionales_exigibles(db, old.colegiado_id, organization_id=old.organization_id, excluir_origen=old.id):
        disponibles.append({"id": d.id, "concept": d.concept, "periodo": d.periodo, "debt_type": d.debt_type,
                            "balance": float(d.balance or 0),
                            "preseleccionada": bool(_e.get("preseleccionada")), "bloqueada": bool(_e.get("bloqueada")),
                            "categoria": _e.get("categoria")})

    # Tanda 12: al abrir, sin escribir nada, se ve el total a refinanciar y su detalle
    # (cuotas impagas del plan) y el plan nuevo con valores sugeridos.
    from app.services.fraccionamiento_service import _resolver_parametros_fracc
    _dmin, _cmin, _cmax, _pct = _resolver_parametros_fracc(db, old.organization_id)
    _R = _t37_reglas(db, old.organization_id)
    _hoy = datetime.now(PERU_TZ).date()
    impagas = [{"numero": c.numero_cuota, "vence": c.fecha_vencimiento.isoformat() if c.fecha_vencimiento else None,
                "monto": float(c.monto or 0), "vencida": bool(c.fecha_vencimiento and c.fecha_vencimiento < _hoy)}
               for c in db.query(FraccionamientoCuota).filter(FraccionamientoCuota.fraccionamiento_id == fracc_id,
                                                              FraccionamientoCuota.pagada.isnot(True))
                                                      .order_by(FraccionamientoCuota.numero_cuota).all()]
    if old.estado != "activo":
        impagas = []          # tanda 37: un plan perdido ya no tiene cuotas que cobrar (se refinancia su saldo por pérdida)
    _saldo = _t37_saldo(db, old)

    def _t43_sugerir(base):
        ini = _t37_ini_min(base, _R)         # fórmula congelada; % y piso propios del refinanciamiento si los hay
        n_sug = 2
        for n in range(min(12, int(_cmax)), 1, -1):      # el mayor N (≤ 12) cuya cuota alcanza el mínimo
            if (base - ini) / n >= _cmin:
                n_sug = n
                break
        return ini, n_sug
    ini_sugerida, cuotas_sugeridas = _t43_sugerir(_saldo)
    # Tanda 43: las deudas fuera del plan vienen marcadas: el modal usa la sugerencia sobre saldo + marcadas.
    _base_sug = round(_saldo + sum(a["balance"] for a in disponibles if a.get("preseleccionada")), 2)
    ini_sug_marcadas, cuotas_sug_marcadas = _t43_sugerir(_base_sug)
    if inicial is None and cuotas is None:
        inicial, cuotas = ini_sugerida, cuotas_sugeridas

    plan, plan_error = None, None
    if inicial is not None and cuotas is not None and not bloqueo:
        ids = [int(x) for x in adicionales.split(",") if x.strip().lstrip("-").isdigit()]
        try:
            plan = _planificar_refinanciamiento(db, fracc_id, ids, float(inicial), int(cuotas))
        except RefinanciarError as e:
            plan_error = e.detail

    return {
        "fracc_viejo_id": old.id,
        "numero_solicitud": old.numero_solicitud,
        "estado": old.estado,
        "sano": _t41_apto(db, old),        # tanda 41: un plan perdido por acta ya está conciliado
        "saldo_incierto": _incierto,       # tanda 43: plan migrado (advertir / permitir); None si no aplica o bloquea
        "old_saldo": _saldo,
        # Tanda 37
        "bloqueo": bloqueo,
        "tipo_plan": _tipo,
        "tipo_texto": _T37_TIPO_TXT.get(_tipo) if _tipo else None,
        "orden_texto": "%s refinanciamiento" % _t37_ordinal(len(_t37_cadena(db, old.id)) + 1),
        "cadena_texto": _t37_texto_cadena([{"numero": old.numero_solicitud or "plan #%s" % old.id}] + _t37_cadena(db, old.id)),
        "nivel_aprobacion": _cfg["nivel_aprobacion"],
        "requiere_aprobacion": _t37_req(_cfg, _saldo),
        "inicial_pct_texto": "{:g} %".format(round(_R["inicial_pct"] * 100, 4)) + (
            (" o S/ %s" % ("{:,.0f}".format(_R["inicial_monto_min"]))) if _R["inicial_monto_min"] > 0 else ""),
        "cuotas_impagas": impagas,
        "cuotas_vencidas": sum(1 for x in impagas if x["vencida"]),
        "inicial_sugerida": ini_sugerida,
        "cuotas_sugeridas": cuotas_sugeridas,
        "inicial_sugerida_marcadas": ini_sug_marcadas,     # tanda 43: con las deudas fuera del plan ya marcadas
        "cuotas_sugeridas_marcadas": cuotas_sug_marcadas,
        "total_marcadas": _base_sug,
        "adicionales_disponibles": disponibles,
        "plan": plan,
        "plan_error": plan_error,
    }


@router.post("/fraccionamientos/{fracc_id}/refinanciar")
async def refinanciar(
    fracc_id: int,
    datos: RefinanciarRequest,
    db: Session = Depends(get_db),
    current_member: Member = Depends(require_secretaria),
):
    """Ejecuta refinanciar_core (atómico). Guard de exigibilidad de las adicionales
    en la capa router (sin tocar el core)."""
    from app.services.fraccionamiento_refinanciar_service import (
        refinanciar_core, RefinanciarError,
    )
    old = db.query(Fraccionamiento).filter(Fraccionamiento.id == fracc_id).first()
    if not old:
        raise HTTPException(404, "Fraccionamiento no encontrado")

    if datos.deudas_adicionales_ids:
        exig = {d.id for d, _e in _adicionales_exigibles(
            db, old.colegiado_id, solo_ids=datos.deudas_adicionales_ids,
            organization_id=old.organization_id, excluir_origen=old.id)}
        no_exig = set(datos.deudas_adicionales_ids) - exig
        if no_exig:
            raise HTTPException(
                400,
                "Alguna deuda elegida no se puede sumar (ya está en un plan, está pagada o no entra según las reglas "
                f"de Fraccionamiento): {sorted(no_exig)}. Cierre y vuelva a abrir Refinanciar."
            )

    user_id = current_member.user_id if current_member.user_id else current_member.id
    try:
        return refinanciar_core(
            db, fracc_id, datos.deudas_adicionales_ids, datos.monto_inicial,
            datos.num_cuotas, user_id,
            monto_cuota_mensual=datos.monto_cuota_mensual,
            metodo_pago_inicial=datos.metodo_pago_inicial,
            operacion_inicial=datos.operacion_inicial,
            acepta_riesgo=datos.acepta_riesgo,          # tanda 43
            motivo_riesgo=datos.motivo_riesgo,
            actor_rol=getattr(current_member, "role", None),
        )
    except RefinanciarError as e:
        raise HTTPException(e.status_code, e.detail)


# ── Tanda 43: informe «refinanciamientos creados con saldo incierto» (solo lectura) ─────────────────────────────
_T43_ROLES_INFORME = ("admin", "tesorero", "decano", "sote")


@router.get("/refinanciamientos/saldo-incierto")
async def t43_informe_saldo_incierto(
    formato: str = Query("json"),
    db: Session = Depends(get_db),
    current_member: Member = Depends(exigir_roles(*_T43_ROLES_INFORME,
                                                  mensaje="Este informe lo ven Administración, Tesorería y el Decano.")),
):
    """Refinanciamientos creados sobre un plan migrado con saldo incierto: colegiado, plan, saldo, quién aceptó el
    riesgo, cuándo y con qué motivo (de la Auditoría, acción refi_saldo_incierto). formato=csv para Excel."""
    from app.services.fraccionamiento_refinanciar_service import ACCION_SALDO_INCIERTO
    filas = db.execute(text("""
        SELECT a.created_at, a.actor_nombre, a.actor_rol, a.monto, a.detalle, a.entidad_id,
               f.estado, f.numero_solicitud, c.codigo_matricula, c.apellidos_nombres
        FROM audit_log_finanzas a
        LEFT JOIN fraccionamientos f ON f.id = a.entidad_id
        LEFT JOIN colegiados c ON c.id = f.colegiado_id
        WHERE a.accion = :acc AND a.organization_id = :org
        ORDER BY a.created_at DESC, a.id DESC"""), {"acc": ACCION_SALDO_INCIERTO,
                                                    "org": current_member.organization_id or 1}).fetchall()

    def _v(det, k):
        try:
            return ((det or {}).get("cambios") or {}).get(k, {}).get("despues")
        except Exception:
            return None

    out = []
    for r in filas:
        det = r.detalle or {}
        out.append({
            "fecha": r.created_at.astimezone(PERU_TZ).strftime("%d/%m/%Y %H:%M") if r.created_at else "",
            "matricula": r.codigo_matricula, "colegiado": r.apellidos_nombres,
            "plan_migrado": _v(det, "plan_migrado"),
            "plan_nuevo": r.numero_solicitud or ("propuesta #%s" % r.entidad_id),
            "estado_actual": r.estado,
            "saldo_incierto": float(r.monto or 0),
            "total_refinanciado": _v(det, "total_refinanciado"),
            "aviso_reforzado": _v(det, "aviso_reforzado"),
            "acepto": "%s (%s)" % (r.actor_nombre or "—", r.actor_rol or "—"),
            "motivo": det.get("motivo") or "",
            "nota_migracion": _v(det, "nota_migracion"),
            "modo": _v(det, "modo"),
        })
    if (formato or "").lower() != "csv":
        return {"refinanciamientos": out, "total": len(out)}
    import csv as _t43_csv
    import io as _t43_io
    buf = _t43_io.StringIO()
    w = _t43_csv.writer(buf, delimiter=";")
    cab = [("fecha", "Fecha (Lima)"), ("matricula", "Matrícula"), ("colegiado", "Colegiado"),
           ("plan_migrado", "Plan migrado"), ("plan_nuevo", "Plan nuevo"), ("estado_actual", "Estado actual"),
           ("saldo_incierto", "Saldo incierto (S/)"), ("total_refinanciado", "Total refinanciado (S/)"),
           ("aviso_reforzado", "Aviso reforzado"), ("acepto", "Aceptó el riesgo"), ("motivo", "Motivo"),
           ("nota_migracion", "Nota de la migración"), ("modo", "Parámetro")]
    w.writerow([c[1] for c in cab])
    for f in out:
        w.writerow(["" if f.get(k) is None else f.get(k) for k, _ in cab])
    from fastapi.responses import Response as _T43Resp
    return _T43Resp(content="\ufeff" + buf.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="refinanciamientos_saldo_incierto.csv"'})


def _t37_info_plan(db, fracc):
    """Tanda 37: cadena de refinanciamientos del plan (y aprobación si es propuesta). Nunca lanza."""
    try:
        from app.services.fraccionamiento_refinanciar_service import info_plan
        return info_plan(db, fracc)
    except Exception as e:
        logger.error("[t37] no se pudo leer la cadena del plan %s: %s", getattr(fracc, "id", "?"), e)
        return None


@router.post("/fraccionamientos/{fracc_id}/aprobar-refinanciamiento")
async def t37_aprobar_refinanciamiento(
    fracc_id: int,
    db: Session = Depends(get_db),
    current_member: Member = Depends(require_secretaria),
):
    """Tanda 37: aprobación de una propuesta de refinanciamiento (Parámetros «previa» o «por umbral»).
    Solo administrador o tesorero (nunca sote), distinto de quien la creó."""
    from app.services.fraccionamiento_refinanciar_service import aprobar, RefinanciarError
    user_id = current_member.user_id if current_member.user_id else current_member.id
    try:
        return aprobar(db, fracc_id, user_id=user_id, rol=current_member.role)
    except RefinanciarError as e:
        raise HTTPException(e.status_code, e.detail)


# ============================================================
# REVISIÓN DE PENDIENTES
# ============================================================

from sqlalchemy import text as sa_text


class ResolverRevisionRequest(BaseModel):
    id: int
    accion: str  # 'resolver' | 'descartar'
    notas: Optional[str] = None


@router.get("/revisiones")
async def listar_revisiones(
    estado: Optional[str] = Query(None),
    motivo: Optional[str] = Query(None),
    anio_origen: Optional[str] = Query(None),
    matricula: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    per_page: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
    current_member: Member = Depends(require_secretaria),
):
    """Lista paginada de revision_pendiente con filtros."""
    where_clauses = []
    params = {}

    if estado:
        where_clauses.append("r.estado = :estado")
        params["estado"] = estado
    if motivo:
        where_clauses.append("r.motivo = :motivo")
        params["motivo"] = motivo
    if anio_origen:
        where_clauses.append("r.anio_origen = :anio_origen")
        params["anio_origen"] = anio_origen
    if matricula:
        where_clauses.append("r.matricula ILIKE :matricula")
        params["matricula"] = f"%{matricula.strip()}%"

    where_sql = (" AND ".join(where_clauses)) if where_clauses else "1=1"

    # Total
    count_row = db.execute(
        sa_text(f"SELECT COUNT(*) FROM revision_pendiente r WHERE {where_sql}"),
        params,
    ).scalar()
    total = int(count_row or 0)

    # Datos paginados
    offset = (page - 1) * per_page
    params["limit"] = per_page
    params["offset"] = offset

    rows = db.execute(sa_text(f"""
        SELECT r.*,
               c.apellidos_nombres,
               c.id AS colegiado_id
        FROM revision_pendiente r
        LEFT JOIN colegiados c
            ON c.codigo_matricula = r.matricula
           AND c.organization_id = r.organization_id
        WHERE {where_sql}
        ORDER BY r.id ASC
        LIMIT :limit OFFSET :offset
    """), params).mappings().all()

    items = []
    for row in rows:
        items.append({
            "id": row["id"],
            "matricula": row["matricula"],
            "concepto": row["concepto"],
            "periodo_raw": row["periodo_raw"],
            "importe": float(row["importe"] or 0),
            "motivo": row["motivo"],
            "forma_pago": row["forma_pago"],
            "anio_origen": row["anio_origen"],
            "estado": row["estado"],
            "notas_resolucion": row["notas_resolucion"],
            "created_at": a_lima(row["created_at"]) if row["created_at"] else None,
            "apellidos_nombres": row.get("apellidos_nombres") or None,
            "colegiado_id": row.get("colegiado_id") or None,
        })

    return {
        "items": items,
        "total": total,
        "page": page,
        "per_page": per_page,
        "total_pages": max(1, -(-total // per_page)),
    }


@router.post("/resolver-revision")
async def resolver_revision(
    datos: ResolverRevisionRequest,
    db: Session = Depends(get_db),
    current_member: Member = Depends(require_secretaria),
):
    """Marca una revisión pendiente como resuelta o descartada."""
    if datos.accion not in ("resolver", "descartar"):
        raise HTTPException(400, "Acción debe ser 'resolver' o 'descartar'")

    ahora = datetime.now(PERU_TZ)
    nuevo_estado = "resuelto" if datos.accion == "resolver" else "descartado"

    result = db.execute(sa_text("""
        UPDATE revision_pendiente
        SET estado = :estado,
            resuelto_por = :member_id,
            fecha_resolucion = :ahora,
            notas_resolucion = :notas
        WHERE id = :id AND estado = 'pendiente'
    """), {
        "estado": nuevo_estado,
        "member_id": current_member.user_id,
        "ahora": ahora,
        "notas": datos.notas or "",
        "id": datos.id,
    })
    db.commit()

    if result.rowcount == 0:
        raise HTTPException(404, "Revisión no encontrada o ya resuelta")

    return {
        "ok": True,
        "mensaje": f"Revisión #{datos.id} marcada como {nuevo_estado}.",
    }


@router.get("/revisiones/stats")
async def revisiones_stats(
    db: Session = Depends(get_db),
    current_member: Member = Depends(require_secretaria),
):
    """Estadísticas de revisiones pendientes: total, por motivo y por año."""
    total_row = db.execute(sa_text(
        "SELECT COUNT(*) FROM revision_pendiente WHERE estado = 'pendiente'"
    )).scalar()
    total_pendiente = int(total_row or 0)

    por_motivo_rows = db.execute(sa_text("""
        SELECT motivo, COUNT(*) AS cant
        FROM revision_pendiente
        WHERE estado = 'pendiente'
        GROUP BY motivo
        ORDER BY cant DESC
    """)).all()
    por_motivo = {row[0]: int(row[1]) for row in por_motivo_rows}

    por_anio_rows = db.execute(sa_text("""
        SELECT anio_origen, COUNT(*) AS cant
        FROM revision_pendiente
        WHERE estado = 'pendiente'
        GROUP BY anio_origen
        ORDER BY anio_origen DESC
    """)).all()
    por_anio = {row[0]: int(row[1]) for row in por_anio_rows}

    return {
        "total_pendiente": total_pendiente,
        "por_motivo": por_motivo,
        "por_anio": por_anio,
    }


# ============================================================
# HISTORIAL DE PAGOS + REVERTIR PAGO SIN COMPROBANTE
# ============================================================

import re as _re_pagos

_DEBT_IDS_RE = _re_pagos.compile(r"\[DEBT_IDS:([\d,]+)\]")


def _debt_ids_from_notes(notes: Optional[str]) -> List[int]:
    if not notes:
        return []
    m = _DEBT_IDS_RE.search(notes)
    if not m:
        return []
    return [int(x) for x in m.group(1).split(",") if x.strip().isdigit()]


@router.get("/pagos/{colegiado_id}")
async def listar_pagos_colegiado(
    colegiado_id: int,
    db: Session = Depends(get_db),
    current_member: Member = Depends(require_secretaria),
):
    """Historial de pagos del colegiado con flag tiene_comprobante."""
    colegiado = db.query(Colegiado).filter(Colegiado.id == colegiado_id).first()
    if not colegiado:
        raise HTTPException(404, detail="Colegiado no encontrado")

    pagos = (
        db.query(Payment)
        .filter(Payment.colegiado_id == colegiado_id)
        .order_by(Payment.created_at.desc())
        .limit(200)
        .all()
    )

    pagos_ids = [p.id for p in pagos]
    comps_por_pago = {}
    if pagos_ids:
        comps = db.query(Comprobante).filter(
            Comprobante.payment_id.in_(pagos_ids),
            Comprobante.tipo.in_(["01", "03"]),
        ).all()
        for c in comps:
            comps_por_pago[c.payment_id] = {
                "id": c.id,
                "serie": c.serie,
                "numero": c.numero,
                "numero_formato": f"{c.serie}-{str(c.numero).zfill(8)}",
                "tipo": c.tipo,
                "status": c.status,
            }

    mapa_deudas = mapa_deudas_para_notas(db, [p.notes for p in pagos])
    from app.services.comprobante_simulado import por_pagos as _demo_por_pagos
    demo_por_pago = _demo_por_pagos(db, pagos_ids)   # tanda 19: comprobantes simulados, tabla propia

    # Fecha de pago (payments.paid_at, no mapeada en el ORM): la que escribió quien
    # registró. La lista sigue ORDENADA y fechada por registro (created_at).
    fechas_pago = {}
    if pagos_ids:
        for fila in db.execute(text("SELECT id, paid_at FROM payments WHERE id = ANY(:ids) AND paid_at IS NOT NULL"),
                               {"ids": pagos_ids}):
            fechas_pago[fila.id] = fila.paid_at.strftime("%d/%m/%Y")

    return {
        "pagos": [
            {
                "id": p.id,
                "fecha_pago": fechas_pago.get(p.id),
                "monto": float(p.amount or 0),
                "metodo_pago": p.payment_method,
                "operation_code": p.operation_code,
                "fecha": p.created_at.replace(tzinfo=timezone.utc).astimezone(PERU_TZ).strftime("%d/%m/%Y %H:%M") if p.created_at else "",
                "status": p.status,
                "notes": p.notes,  # crudo (interno; NO mostrar — usar concepto_legible)
                # concepto_legible: resumen para el vistazo · conceptos_detalle: lista COMPLETA (expandible).
                "concepto_legible": descripcion_legible(p.notes, mapa_deudas),
                "conceptos_detalle": conceptos_detalle(p.notes, mapa_deudas),
                "comprobante": comps_por_pago.get(p.id),
                "comprobante_demo": demo_por_pago.get(p.id),   # tanda 19: simulado (DEMOSTRACIÓN), aparte del real
                "tiene_comprobante": p.id in comps_por_pago,
            }
            for p in pagos
        ]
    }


@router.post("/pagos/{pago_id}/revertir")
async def revertir_pago(
    pago_id: int,
    body: dict = Body(...),
    db: Session = Depends(get_db),
    current_member: Member = Depends(require_correccion),
):
    """Revierte un pago sin comprobante SUNAT: deudas vuelven a pendiente."""
    pago = db.query(Payment).filter(Payment.id == pago_id).first()
    if not pago:
        raise HTTPException(status_code=404, detail="Pago no encontrado")

    if pago.status == "reverted":
        raise HTTPException(status_code=400, detail="Este pago ya fue revertido")

    comp = db.query(Comprobante).filter(
        Comprobante.payment_id == pago_id,
        Comprobante.tipo.in_(["01", "03"]),
    ).first()
    if comp:
        raise HTTPException(
            status_code=400,
            detail="Este pago tiene comprobante SUNAT. Use Anular desde /caja."
        )

    motivo = (body.get("motivo") or "").strip()
    if not motivo:
        raise HTTPException(status_code=400, detail="Debe indicar el motivo")

    operador_dni = ""
    if current_member and current_member.user:
        operador_dni = getattr(current_member.user, "public_id", "") or ""
    ahora = datetime.now(PERU_TZ)

    deuda_ids = _debt_ids_from_notes(pago.notes)
    if not deuda_ids and pago.related_debt_id:
        deuda_ids = [pago.related_debt_id]

    deudas_revertidas: List[int] = []
    if deuda_ids:
        deudas = db.query(Debt).filter(Debt.id.in_(deuda_ids)).all()
        for d in deudas:
            d.status = "pending"
            d.balance = d.amount
            d.notes = (d.notes or "") + (
                f"\n[SECRETARIA:{operador_dni}] Pago #{pago.id} revertido "
                f"{ahora.strftime('%d/%m/%Y %H:%M')} — {motivo}"
            )
            deudas_revertidas.append(d.id)

    # Si el pago cubría cuotas de un plan (p. ej. registradas por Secretaría, sin
    # comprobante): la cuota, el saldo del plan y la deuda espejo vuelven atrás.
    from app.services.fraccionamiento_service import (
        revertir_cuotas_por_pago, aplicar_habilidad_tras_reversion,
    )
    cuotas_fx_revertidas = revertir_cuotas_por_pago(db, pago.id, etiqueta=f"reversión: {motivo}"[:120])

    pago.status = "reverted"
    pago.notes = (pago.notes or "") + (
        f" | REVERTIDO {ahora.strftime('%d/%m/%Y %H:%M')} por DNI:{operador_dni}: {motivo}"
    )

    await log_audit_finanzas(
        db,
        organization_id=pago.organization_id,
        accion="revertir_pago",
        entidad_tipo="payments",
        entidad_id=pago.id,
        current_user=current_member,
        cambios={
            "status": {"antes": "approved", "despues": "reverted"},
            "deudas_revertidas": deudas_revertidas,
        },
        motivo=motivo,
        colegiado_id=pago.colegiado_id,
        monto=float(pago.amount or 0),
    )

    db.commit()

    # Reevaluar condición del colegiado
    colegiado = db.query(Colegiado).filter(Colegiado.id == pago.colegiado_id).first()
    if colegiado:
        if cuotas_fx_revertidas:
            aplicar_habilidad_tras_reversion(db, colegiado, cuotas_fx_revertidas, {"id": pago.organization_id, "config": {}})
        else:
            sincronizar_condicion(db, colegiado, {})
        db.commit()

    return {
        "ok": True,
        "mensaje": f"Pago #{pago.id} revertido. {len(deudas_revertidas)} deuda(s) vueltas a pendiente.",
        "deudas_revertidas": deudas_revertidas,
    }


# ═══════════════════════════════════════════════════════════════
# IMPORTADOR CSV MASIVO DE CORRECCIONES (zClaude-43)
# ═══════════════════════════════════════════════════════════════

import csv as _csv
import io as _io
import re as _re

_TIPO_MANUAL = {"quitar_concepto", "modificar_concepto", "revertir_pago"}
_TIPOS_NO_EJECUTABLES = _TIPO_MANUAL | {"no_soportado"}


def _normalizar_tipo_operacion(raw: str) -> str:
    t = (raw or "").strip().upper()
    if not t:
        return "no_soportado"
    # Fraccionamiento primero (puede contener palabra "AGREGAR")
    if "FRACC" in t:
        return "agregar_fraccionamiento"
    if "REVERTIR" in t:
        return "revertir_pago"
    if "MODIFICAR MONTO" in t or "MODIFICAR PAGO" in t or t == "MODIFICAR":
        return "modificar_monto"
    if "MODIFICAR CONCEPTO" in t:
        return "modificar_concepto"
    if "QUITAR" in t or "BORRAR" in t:
        return "quitar_concepto"
    if "SUSPENDIDO" in t or "INACTIVO" in t or "SUSPENDER" in t or "INACTIVAR" in t:
        return "cambiar_estado"
    if "MULTA" in t or "AGREGAR DEUDA" in t or "FALTA AGREGAR" in t or "AGREGAR" in t:
        return "agregar_deuda"
    return "no_soportado"


def _parsear_monto(raw: str):
    if not raw:
        return None
    s = raw.replace("S/", "").replace("s/", "").strip()
    # "1.234,56" → "1234.56"
    if "," in s and "." in s:
        s = s.replace(".", "").replace(",", ".")
    elif "," in s:
        s = s.replace(",", ".")
    s = s.replace(" ", "")
    try:
        return round(float(s), 2)
    except (ValueError, TypeError):
        return None


def _parsear_fecha_es(raw: str):
    """Acepta dd/mm/yyyy o d/m/yyyy o yyyy-mm-dd. None si falla."""
    if not raw:
        return None
    raw = raw.strip()
    for fmt in ("%d/%m/%Y", "%d-%m-%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(raw, fmt).date()
        except ValueError:
            continue
    return None


def _parsear_cuotas_de_descripcion(descripcion: str, fallback_total):
    """
    Extrae '5 cuotas de 100 y 1 cuota de 80' → [100,100,100,100,100,80].
    Si no se puede → devuelve fallback (una sola cuota con fallback_total).
    """
    cuotas = []
    if descripcion:
        for m in _re.finditer(
            r"(\d+)\s+cuotas?\s+de\s+([\d\.,]+)",
            descripcion,
            flags=_re.IGNORECASE,
        ):
            cantidad = int(m.group(1))
            valor = _parsear_monto(m.group(2))
            if valor is not None:
                cuotas.extend([valor] * cantidad)
    if not cuotas and fallback_total:
        cuotas = [float(fallback_total)]
    return cuotas


@page_router.get("/secretaria/importar", response_class=HTMLResponse)
async def pagina_importar(
    request: Request,
    current_member: Member = Depends(require_sote),
):
    return templates.TemplateResponse("pages/secretaria_importar.html", {"request": request})


@router.post("/importar/parsear")
async def importar_parsear(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_member: Member = Depends(require_sote),
):
    """
    Lee el CSV (sep ';', encoding utf-8 o latin-1) y retorna las operaciones
    detectadas sin ejecutar nada. Fila sin código en col 0 hereda del anterior.
    """
    contenido = await file.read()
    texto = None
    for enc in ("utf-8-sig", "utf-8", "latin-1"):
        try:
            texto = contenido.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if texto is None:
        return {"ok": False, "error": "No se pudo decodificar el archivo"}

    lector = _csv.reader(_io.StringIO(texto), delimiter=";")

    org = db.query(Organization).first()
    org_id = org.id if org else None

    operaciones = []
    codigo_actual = None
    cod_re = _re.compile(r"^\d{1,3}-\d+$")

    # Cache para evitar hitear N veces la BD con el mismo código
    cache_colegiado = {}

    for i, cols in enumerate(lector, start=1):
        # Limpiar columnas
        cols = [(c or "").strip() for c in cols]
        if not any(cols):
            continue

        raw_cod = cols[0] if cols else ""
        if cod_re.match(raw_cod):
            codigo_actual = raw_cod
        elif not codigo_actual:
            # Fila de comentario global al inicio — omitir
            continue

        tipo_raw = cols[1] if len(cols) > 1 else ""
        descripcion = cols[2] if len(cols) > 2 else ""
        monto_raw = cols[3] if len(cols) > 3 else ""
        fechas_raw = [c for c in cols[4:] if c]

        monto = _parsear_monto(monto_raw)
        tipo = _normalizar_tipo_operacion(tipo_raw)

        colegiado = cache_colegiado.get(codigo_actual)
        if colegiado is None and codigo_actual and org_id:
            colegiado = db.query(Colegiado).filter(
                Colegiado.codigo_matricula == codigo_actual,
                Colegiado.organization_id == org_id,
            ).first()
            cache_colegiado[codigo_actual] = colegiado

        operaciones.append({
            "fila": i,
            "codigo": codigo_actual,
            "colegiado_id": colegiado.id if colegiado else None,
            "colegiado_nombre": colegiado.apellidos_nombres if colegiado else None,
            "colegiado_encontrado": colegiado is not None,
            "tipo": tipo,
            "tipo_raw": tipo_raw,
            "descripcion": descripcion,
            "monto": monto,
            "monto_raw": monto_raw,
            "fechas": fechas_raw,
            "estado": "pendiente",
            "mensaje": None,
        })

    return {"ok": True, "total": len(operaciones), "operaciones": operaciones}


# ─────────── EJECUTORES POR TIPO ───────────

def _ejec_agregar_fraccionamiento(op: dict, db: Session, current_member: Member, org_id: int) -> dict:
    colegiado = db.query(Colegiado).filter(Colegiado.id == op["colegiado_id"]).first()
    if not colegiado:
        return {"estado": "error", "mensaje": "Colegiado no encontrado"}

    # Idempotencia: no reimportar la misma fila del mismo CSV.
    # Se marca con sufijo en numero_solicitud (FRACC-YYYY-NNNN-CSV-FILA-N).
    marca_fila = f"CSV-FILA-{op['fila']}"
    existe = db.query(Fraccionamiento).filter(
        Fraccionamiento.colegiado_id == colegiado.id,
        Fraccionamiento.numero_solicitud.ilike(f"%{marca_fila}%"),
    ).first()
    if existe:
        return {"estado": "error", "mensaje": f"Ya importado antes (fracc #{existe.id})"}

    cuotas_montos = _parsear_cuotas_de_descripcion(op["descripcion"], op["monto"])
    fechas = [_parsear_fecha_es(f) for f in op["fechas"]]
    fechas = [f for f in fechas if f is not None]

    if not cuotas_montos:
        return {"estado": "error", "mensaje": "No se pudo determinar cuotas"}
    if not fechas:
        return {"estado": "error", "mensaje": "No hay fechas de vencimiento válidas"}

    # Ajustar longitud — si hay más cuotas que fechas, extender fechas con +1 mes
    while len(fechas) < len(cuotas_montos):
        fechas.append(fechas[-1] + timedelta(days=30))
    cuotas_montos = cuotas_montos[:len(fechas)]
    fechas = fechas[:len(cuotas_montos)]

    total = round(sum(cuotas_montos), 2)
    cuota_ini = round(cuotas_montos[0], 2)
    saldo_fracc = round(total - cuota_ini, 2)

    ahora = datetime.now(PERU_TZ)
    anio = ahora.year
    # Número de solicitud único importado
    secuencia = db.query(Fraccionamiento).filter(
        Fraccionamiento.organization_id == org_id,
        Fraccionamiento.numero_solicitud.like(f"FRACC-{anio}-%"),
    ).count() + 1
    numero_solicitud = f"FRACC-{anio}-{str(secuencia).zfill(4)}-{marca_fila}"

    fracc = Fraccionamiento(
        organization_id=org_id,
        colegiado_id=colegiado.id,
        numero_solicitud=numero_solicitud,
        fecha_solicitud=ahora.date(),
        deuda_total_original=total,
        cuota_inicial=cuota_ini,
        cuota_inicial_pagada=False,
        saldo_a_fraccionar=saldo_fracc,
        num_cuotas=len(cuotas_montos),
        monto_cuota=round(cuotas_montos[1] if len(cuotas_montos) > 1 else cuota_ini, 2),
        cuotas_pagadas=0,
        cuotas_atrasadas=0,
        saldo_pendiente=total,
        fecha_inicio=fechas[0],
        fecha_fin_estimada=fechas[-1],
        proxima_cuota_fecha=fechas[0],
        proxima_cuota_numero=1,
        estado="activo",
        base_legal_referencia=f"CSV import fila {op['fila']}"[:100],
        created_by=current_member.user_id,
    )
    db.add(fracc)
    db.flush()

    for idx, (valor, fecha) in enumerate(zip(cuotas_montos, fechas), start=1):
        cuota = FraccionamientoCuota(
            fraccionamiento_id=fracc.id,
            numero_cuota=idx,
            monto=float(valor),
            fecha_vencimiento=fecha,
            pagada=False,
        )
        db.add(cuota)

    return {
        "estado": "ok",
        "mensaje": f"Fracc #{fracc.id} creado: {len(cuotas_montos)} cuotas, total S/ {total:.2f}",
    }


def _ejec_agregar_deuda(op: dict, db: Session, current_member: Member, org_id: int) -> dict:
    if not op["monto"] or op["monto"] <= 0:
        return {"estado": "error", "mensaje": "Monto inválido o vacío"}

    concept = (op["descripcion"] or "Deuda").strip()[:255]
    tipo_raw_upper = (op["tipo_raw"] or "").upper()
    debt_type = "multa" if "MULTA" in tipo_raw_upper else "otro"

    # Intentar detectar periodo YYYY-MM dentro de la descripción
    periodo = None
    m = _re.search(r"(20\d{2})[-/](\d{1,2})", op["descripcion"] or "")
    if m:
        periodo = f"{m.group(1)}-{int(m.group(2)):02d}"

    marca = f"[CSV-IMPORT fila {op['fila']}]"
    existe = db.query(Debt).filter(
        Debt.colegiado_id == op["colegiado_id"],
        Debt.notes.ilike(f"%{marca}%"),
    ).first()
    if existe:
        return {"estado": "error", "mensaje": f"Ya importada antes (deuda #{existe.id})"}

    nueva = Debt(
        organization_id=org_id,
        colegiado_id=op["colegiado_id"],
        concept=concept,
        amount=Decimal(str(op["monto"])),
        balance=Decimal(str(op["monto"])),
        status="pending",
        debt_type=debt_type,
        periodo=periodo,
        notes=f"{marca} {op['descripcion']}"[:500],
    )
    db.add(nueva)
    db.flush()
    return {"estado": "ok", "mensaje": f"Deuda #{nueva.id} creada S/ {float(op['monto']):.2f}"}


def _ejec_modificar_monto(op: dict, db: Session, current_member: Member, org_id: int) -> dict:
    if op["monto"] is None or op["monto"] < 0:
        return {"estado": "error", "mensaje": "Monto inválido"}

    # Estrategia conservadora: buscar la deuda pendiente más reciente que coincida
    # en periodo (si el descriptor lo incluye) o la más antigua pendiente.
    q = db.query(Debt).filter(
        Debt.colegiado_id == op["colegiado_id"],
        Debt.status.in_(["pending", "partial"]),
    )
    m = _re.search(r"(20\d{2})[-/](\d{1,2})", op["descripcion"] or "")
    if m:
        periodo = f"{m.group(1)}-{int(m.group(2)):02d}"
        q = q.filter(Debt.periodo == periodo)

    deuda = q.order_by(Debt.periodo.asc().nullslast(), Debt.id.asc()).first()
    if not deuda:
        return {"estado": "error", "mensaje": "No se encontró deuda pendiente para modificar"}

    monto_anterior = float(deuda.amount or 0)
    saldo_pagado = monto_anterior - float(deuda.balance or 0)
    nuevo = float(op["monto"])
    nuevo_balance = max(0.0, nuevo - saldo_pagado)

    deuda.amount = Decimal(str(nuevo))
    deuda.balance = Decimal(str(nuevo_balance))
    if nuevo_balance == 0 and saldo_pagado > 0:
        deuda.status = "paid"
    elif nuevo_balance > 0 and saldo_pagado > 0:
        deuda.status = "partial"
    deuda.notes = (deuda.notes or "") + (
        f"\n[CSV-IMPORT fila {op['fila']}] Monto: S/ {monto_anterior:.2f} → S/ {nuevo:.2f}"
    )
    return {
        "estado": "ok",
        "mensaje": f"Deuda #{deuda.id} monto {monto_anterior:.2f} → {nuevo:.2f}",
    }


def _ejec_cambiar_estado(op: dict, db: Session, current_member: Member, org_id: int) -> dict:
    colegiado = db.query(Colegiado).filter(Colegiado.id == op["colegiado_id"]).first()
    if not colegiado:
        return {"estado": "error", "mensaje": "Colegiado no encontrado"}

    t_upper = (op["tipo_raw"] or "").upper() + " " + (op["descripcion"] or "").upper()
    if "SUSPEND" in t_upper:
        nueva = "suspendido"
    elif "INACTIV" in t_upper:
        nueva = "inhabil"
    else:
        return {"estado": "error", "mensaje": "No se pudo inferir el estado destino"}

    anterior = colegiado.condicion
    if anterior == nueva:
        return {"estado": "ok", "mensaje": f"Ya estaba '{nueva}' — sin cambios"}

    colegiado.condicion = nueva
    if hasattr(colegiado, "fecha_actualizacion_condicion"):
        colegiado.fecha_actualizacion_condicion = datetime.now(PERU_TZ)
    if nueva != "habil":
        colegiado.habilidad_vence = None
        colegiado.motivo_inhabilidad = f"[CSV-IMPORT fila {op['fila']}] {op['descripcion']}"[:500]
    return {"estado": "ok", "mensaje": f"Condición: {anterior} → {nueva}"}


_EJECUTORES = {
    "agregar_fraccionamiento": _ejec_agregar_fraccionamiento,
    "agregar_deuda": _ejec_agregar_deuda,
    "modificar_monto": _ejec_modificar_monto,
    "cambiar_estado": _ejec_cambiar_estado,
}


@router.post("/importar/ejecutar")
async def importar_ejecutar(
    body: dict = Body(...),
    db: Session = Depends(get_db),
    current_member: Member = Depends(require_sote),
):
    """
    Ejecuta las operaciones marcadas con ejecutar=True. Cada fila es
    atómica via savepoint: si falla, rollback solo de esa fila.
    """
    operaciones = body.get("operaciones") or []
    if not operaciones:
        return {"ok": False, "error": "Sin operaciones"}

    org = db.query(Organization).first()
    if not org:
        return {"ok": False, "error": "Sin organización configurada"}

    resultados = []
    for op in operaciones:
        if not op.get("ejecutar"):
            resultados.append({**op, "estado": "omitido", "mensaje": None})
            continue

        if op.get("tipo") in _TIPOS_NO_EJECUTABLES:
            resultados.append({
                **op, "estado": "error",
                "mensaje": "Requiere revisión manual — no se ejecuta automáticamente",
            })
            continue

        if not op.get("colegiado_id"):
            resultados.append({**op, "estado": "error",
                               "mensaje": f"Colegiado {op.get('codigo')} no encontrado"})
            continue

        ejecutor = _EJECUTORES.get(op["tipo"])
        if not ejecutor:
            resultados.append({**op, "estado": "error",
                               "mensaje": f"Tipo '{op['tipo']}' sin ejecutor"})
            continue

        sp = db.begin_nested()
        try:
            resultado = ejecutor(op, db, current_member, org.id)
            if resultado.get("estado") == "ok":
                sp.commit()
            else:
                sp.rollback()
            resultados.append({**op, **resultado})
        except Exception as e:
            sp.rollback()
            logger.exception("Error ejecutando fila CSV")
            resultados.append({**op, "estado": "error", "mensaje": str(e)[:200]})

    db.commit()

    resumen = {
        "ok": sum(1 for r in resultados if r["estado"] == "ok"),
        "error": sum(1 for r in resultados if r["estado"] == "error"),
        "omitido": sum(1 for r in resultados if r["estado"] == "omitido"),
    }
    return {"ok": True, "resumen": resumen, "resultados": resultados}


# ============================================================
# IMPORTADOR EXCEL — FRACCIONAMIENTOS Y DEUDAS (zClaude-54)
# ============================================================

def _parsear_fecha_excel(f):
    """Convierte celdas de Excel (datetime, date o string) a date."""
    if f is None:
        return None
    if hasattr(f, "date") and not isinstance(f, date):
        try:
            return f.date()
        except Exception:
            pass
    if isinstance(f, date):
        return f
    s = str(f).strip()
    if not s:
        return None
    for fmt in ("%d/%m/%Y", "%Y-%m-%d", "%m/%d/%Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def _clasificar_detalle_deuda(detalle: str) -> dict:
    """Convierte el texto libre de Sandra en concept + debt_type + periodo."""
    import re as _re
    raw = (detalle or "").strip()
    d = raw.lower()

    m = _re.search(r"c\.?\s*extraordinaria\s*(\d{4})", d)
    if m:
        return {
            "debt_type": "cuota_extraordinaria",
            "concept":   f"Cuota Extraordinaria {m.group(1)}",
            "periodo":   m.group(1),
        }

    m = _re.search(r"([a-zñáéíóú]+)\s+a\s+([a-zñáéíóú]+)\s+(\d{4})", d)
    if m:
        return {
            "debt_type": "cuota_ordinaria",
            "concept":   f"Cuota Ordinaria {m.group(1).capitalize()}-{m.group(2).capitalize()} {m.group(3)}",
            "periodo":   m.group(3),
        }

    m = _re.search(r"multa\s+asamblea\s+([\d./\-]+)", d)
    if m:
        return {
            "debt_type": "multa",
            "concept":   f"Multa Inasistencia Asamblea {m.group(1)}",
            "periodo":   None,
        }

    if "multa" in d and "elecci" in d:
        fecha_m = _re.search(r"([\d./\-]+)", d)
        fecha_txt = fecha_m.group(1) if fecha_m else ""
        return {
            "debt_type": "multa",
            "concept":   f"Multa Inasistencia Elecciones {fecha_txt}".strip(),
            "periodo":   None,
        }

    return {
        "debt_type": "otro",
        "concept":   raw or "Sin concepto",
        "periodo":   None,
    }


@router.post("/importar/excel/fraccionamientos/parsear")
async def parsear_excel_fraccionamientos(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_member: Member = Depends(require_sote),
):
    """
    Lee el Excel de fraccionamientos de Sandra y agrupa por (numero_fracc, matricula).
    Cada fila es una cuota; cuotas con mismo num_fracc+matricula se agrupan.
    """
    import openpyxl as _xl
    import re as _re
    from io import BytesIO

    contenido = await file.read()
    try:
        wb = _xl.load_workbook(BytesIO(contenido), data_only=True)
    except Exception as e:
        return {"ok": False, "error": f"No se pudo abrir el Excel: {e}"}
    ws = wb.active
    # Resolver celdas combinadas: copiar el valor de la celda superior
    # a todas las celdas secundarias del rango combinado
    for rango in list(ws.merged_cells.ranges):
        celda_origen = ws.cell(rango.min_row, rango.min_col)
        valor = celda_origen.value
        ws.unmerge_cells(str(rango))
        for fila in range(rango.min_row, rango.max_row + 1):
            for col in range(rango.min_col, rango.max_col + 1):
                ws.cell(fila, col).value = valor
    org = db.query(Organization).first()

    org_id = org.id if org else 1

    cache_col: Dict[str, Optional[Colegiado]] = {}
    fraccionamientos: Dict[tuple, dict] = {}
    errores: List[dict] = []
    _last_fecha_fracc = None
    _last_num_fracc   = ""
    _last_matricula   = ""
    for i, row in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
        try:
            if not row or all(c is None or (isinstance(c, str) and not c.strip()) for c in row):
                continue
            fecha_fracc_raw = row[2] if len(row) > 2 else None
            num_fracc_raw   = str(row[3] or "").strip() if len(row) > 3 else ""
            matricula_raw   = str(row[4] or "").strip() if len(row) > 4 else ""

            fecha_fracc = fecha_fracc_raw if fecha_fracc_raw else _last_fecha_fracc
            num_fracc   = num_fracc_raw   if num_fracc_raw   else _last_num_fracc
            matricula   = matricula_raw   if matricula_raw   else _last_matricula

            if num_fracc:   _last_num_fracc   = num_fracc
            if matricula:   _last_matricula   = matricula
            if fecha_fracc: _last_fecha_fracc = fecha_fracc

            num_cuota_txt = str(row[5] or "").strip() if len(row) > 5 else ""
            monto_raw     = row[6] if len(row) > 6 else None
            vencimiento   = row[7] if len(row) > 7 else None

            if not matricula or not num_fracc:
                continue

            try:
                monto = float(monto_raw) if monto_raw not in (None, "") else 0.0
            except (TypeError, ValueError):
                monto = 0.0

            m_cuota = _re.match(r"\s*(\d+)", num_cuota_txt)
            numero_cuota = int(m_cuota.group(1)) if m_cuota else 1

            fecha_fracc_d = _parsear_fecha_excel(fecha_fracc)
            vencimiento_d = _parsear_fecha_excel(vencimiento)

            if matricula not in cache_col:
                cache_col[matricula] = (
                    db.query(Colegiado)
                    .filter(Colegiado.codigo_matricula == matricula)
                    .first()
                )
            colegiado = cache_col[matricula]

            key = (num_fracc, matricula)
            if key not in fraccionamientos:
                fraccionamientos[key] = {
                    "num_fracc":            num_fracc,
                    "matricula":            matricula,
                    "colegiado_id":         colegiado.id if colegiado else None,
                    "colegiado_nombre":     colegiado.apellidos_nombres if colegiado else None,
                    "colegiado_encontrado": colegiado is not None,
                    "fecha_solicitud":      fecha_fracc_d.isoformat() if fecha_fracc_d else None,
                    "cuotas":               [],
                    "estado":               "pendiente",
                    "mensaje":              None,
                }

            fraccionamientos[key]["cuotas"].append({
                "numero_cuota":      numero_cuota,
                "monto":             monto,
                "fecha_vencimiento": vencimiento_d.isoformat() if vencimiento_d else None,
            })

        except Exception as e:
            errores.append({"fila": i, "error": str(e)[:200]})

    resultado = []
    for fracc in fraccionamientos.values():
        cuotas = sorted(fracc["cuotas"], key=lambda c: (c["numero_cuota"], c["fecha_vencimiento"] or ""))
        fracc["cuotas"] = cuotas
        fracc["total_cuotas"] = len(cuotas)
        fracc["monto_total"]  = round(sum(c["monto"] for c in cuotas), 2)

        if not fracc["colegiado_encontrado"]:
            fracc["mensaje"] = f"Colegiado {fracc['matricula']} no encontrado"
        else:
            existe = (
                db.query(Fraccionamiento.id)
                .filter(
                    Fraccionamiento.numero_solicitud == fracc["num_fracc"],
                    Fraccionamiento.colegiado_id == fracc["colegiado_id"],
                )
                .first()
            )
            if existe:
                fracc["mensaje"] = f"Ya existe (id #{existe[0]})"
                fracc["ya_existe"] = True
            else:
                fracc["ya_existe"] = False

        resultado.append(fracc)

    return {
        "ok": True,
        "fraccionamientos": resultado,
        "total": len(resultado),
        "errores": errores,
    }


@router.post("/importar/excel/fraccionamientos/ejecutar")
async def ejecutar_excel_fraccionamientos(
    body: dict = Body(...),
    db: Session = Depends(get_db),
    current_member: Member = Depends(require_sote),
):
    """Crea Fraccionamiento + FraccionamientoCuota por cada item ejecutar=True."""
    fraccionamientos = body.get("fraccionamientos") or []
    if not fraccionamientos:
        return {"ok": False, "error": "Sin fraccionamientos"}

    org = db.query(Organization).first()
    if not org:
        return {"ok": False, "error": "Sin organización configurada"}

    actor_id = getattr(current_member, "user_id", None) or getattr(current_member, "id", None)
    resultados = []

    for fracc in fraccionamientos:
        if not fracc.get("ejecutar"):
            resultados.append({**fracc, "estado": "omitido", "mensaje": None})
            continue

        if not fracc.get("colegiado_id"):
            resultados.append({
                **fracc, "estado": "error",
                "mensaje": f"Colegiado {fracc.get('matricula')} no encontrado",
            })
            continue

        cuotas = fracc.get("cuotas") or []
        if not cuotas:
            resultados.append({**fracc, "estado": "error", "mensaje": "Sin cuotas"})
            continue

        sp = db.begin_nested()
        try:
            existe = (
                db.query(Fraccionamiento.id)
                .filter(
                    Fraccionamiento.numero_solicitud == fracc["num_fracc"],
                    Fraccionamiento.colegiado_id == fracc["colegiado_id"],
                )
                .first()
            )
            if existe:
                sp.rollback()
                resultados.append({
                    **fracc, "estado": "error",
                    "mensaje": f"Fraccionamiento {fracc['num_fracc']} ya existe",
                })
                continue

            cuotas_norm = []
            for c in cuotas:
                fv = _parsear_fecha_excel(c.get("fecha_vencimiento"))
                cuotas_norm.append({
                    "numero_cuota":      int(c.get("numero_cuota") or 1),
                    "monto":             float(c.get("monto") or 0),
                    "fecha_vencimiento": fv,
                })

            cuotas_norm.sort(key=lambda c: (c["numero_cuota"], c["fecha_vencimiento"] or date.max))
            monto_total = round(sum(c["monto"] for c in cuotas_norm), 2)

            fecha_solicitud = _parsear_fecha_excel(fracc.get("fecha_solicitud")) or date.today()
            fechas_v = [c["fecha_vencimiento"] for c in cuotas_norm if c["fecha_vencimiento"]]
            fecha_inicio = fechas_v[0] if fechas_v else fecha_solicitud
            fecha_fin    = fechas_v[-1] if fechas_v else fecha_solicitud

            nuevo = Fraccionamiento(
                organization_id      = org.id,
                colegiado_id         = fracc["colegiado_id"],
                numero_solicitud     = fracc["num_fracc"],
                fecha_solicitud      = fecha_solicitud,
                deuda_total_original = monto_total,
                cuota_inicial        = 0,
                cuota_inicial_pagada = False,
                saldo_a_fraccionar   = monto_total,
                num_cuotas           = len(cuotas_norm),
                monto_cuota          = round(monto_total / len(cuotas_norm), 2) if cuotas_norm else 0,
                saldo_pendiente      = monto_total,
                fecha_inicio         = fecha_inicio,
                fecha_fin_estimada   = fecha_fin,
                proxima_cuota_fecha  = fecha_inicio,
                proxima_cuota_numero = cuotas_norm[0]["numero_cuota"] if cuotas_norm else 1,
                estado               = "activo",
                base_legal_referencia= "Importación masiva Excel — Sandra",
                created_by           = actor_id,
            )
            db.add(nuevo)
            db.flush()

            colegiado_obj = db.query(Colegiado).filter(
                Colegiado.id == fracc["colegiado_id"]
            ).first()
            member_id_col = getattr(colegiado_obj, "member_id", None) if colegiado_obj else None

            for c in cuotas_norm:
                cuota_orm = FraccionamientoCuota(
                    fraccionamiento_id = nuevo.id,
                    numero_cuota       = c["numero_cuota"],
                    monto              = c["monto"],
                    fecha_vencimiento  = c["fecha_vencimiento"] or fecha_inicio,
                    pagada             = False,
                )
                db.add(cuota_orm)
                db.flush()

                # Crear Debt espejo para que Caja la encuentre.
                fecha_v = c["fecha_vencimiento"] or fecha_inicio
                due_dt = (
                    datetime.combine(fecha_v, datetime.min.time(), tzinfo=timezone.utc)
                    if fecha_v else None
                )
                periodo = fecha_v.strftime("%Y-%m") if fecha_v else None

                db.add(Debt(
                    organization_id    = org.id,
                    colegiado_id       = fracc["colegiado_id"],
                    member_id          = member_id_col,
                    concept            = f"Cuota {c['numero_cuota']} Fraccionamiento {fracc['num_fracc']}",
                    debt_type          = "fraccionamiento",
                    amount             = float(c["monto"]),
                    balance             = float(c["monto"]),
                    status             = "pending",
                    estado_gestion     = "fraccionada",
                    periodo            = periodo,
                    due_date           = due_dt,
                    fraccionamiento_id = nuevo.id,
                    notes              = f"fracc_id:{nuevo.id} cuota_id:{cuota_orm.id} num:{c['numero_cuota']}",
                    origen             = "migracion_xlsx",
                ))

            sp.commit()
            resultados.append({
                **fracc, "estado": "ok",
                "mensaje": f"Creado: {len(cuotas_norm)} cuotas · S/ {monto_total:.2f}",
            })
        except Exception as e:
            sp.rollback()
            logger.exception("Error creando fraccionamiento Excel")
            resultados.append({**fracc, "estado": "error", "mensaje": str(e)[:200]})

    db.commit()

    resumen = {
        "ok":      sum(1 for r in resultados if r["estado"] == "ok"),
        "error":   sum(1 for r in resultados if r["estado"] == "error"),
        "omitido": sum(1 for r in resultados if r["estado"] == "omitido"),
    }
    return {"ok": True, "resumen": resumen, "resultados": resultados}


@router.post("/importar/excel/deudas/parsear")
async def parsear_excel_deudas(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_member: Member = Depends(require_sote),
):
    """Lee el Excel de deudas faltantes; clasifica cada fila por tipo."""
    import openpyxl as _xl
    from io import BytesIO

    contenido = await file.read()
    try:
        wb = _xl.load_workbook(BytesIO(contenido), data_only=True)
    except Exception as e:
        return {"ok": False, "error": f"No se pudo abrir el Excel: {e}"}
    ws = wb.active
    # Resolver celdas combinadas: copiar el valor de la celda superior
    # a todas las celdas secundarias del rango combinado
    for rango in list(ws.merged_cells.ranges):
        celda_origen = ws.cell(rango.min_row, rango.min_col)
        valor = celda_origen.value
        ws.unmerge_cells(str(rango))
        for fila in range(rango.min_row, rango.max_row + 1):
            for col in range(rango.min_col, rango.max_col + 1):
                ws.cell(fila, col).value = valor
    org = db.query(Organization).first()
    org_id = org.id if org else 1

    cache_col: Dict[str, Optional[Colegiado]] = {}
    deudas: List[dict] = []
    errores: List[dict] = []

    for i, row in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
        try:
            if not row or all(c is None or (isinstance(c, str) and not c.strip()) for c in row):
                continue

            matricula = str(row[2] or "").strip() if len(row) > 2 else ""
            detalle   = str(row[3] or "").strip() if len(row) > 3 else ""
            monto_raw = row[4] if len(row) > 4 else None

            if not matricula or not detalle:
                continue

            try:
                monto = float(monto_raw) if monto_raw not in (None, "") else 0.0
            except (TypeError, ValueError):
                monto = 0.0

            clasif = _clasificar_detalle_deuda(detalle)

            if matricula not in cache_col:
                cache_col[matricula] = (
                    db.query(Colegiado)
                    .filter(Colegiado.codigo_matricula == matricula)
                    .first()
                )
            colegiado = cache_col[matricula]

            estado = "pendiente"
            mensaje = None
            ya_existe = False
            if not colegiado:
                estado = "no_encontrado"
                mensaje = f"Colegiado {matricula} no encontrado"
            else:
                existe_q = db.query(Debt.id).filter(
                    Debt.colegiado_id == colegiado.id,
                    Debt.concept == clasif["concept"],
                    Debt.amount == monto,
                )
                if clasif["periodo"]:
                    existe_q = existe_q.filter(Debt.periodo == clasif["periodo"])
                existe = existe_q.first()
                if existe:
                    ya_existe = True
                    mensaje = f"Ya existe (id #{existe[0]})"

            deudas.append({
                "fila":                 i,
                "matricula":            matricula,
                "detalle_original":     detalle,
                "concept":              clasif["concept"],
                "debt_type":            clasif["debt_type"],
                "periodo":              clasif["periodo"],
                "monto":                monto,
                "colegiado_id":         colegiado.id if colegiado else None,
                "colegiado_nombre":     colegiado.apellidos_nombres if colegiado else None,
                "colegiado_encontrado": colegiado is not None,
                "ya_existe":            ya_existe,
                "estado":               estado,
                "mensaje":              mensaje,
            })

        except Exception as e:
            errores.append({"fila": i, "error": str(e)[:200]})

    return {
        "ok": True,
        "deudas": deudas,
        "total": len(deudas),
        "errores": errores,
    }


@router.post("/importar/excel/deudas/ejecutar")
async def ejecutar_excel_deudas(
    body: dict = Body(...),
    db: Session = Depends(get_db),
    current_member: Member = Depends(require_sote),
):
    """Crea registros Debt para cada fila marcada ejecutar=True."""
    deudas = body.get("deudas") or []
    if not deudas:
        return {"ok": False, "error": "Sin deudas"}

    org = db.query(Organization).first()
    if not org:
        return {"ok": False, "error": "Sin organización configurada"}

    actor_id = getattr(current_member, "user_id", None) or getattr(current_member, "id", None)
    ahora = datetime.now(PERU_TZ)
    lote = f"EXCEL-IMPORT-{ahora.strftime('%Y%m%d-%H%M')}"

    resultados = []
    for d in deudas:
        if not d.get("ejecutar"):
            resultados.append({**d, "estado": "omitido", "mensaje": None})
            continue

        if not d.get("colegiado_id"):
            resultados.append({
                **d, "estado": "error",
                "mensaje": f"Colegiado {d.get('matricula')} no encontrado",
            })
            continue

        sp = db.begin_nested()
        try:
            concept = d.get("concept") or "Sin concepto"
            monto = float(d.get("monto") or 0)
            periodo = d.get("periodo")

            existe_q = db.query(Debt.id).filter(
                Debt.colegiado_id == d["colegiado_id"],
                Debt.concept == concept,
                Debt.amount == monto,
            )
            if periodo:
                existe_q = existe_q.filter(Debt.periodo == periodo)
            existe = existe_q.first()
            if existe:
                sp.rollback()
                resultados.append({
                    **d, "estado": "error",
                    "mensaje": f"Ya existe (id #{existe[0]}), omitida",
                })
                continue

            nueva = Debt(
                organization_id    = org.id,
                colegiado_id       = d["colegiado_id"],
                concept            = concept,
                debt_type          = d.get("debt_type") or "otro",
                periodo            = periodo,
                amount             = monto,
                balance            = monto,
                status             = "pending",
                estado_gestion     = "vigente",
                origen             = "migracion_xlsx",
                lote_migracion     = lote,
                concepto_original  = d.get("detalle_original"),
                notes              = f"[EXCEL-IMPORT {ahora.strftime('%d/%m/%Y %H:%M')}] {d.get('detalle_original') or ''}",
                created_by         = actor_id,
            )
            db.add(nueva)
            db.flush()

            sp.commit()
            resultados.append({
                **d, "estado": "ok",
                "mensaje": f"Creada (id #{nueva.id}) · S/ {monto:.2f}",
            })
        except Exception as e:
            sp.rollback()
            logger.exception("Error creando deuda Excel")
            resultados.append({**d, "estado": "error", "mensaje": str(e)[:200]})

    db.commit()

    resumen = {
        "ok":      sum(1 for r in resultados if r["estado"] == "ok"),
        "error":   sum(1 for r in resultados if r["estado"] == "error"),
        "omitido": sum(1 for r in resultados if r["estado"] == "omitido"),
    }
    return {"ok": True, "resumen": resumen, "resultados": resultados}


# ============================================================
# EDICIÓN DIRECTA DE DEUDAS (Admin/Cajero/Secretaria/Tesorero/Sote)
# ============================================================

# Mapa: campo del payload (español) → atributo del modelo Debt
_CAMPOS_EDITABLES_DEUDA = {
    "concepto":       ("concept",        str),
    "monto":          ("amount",         float),
    "periodo":        ("periodo",        str),
    "estado":         ("status",         str),
    "estado_gestion": ("estado_gestion", str),
    "tipo":           ("debt_type",      str),
    "notas":          ("notes",          str),
}

_ESTADOS_VALIDOS = {"pending", "partial", "paid"}
_ESTADOS_GESTION_VALIDOS = {
    "vigente", "en_cobranza", "fraccionada", "condonada", "exonerada",
    "compensada", "prescrita", "incobrable", "en_reclamo", "suspendida",
    "justificada",
}
_TIPOS_VALIDOS = {
    "cuota_ordinaria", "cuota_extraordinaria", "multa", "evento", "derecho", "otro",
}


@router.put("/deudas/{deuda_id}")
async def editar_deuda(
    deuda_id: int,
    body: dict = Body(...),
    db: Session = Depends(get_db),
    current_member: Member = Depends(require_correccion),
):
    """Edita una deuda y registra el cambio en audit_logs."""
    deuda = db.query(Debt).filter(Debt.id == deuda_id).first()
    if not deuda:
        raise HTTPException(status_code=404, detail="Deuda no encontrada")

    motivo = (body.get("motivo") or "").strip()
    if not motivo:
        raise HTTPException(status_code=400, detail="El motivo del cambio es obligatorio")

    # Validar valores de campos enumerados (si vienen)
    if "estado" in body and body["estado"]:
        if body["estado"] not in _ESTADOS_VALIDOS:
            raise HTTPException(400, detail=f"Estado inválido: {body['estado']}")
    if "estado_gestion" in body and body["estado_gestion"]:
        if body["estado_gestion"] not in _ESTADOS_GESTION_VALIDOS:
            raise HTTPException(400, detail=f"Estado de gestión inválido: {body['estado_gestion']}")
    if "tipo" in body and body["tipo"]:
        if body["tipo"] not in _TIPOS_VALIDOS:
            raise HTTPException(400, detail=f"Tipo inválido: {body['tipo']}")

    cambios = {}
    monto_anterior = float(deuda.amount or 0)
    saldo_pagado = monto_anterior - float(deuda.balance or 0)

    for campo_es, (attr, conv) in _CAMPOS_EDITABLES_DEUDA.items():
        if campo_es not in body or body[campo_es] is None:
            continue
        try:
            nuevo = conv(body[campo_es])
        except (TypeError, ValueError):
            raise HTTPException(400, detail=f"Valor inválido para {campo_es}")
        anterior = getattr(deuda, attr, None)
        anterior_norm = conv(anterior) if anterior is not None and conv is not str else (
            str(anterior) if anterior is not None else ""
        )
        if conv is str:
            anterior_cmp = str(anterior or "")
            nuevo_cmp = str(nuevo or "")
        else:
            anterior_cmp = anterior_norm
            nuevo_cmp = nuevo
        if anterior_cmp != nuevo_cmp:
            cambios[campo_es] = {
                "antes": str(anterior) if anterior is not None else "",
                "despues": str(nuevo),
            }
            setattr(deuda, attr, nuevo)

    if not cambios:
        return {"ok": True, "mensaje": "Sin cambios", "cambios": {}}

    # Recalcular balance si cambió el monto, preservando lo ya pagado
    if "monto" in cambios:
        nuevo_amount = float(deuda.amount or 0)
        # Si el nuevo estado es paid → balance = 0
        estado_actual = deuda.status or "pending"
        if estado_actual == "paid":
            nuevo_balance = 0.0
        else:
            nuevo_balance = max(0.0, nuevo_amount - max(0.0, saldo_pagado))
        deuda.balance = nuevo_balance
        cambios["balance"] = {
            "antes": f"{(monto_anterior - saldo_pagado):.2f}",
            "despues": f"{nuevo_balance:.2f}",
        }

    # Si pasa a paid sin tocar monto, balance = 0
    if "estado" in cambios and (deuda.status == "paid"):
        if float(deuda.balance or 0) != 0:
            deuda.balance = 0.0
            cambios.setdefault("balance", {"antes": "—", "despues": "0.00"})

    deuda.updated_by = current_member.user_id

    operador_dni = ""
    if current_member and current_member.user:
        operador_dni = getattr(current_member.user, "public_id", "") or ""
    ahora = datetime.now(PERU_TZ)
    nota_edicion = (
        f"\n[EDIT-SECRETARIA:{operador_dni}] {ahora.strftime('%d/%m/%Y %H:%M')} — "
        f"motivo: {motivo[:200]}"
    )
    deuda.notes = ((deuda.notes or "") + nota_edicion).strip()

    # Auditoría — log_audit_finanzas
    await log_audit_finanzas(
        db,
        organization_id=deuda.organization_id,
        accion="editar_deuda",
        entidad_tipo="debts",
        entidad_id=deuda_id,
        current_user=current_member,
        cambios=cambios,
        motivo=motivo,
        colegiado_id=deuda.colegiado_id,
        monto=float(deuda.amount or 0) if deuda.amount is not None else None,
    )

    db.commit()

    return {"ok": True, "mensaje": "Deuda actualizada", "cambios": cambios}


# ============================================================
# EDICIÓN DE PAGOS (zClaude-52)
# ============================================================

_CAMPOS_EDITABLES_PAGO = {
    "monto":         ("amount",         float),
    "metodo_pago":   ("payment_method", str),
    "operation_code": ("operation_code", str),
    "notes":         ("notes",          str),
    "status":        ("status",         str),
}

_PAYMENT_STATUS_VALIDOS = {"review", "approved", "rejected", "reverted"}
_METODOS_PAGO_VALIDOS = {
    "yape", "plin", "transferencia", "efectivo", "tarjeta", "deposito", "otro"
}


@router.put("/pagos/{pago_id}")
async def editar_pago(
    pago_id: int,
    body: dict = Body(...),
    db: Session = Depends(get_db),
    current_member: Member = Depends(require_correccion),
):
    """Edita campos editables de un pago y registra el cambio en audit_log_finanzas."""
    pago = db.query(Payment).filter(Payment.id == pago_id).first()
    if not pago:
        raise HTTPException(404, detail="Pago no encontrado")

    motivo = (body.get("motivo") or "").strip()
    if not motivo:
        raise HTTPException(400, detail="El motivo del cambio es obligatorio")

    # Validaciones
    if "status" in body and body["status"]:
        if body["status"] not in _PAYMENT_STATUS_VALIDOS:
            raise HTTPException(400, detail=f"Status inválido: {body['status']}")
    if "metodo_pago" in body and body["metodo_pago"]:
        if str(body["metodo_pago"]).lower() not in _METODOS_PAGO_VALIDOS:
            raise HTTPException(400, detail=f"Método de pago inválido: {body['metodo_pago']}")

    cambios: Dict[str, Dict[str, str]] = {}
    for campo_es, (attr, conv) in _CAMPOS_EDITABLES_PAGO.items():
        if campo_es not in body or body[campo_es] is None:
            continue
        try:
            nuevo = conv(body[campo_es])
        except (TypeError, ValueError):
            raise HTTPException(400, detail=f"Valor inválido para {campo_es}")
        anterior = getattr(pago, attr, None)
        if conv is str:
            anterior_cmp = str(anterior or "")
            nuevo_cmp = str(nuevo or "")
        else:
            anterior_cmp = conv(anterior) if anterior is not None else None
            nuevo_cmp = nuevo
        if anterior_cmp != nuevo_cmp:
            cambios[campo_es] = {
                "antes": str(anterior) if anterior is not None else "",
                "despues": str(nuevo),
            }
            setattr(pago, attr, nuevo)

    if not cambios:
        return {"ok": True, "mensaje": "Sin cambios", "cambios": {}}

    operador_dni = ""
    if current_member and current_member.user:
        operador_dni = getattr(current_member.user, "public_id", "") or ""
    ahora = datetime.now(PERU_TZ)
    pago.notes = ((pago.notes or "") + (
        f" | EDIT {ahora.strftime('%d/%m/%Y %H:%M')} por DNI:{operador_dni}: {motivo[:200]}"
    )).strip()

    await log_audit_finanzas(
        db,
        organization_id=pago.organization_id,
        accion="editar_pago",
        entidad_tipo="payments",
        entidad_id=pago.id,
        current_user=current_member,
        cambios=cambios,
        motivo=motivo,
        colegiado_id=pago.colegiado_id,
        monto=float(pago.amount or 0) if pago.amount is not None else None,
    )

    db.commit()
    return {"ok": True, "mensaje": "Pago actualizado", "cambios": cambios}


# ============================================================
# EDICIÓN DE FRACCIONAMIENTOS Y CUOTAS (zClaude-52)
# ============================================================

_CAMPOS_EDITABLES_FRACC = {
    "numero_solicitud":      ("numero_solicitud",      str),
    "saldo_pendiente":       ("saldo_pendiente",       float),
    "monto_cuota":           ("monto_cuota",           float),
    "num_cuotas":            ("num_cuotas",            int),
    "estado":                ("estado",                str),
    "fecha_inicio":          ("fecha_inicio",          str),  # parse abajo
    "fecha_fin_estimada":    ("fecha_fin_estimada",    str),  # parse abajo
    "base_legal_referencia": ("base_legal_referencia", str),
}

_FRACC_ESTADOS_VALIDOS = {"activo", "completado", "perdido", "refinanciado"}


def _parse_fecha_iso(valor: str):
    """Convierte 'YYYY-MM-DD' a date. Acepta None/vacío como None."""
    if not valor:
        return None
    try:
        return date.fromisoformat(str(valor)[:10])
    except (TypeError, ValueError):
        raise HTTPException(400, detail=f"Fecha inválida (formato YYYY-MM-DD): {valor}")


@router.put("/fraccionamientos/{fracc_id}")
async def editar_fraccionamiento(
    fracc_id: int,
    body: dict = Body(...),
    db: Session = Depends(get_db),
    current_member: Member = Depends(require_correccion),
):
    fracc = db.query(Fraccionamiento).filter(Fraccionamiento.id == fracc_id).first()
    if not fracc:
        raise HTTPException(404, detail="Fraccionamiento no encontrado")

    motivo = (body.get("motivo") or "").strip()
    if not motivo:
        raise HTTPException(400, detail="El motivo del cambio es obligatorio")

    if "estado" in body and body["estado"]:
        if body["estado"] not in _FRACC_ESTADOS_VALIDOS:
            raise HTTPException(400, detail=f"Estado inválido: {body['estado']}")

    cambios: Dict[str, Dict[str, str]] = {}
    for campo, (attr, conv) in _CAMPOS_EDITABLES_FRACC.items():
        if campo not in body or body[campo] is None:
            continue
        if attr in ("fecha_inicio", "fecha_fin_estimada"):
            nuevo = _parse_fecha_iso(body[campo])
        else:
            try:
                nuevo = conv(body[campo])
            except (TypeError, ValueError):
                raise HTTPException(400, detail=f"Valor inválido para {campo}")
        anterior = getattr(fracc, attr, None)
        if str(anterior or "") != str(nuevo or ""):
            cambios[campo] = {
                "antes": str(anterior) if anterior is not None else "",
                "despues": str(nuevo) if nuevo is not None else "",
            }
            setattr(fracc, attr, nuevo)

    if not cambios:
        return {"ok": True, "mensaje": "Sin cambios", "cambios": {}}

    await log_audit_finanzas(
        db,
        organization_id=fracc.organization_id,
        accion="editar_fraccionamiento",
        entidad_tipo="fraccionamientos",
        entidad_id=fracc.id,
        current_user=current_member,
        cambios=cambios,
        motivo=motivo,
        colegiado_id=fracc.colegiado_id,
        monto=float(fracc.saldo_pendiente or 0) if fracc.saldo_pendiente is not None else None,
    )

    db.commit()
    return {"ok": True, "mensaje": "Fraccionamiento actualizado", "cambios": cambios}


@router.put("/fraccionamientos/cuotas/{cuota_id}")
async def editar_cuota_fraccionamiento(
    cuota_id: int,
    body: dict = Body(...),
    db: Session = Depends(get_db),
    current_member: Member = Depends(require_correccion),
):
    cuota = db.query(FraccionamientoCuota).filter(FraccionamientoCuota.id == cuota_id).first()
    if not cuota:
        raise HTTPException(404, detail="Cuota no encontrada")

    motivo = (body.get("motivo") or "").strip()
    if not motivo:
        raise HTTPException(400, detail="El motivo del cambio es obligatorio")

    cambios: Dict[str, Dict[str, str]] = {}

    if "monto" in body and body["monto"] is not None:
        try:
            nuevo = float(body["monto"])
        except (TypeError, ValueError):
            raise HTTPException(400, detail="Monto inválido")
        if nuevo < 0:
            raise HTTPException(400, detail="Monto no puede ser negativo")
        if float(cuota.monto or 0) != nuevo:
            cambios["monto"] = {"antes": str(cuota.monto), "despues": str(nuevo)}
            cuota.monto = nuevo

    if "fecha_vencimiento" in body and body["fecha_vencimiento"] is not None:
        nueva = _parse_fecha_iso(body["fecha_vencimiento"])
        if (cuota.fecha_vencimiento or None) != nueva:
            cambios["fecha_vencimiento"] = {
                "antes": str(cuota.fecha_vencimiento) if cuota.fecha_vencimiento else "",
                "despues": str(nueva) if nueva else "",
            }
            cuota.fecha_vencimiento = nueva

    if "pagada" in body and body["pagada"] is not None:
        nuevo_bool = bool(body["pagada"])
        if bool(cuota.pagada) != nuevo_bool:
            cambios["pagada"] = {"antes": str(bool(cuota.pagada)), "despues": str(nuevo_bool)}
            cuota.pagada = nuevo_bool
            if nuevo_bool and not cuota.fecha_pago:
                cuota.fecha_pago = datetime.now(PERU_TZ).date()
            if not nuevo_bool:
                cuota.fecha_pago = None

    if not cambios:
        return {"ok": True, "mensaje": "Sin cambios", "cambios": {}}

    fracc = db.query(Fraccionamiento).filter(
        Fraccionamiento.id == cuota.fraccionamiento_id
    ).first()
    org_id = fracc.organization_id if fracc else None
    col_id = fracc.colegiado_id if fracc else None

    await log_audit_finanzas(
        db,
        organization_id=org_id,
        accion="editar_cuota_fraccionamiento",
        entidad_tipo="fraccionamiento_cuotas",
        entidad_id=cuota.id,
        current_user=current_member,
        cambios={**cambios, "fraccionamiento_id": cuota.fraccionamiento_id},
        motivo=motivo,
        colegiado_id=col_id,
        monto=float(cuota.monto or 0) if cuota.monto is not None else None,
    )

    db.commit()
    return {"ok": True, "mensaje": "Cuota actualizada", "cambios": cambios}


# ============================================================
# HISTORIAL DE AUDITORÍA POR COLEGIADO (zClaude-52)
# ============================================================

ROLES_AUDITORIA = ("admin", "sote")


def require_auditoria(current_member: Member = Depends(get_current_member)):
    if current_member.role not in ROLES_AUDITORIA:
        raise HTTPException(status_code=403, detail="Acceso restringido a admin/sote")
    return current_member


# ════════════════════════════════════════════════════════════════════════════
# Tanda 33 — Deudas anuladas o reemplazadas: SOLO en Auditoría (admin/sote), con la nota
# «Reemplazada por <concepto vigente>». Solo lectura: no borra ni modifica nada.
# No hay columna que enlace la anulada con su reemplazo; se deduce así (de más a menos seguro):
#   1) pérdida de fraccionamiento: la deuda «Saldo por pérdida …» del mismo plan (fraccionamiento_id_origen);
#   2) anulación por unificación/desglose/reemplazo (motivo o gestión 'reemplazada'): deuda VIGENTE del mismo
#      colegiado, mismo concepto de cobro y mismo año;
#   3) si no se encuentra: «Anulada: <motivo>».
# ════════════════════════════════════════════════════════════════════════════
T33_STATUS_ANULADA = ("annulled", "cancelled")
T33_GESTION_ANULADA = ("anulada", "reemplazada")
_T33_PALABRAS_REEMPLAZO = ("unificac", "desglose", "reemplaz", "sustitu", "misma obligac")


def _t33_es_anulada(d) -> bool:
    return (d.status or "") in T33_STATUS_ANULADA or (d.estado_gestion or "") in T33_GESTION_ANULADA


def t33_anuladas_con_nota(db: Session, colegiado_id: int) -> list:
    # SQL directo: motivo_anulacion, anulada_at y fraccionamiento_id_origen no están mapeados en el modelo ORM.
    todas = db.execute(text("""
        SELECT id, concept, periodo, amount, status, estado_gestion, debt_type, concepto_cobro_id,
               motivo_anulacion, anulada_at, fraccionamiento_id_origen, fraccionamiento_id, due_date
        FROM debts WHERE colegiado_id = :c ORDER BY periodo NULLS LAST, id"""), {"c": colegiado_id}).fetchall()
    vivas = [d for d in todas if not _t33_es_anulada(d)]
    out = []
    for d in todas:
        if not _t33_es_anulada(d):
            continue
        motivo = (d.motivo_anulacion or "").strip()
        reemplazos = []
        plan = d.fraccionamiento_id_origen or ((d.debt_type or "") == "fraccionamiento" and d.fraccionamiento_id)
        if plan:   # originales (fraccionamiento_id_origen) y cuotas espejo (fraccionamiento_id) de un plan perdido
            reemplazos = [v for v in vivas if v.fraccionamiento_id_origen == plan
                          and (v.debt_type or "") == "saldo_perdida_fraccionamiento"]
        texto = (motivo + " " + (d.estado_gestion or "")).lower()
        if not reemplazos and any(p in texto for p in _T33_PALABRAS_REEMPLAZO):
            anio = str(d.periodo or "")[:4]
            if d.concepto_cobro_id:
                reemplazos = [v for v in vivas if v.concepto_cobro_id == d.concepto_cobro_id
                              and anio and str(v.periodo or "")[:4] == anio]
            if not reemplazos and d.debt_type:     # sin concepto de cobro (p. ej. desglose): mismo tipo y año
                reemplazos = [v for v in vivas if (v.debt_type or "") == d.debt_type
                              and anio and str(v.periodo or "")[:4] == anio]
        if reemplazos and plan and (reemplazos[0].debt_type or "") == "saldo_perdida_fraccionamiento":
            # Tanda 35: etiqueta explicada
            _num = db.execute(text("SELECT numero_solicitud FROM fraccionamientos WHERE id = :f"), {"f": plan}).scalar()
            nota = "Incluida en el saldo por pérdida %s" % (_num or ("del plan #%s" % plan))
        elif reemplazos:
            nombres = []
            for v in reemplazos:
                if v.concept and v.concept not in nombres:
                    nombres.append(v.concept)
            nota = "Reemplazada por " + nombres[0] + (" (y %d más)" % (len(reemplazos) - 1) if len(reemplazos) > 1 else "")
        else:
            nota = "Anulada" + (": " + motivo if motivo else "")
        out.append({
            # Tanda 35 (h): las cuotas de un plan muestran el mes de su VENCIMIENTO (no el de la solicitud).
            "id": d.id, "concept": d.concept,
            "periodo": (d.due_date.strftime("%Y-%m") if ((d.debt_type or "") == "fraccionamiento" and d.due_date)
                        else (d.periodo or "")),
            "amount": float(d.amount or 0),
            "status": d.status, "estado_gestion": d.estado_gestion,
            "anulada_at": a_lima(d.anulada_at) if d.anulada_at else None,
            "motivo": motivo or None, "nota": nota,
            "reemplazo_ids": [v.id for v in reemplazos],
        })
    return out


@router.get("/anuladas/{colegiado_id}")
async def deudas_anuladas(
    colegiado_id: int,
    db: Session = Depends(get_db),
    current_member: Member = Depends(require_auditoria),
):
    """Tanda 33: deudas anuladas o reemplazadas del colegiado (solo Auditoría: admin/sote). Solo lectura."""
    if not db.query(Colegiado.id).filter(Colegiado.id == colegiado_id).first():
        raise HTTPException(404, detail="Colegiado no encontrado")
    return {"colegiado_id": colegiado_id, "anuladas": t33_anuladas_con_nota(db, colegiado_id)}


# ════════════════════════════════════════════════════════════════════════════
# Tanda 35 — franja de deuda (exigible / por vencer) y Declaratoria de pérdida (PDF)
# ════════════════════════════════════════════════════════════════════════════
_T35_CONSULTA = ("cajero", "secretaria", "tesorero", "admin", "sote", "decano")


@router.get("/resumen-deuda/{colegiado_id}")
async def t35_resumen_deuda(colegiado_id: int, member: Member = Depends(exigir_roles(*_T35_CONSULTA)),
                            db: Session = Depends(get_db)):
    """Deuda del año + Deuda anterior + Saldo de fraccionamiento = TOTAL (exigible). «Por vencer» aparte."""
    from app.services.conciliacion_deuda_service import resumen_deuda
    col = db.query(Colegiado).filter(Colegiado.id == colegiado_id).first()
    if not col:
        raise HTTPException(404, detail="Colegiado no encontrado")
    r = resumen_deuda(db, col.id, col.organization_id or 1)
    r.pop("deuda_ids_exigibles", None)
    pa = r.pop("plan_activo", None)
    if pa and pa.get("id"):
        r["plan"] = {"id": pa["id"], "numero": db.query(Fraccionamiento.numero_solicitud).filter(
            Fraccionamiento.id == pa["id"]).scalar()}
    return r


@router.get("/fraccionamientos/{fracc_id}/declaratoria-perdida.pdf")
async def t35_declaratoria_perdida(fracc_id: int, member: Member = Depends(exigir_roles(*_T35_CONSULTA)),
                                   db: Session = Depends(get_db)):
    from fastapi.responses import Response
    from app.services.pdf_declaratoria_perdida import SinDeclaratoria, generar_pdf
    try:
        contenido, nombre = generar_pdf(db, fracc_id)
    except SinDeclaratoria as e:
        raise HTTPException(409, detail=str(e))
    return Response(content=contenido, media_type="application/pdf",
                    headers={"Content-Disposition": 'inline; filename="%s"' % nombre})


@router.get("/auditoria/{colegiado_id}")
async def historial_auditoria(
    colegiado_id: int,
    limit: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
    current_member: Member = Depends(require_auditoria),
):
    """
    Devuelve los últimos N cambios financieros relacionados al colegiado.
    Cruza entidad_id con deudas/pagos/fraccionamientos/cuotas del colegiado y,
    como respaldo, también filtra por detalle->>colegiado_id.
    """
    colegiado = db.query(Colegiado).filter(Colegiado.id == colegiado_id).first()
    if not colegiado:
        raise HTTPException(404, detail="Colegiado no encontrado")

    # IDs por tabla — clave del filtro principal
    deuda_ids = [d.id for d in db.query(Debt.id).filter(Debt.colegiado_id == colegiado_id).all()]
    pago_ids = [p.id for p in db.query(Payment.id).filter(Payment.colegiado_id == colegiado_id).all()]
    fracc_ids = [f.id for f in db.query(Fraccionamiento.id).filter(Fraccionamiento.colegiado_id == colegiado_id).all()]
    cuota_ids = []
    if fracc_ids:
        cuota_ids = [
            c.id for c in db.query(FraccionamientoCuota.id).filter(
                FraccionamientoCuota.fraccionamiento_id.in_(fracc_ids)
            ).all()
        ]

    from sqlalchemy import or_, and_, Integer as SAInteger

    condiciones = []
    if deuda_ids:
        condiciones.append(and_(AuditLogFinanzas.entidad_tipo == "debts",
                                AuditLogFinanzas.entidad_id.in_(deuda_ids)))
    if pago_ids:
        condiciones.append(and_(AuditLogFinanzas.entidad_tipo == "payments",
                                AuditLogFinanzas.entidad_id.in_(pago_ids)))
    if fracc_ids:
        condiciones.append(and_(AuditLogFinanzas.entidad_tipo == "fraccionamientos",
                                AuditLogFinanzas.entidad_id.in_(fracc_ids)))
    if cuota_ids:
        condiciones.append(and_(AuditLogFinanzas.entidad_tipo == "fraccionamiento_cuotas",
                                AuditLogFinanzas.entidad_id.in_(cuota_ids)))

    # Respaldo: leer colegiado_id desde el JSONB detalle
    try:
        condiciones.append(
            AuditLogFinanzas.detalle["colegiado_id"].astext.cast(SAInteger) == colegiado_id
        )
    except Exception:
        pass

    if not condiciones:
        return {"colegiado_id": colegiado_id, "total": 0, "logs": []}

    cond = condiciones[0] if len(condiciones) == 1 else or_(*condiciones)

    try:
        logs = (
            db.query(AuditLogFinanzas)
            .filter(cond)
            .order_by(AuditLogFinanzas.created_at.desc())
            .limit(limit)
            .all()
        )
    except Exception as e:
        logger.warning("Error consultando audit_log_finanzas: %s", e)
        logs = []

    items = []
    for l in logs:
        fecha_lima = ""
        if l.created_at:
            ts = l.created_at
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)
            fecha_lima = ts.astimezone(PERU_TZ).strftime("%d/%m/%Y %H:%M")

        detalle = l.detalle or {}
        cambios = detalle.get("cambios", {}) if isinstance(detalle, dict) else {}
        motivo = detalle.get("motivo") if isinstance(detalle, dict) else None

        items.append({
            "id": l.id,
            "tabla": l.entidad_tipo,
            "registro_id": l.entidad_id,
            "accion": l.accion,
            "cambios": cambios,
            "motivo": motivo,
            "plan": detalle.get("plan") if isinstance(detalle, dict) else None,   # tanda 35
            "usuario_id": l.actor_id,
            "usuario": l.actor_nombre or (f"user#{l.actor_id}" if l.actor_id else None),
            "fecha": fecha_lima,
            "monto": float(l.monto) if l.monto is not None else None,
            "_ts": l.created_at,
        })

    # Tanda 35: los PAGOS de Caja, OpenPay y portal (su código está protegido y no escribe aquí) se leen de payments.
    # Los que ya tienen registro propio (Secretaría) no se repiten.
    try:
        ya = {i["registro_id"] for i in items if i["tabla"] == "payments"}
        pagos = db.execute(text("""
            SELECT p.id, p.amount, p.status, p.payment_method, p.operation_code, p.origen, p.notes,
                   coalesce(p.paid_at, p.reviewed_at, p.created_at) AS ts, u.name AS revisor, p.reviewed_by,
                   -- Caja no guarda al cajero en el pago: se toma la sesión de caja abierta en ese momento (si hay una sola)
                   (SELECT CASE WHEN count(*) = 1 THEN max(coalesce(ua.nombre_completo, '')) END
                      FROM sesiones_caja sc LEFT JOIN usuarios_admin ua ON ua.id = sc.usuario_admin_id
                     WHERE p.origen = 'caja_fisica' AND sc.organization_id = p.organization_id
                       AND sc.hora_apertura <= p.created_at AND (sc.hora_cierre IS NULL OR sc.hora_cierre >= p.created_at)) AS cajero
            FROM payments p LEFT JOIN members m ON m.id = p.reviewed_by LEFT JOIN users u ON u.id = m.user_id
            WHERE p.colegiado_id = :c AND p.status NOT IN ('esperando_pago', 'pendiente_openpay')
            ORDER BY ts DESC LIMIT :l"""), {"c": colegiado_id, "l": limit}).fetchall()
        import re as _t35_re
        for p in pagos:
            if p.id in ya:
                continue
            ts = p.ts
            if ts is not None and ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)
            plan = _t35_re.search(r"FRACC-\d{4}-\d+", p.notes or "")
            origen = {"caja_fisica": "Caja", "portal_openpay": "OpenPay (portal)", "externo_comunicado": "Pago externo"}.get(
                p.origen or "", p.origen or "Portal")
            items.append({
                "id": "pago-%d" % p.id, "tabla": "payments", "registro_id": p.id,
                "accion": "pago (%s)" % origen,
                "cambios": {"estado": {"antes": "—", "despues": p.status}},
                "motivo": " · ".join(x for x in (p.payment_method, ("Op. %s" % p.operation_code) if p.operation_code else None) if x),
                "plan": plan.group(0) if plan else None,
                "usuario_id": None,
                "usuario": p.revisor or (("%s (sesión de caja)" % p.cajero) if p.cajero else None)
                           or ("OpenPay" if (p.origen or "") == "portal_openpay" else "—"),
                "fecha": ts.astimezone(PERU_TZ).strftime("%d/%m/%Y %H:%M") if ts else "",
                "monto": float(p.amount or 0),
                "_ts": ts,
            })
    except Exception as e:
        logger.warning("Auditoría: no se pudieron leer los pagos del colegiado %s: %s", colegiado_id, e)
    _min = datetime.min.replace(tzinfo=timezone.utc)
    items.sort(key=lambda i: (i["_ts"] if i.get("_ts") and i["_ts"].tzinfo else
                              (i["_ts"].replace(tzinfo=timezone.utc) if i.get("_ts") else _min)), reverse=True)
    items = items[:limit]
    for i in items:
        i.pop("_ts", None)

    return {"colegiado_id": colegiado_id, "total": len(items), "logs": items}



# ════════════════════════════════════════════════════════════════════════════════════════════
# Tanda 27 — Acuerdo 007 al pagar la cuota inicial (desacoplado del cobro)
#   GET  /api/secretaria/acuerdo-007/estado/{colegiado_id}     ficha — 6 roles de consulta
#   POST /api/secretaria/acuerdo-007/aplicar/{fraccionamiento_id}   botón — gestión: admin, tesorero, sote
#   GET  /api/secretaria/acuerdo-007/lista                     pendientes / fallidos / inicial anulada — admin, tesorero, sote
# ════════════════════════════════════════════════════════════════════════════════════════════
from app.utils.sesion_api import exigir_roles as _t27_exigir_roles


@router.get("/acuerdo-007/estado/{colegiado_id}")
async def acuerdo007_estado(colegiado_id: int, db: Session = Depends(get_db),
                            current_member: Member = Depends(_t27_exigir_roles(
                                "cajero", "secretaria", "tesorero", "admin", "sote", "decano"))):
    from app.services.condona_007_tras_inicial import estado_colegiado
    try:
        return estado_colegiado(db, colegiado_id, current_member.organization_id or 1)
    except Exception as e:
        logging.getLogger(__name__).error("[Acuerdo 007] estado del colegiado %s: %s", colegiado_id, e)
        raise HTTPException(500, "No se pudo evaluar el Acuerdo 007: %s" % str(e).splitlines()[0][:200])


@router.post("/acuerdo-007/aplicar/{fraccionamiento_id}")
async def acuerdo007_aplicar(fraccionamiento_id: int, db: Session = Depends(get_db),
                             current_member: Member = Depends(_t27_exigir_roles("admin", "tesorero", "sote"))):
    from app.services.condona_007_tras_inicial import aplicar_plan
    r = aplicar_plan(db, fraccionamiento_id, current_member.user_id, origen="boton:%s" % current_member.role)
    if not r.get("ok") and r.get("estado") == "fallido":
        raise HTTPException(500, r["mensaje"])
    if not r.get("ok"):
        raise HTTPException(409, r["mensaje"])
    return r


@router.get("/acuerdo-007/lista")
async def acuerdo007_lista(db: Session = Depends(get_db),
                           current_member: Member = Depends(_t27_exigir_roles("admin", "tesorero", "sote"))):
    from app.services.condona_007_tras_inicial import listar
    return listar(db, current_member.organization_id or 1)
