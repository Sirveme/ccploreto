"""
Módulo: Caja - Cobros Presenciales
app/routers/caja.py

Pantalla de caja para el personal del CCPL.
Flujo: Buscar colegiado → Ver deudas → Cobrar → Emitir comprobante

Requiere rol: cajero, tesorero o admin
"""
from datetime import datetime, timezone, timedelta, date
from typing import Optional, List
from decimal import Decimal
import logging
import json
import base64

from fastapi import Request
from fastapi.templating import Jinja2Templates
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy.orm import Session
from sqlalchemy import or_, func, and_, text, exists
from pydantic import BaseModel, Field

import io
from fastapi.responses import StreamingResponse
from app.utils.templates import templates
#from app.services.pdf_cierre_caja import generar_pdf_cierre

from app.database import get_db
from app.models import (
    Colegiado, Payment, PaymentSplit, Comprobante, ConceptoCobro,
    UsuarioAdmin, CentroCosto, Organization,
    ConfiguracionFacturacion
)
from app.models_debt_management import Debt, Fraccionamiento, FraccionamientoCuota
from app.services.generador_deudas import generar_cuotas_para_colegiado_nuevo

from starlette.responses import StreamingResponse
import httpx
import os

from app.routers.dashboard import get_current_member
from app.models import Member

from app.services.facturacion import FacturacionService
from app.services.colegiado_alta_service import calcular_siguiente_matricula
from app.services.comprobante_anulacion_service import restaurar_deudas_por_anulacion
from app.utils.comprobantes import get_numero_display, get_estado_display
from app.utils.fraccionamiento_clasif import clasificar_deuda_para_fraccionamiento

from sqlalchemy.exc import IntegrityError
from pydantic import field_validator, EmailStr, model_validator
from app.utils.deuda_fracc_filtro import excluir_absorbidas_por_fracc_activo
from app.utils.habilidad_fecha import fecha_habilidad, fin_de_mes, vence_hasta  # tanda 8: hábil hasta = fecha sin hora
import re as _re_z78
from datetime import date as _date_z78

logger = logging.getLogger(__name__)


router = APIRouter(prefix="/api/caja", tags=["Caja"])

# apis.net.pe: RUC v1 funciona sin token (tier gratis); DNI/RENIEC requiere token v2.
# Facturalo/QueVendi consultan con APIS_NET_PE_TOKEN (mismo token para RUC y DNI). Se
# prefiere ese nombre de env var; si no está, cae a APIS_NET_PE_KEY (compat).
APIS_NET_PE_KEY = os.getenv("APIS_NET_PE_KEY", "")
APIS_NET_PE_TOKEN = os.getenv("APIS_NET_PE_TOKEN", "") or APIS_NET_PE_KEY

# Router para la página HTML (sin prefix)
page_router = APIRouter(tags=["Caja"])

# ── Tanda 22: rutas de CONSULTA de Caja → inicio de sesión + rol (401/403 en JSON) ──────────────
# El control es por sesión y rol, NUNCA por caja abierta: con la caja cerrada se sigue consultando.
# _T22_CONSULTA: lectura (historial, comprobantes, deudas, sesiones, PDF, vista previa del cobro, DNI/RUC).
# Colegiado, user, editor, etc.: 403. Las acciones que mueven dinero NO usan esto (tienen su propio control).
from app.utils.sesion_api import exigir_roles as _t22_exigir_roles
_T22_ROLES_CONSULTA = ("cajero", "secretaria", "tesorero", "admin", "sote", "decano")
_T22_CONSULTA = Depends(_t22_exigir_roles(*_T22_ROLES_CONSULTA))

# ── Tanda 24: ACCIONES de Caja → freno de rol en el decorador (401/403 JSON), ANTES de buscar ningún registro ──
# Roles según el historial de producción (28-nov): abrir/cerrar = admin y cajero; corrección = cajero (442) y admin (27);
# solicitar anulación = cajero (33) [+1 «editor» en ago: caso raro, queda fuera]; egreso = admin y cajero.
_T24_CAJA = Depends(_t22_exigir_roles("cajero", "admin", "sote"))                     # abrir/cerrar caja, bingazo
_T24_EGRESO = Depends(_t22_exigir_roles("cajero", "tesorero", "admin", "sote"))       # registrar egreso
_T24_SOLICITUD = Depends(_t22_exigir_roles("cajero", "secretaria", "admin", "sote"))  # solicitar anulación
_T24_CORRECCION = Depends(_t22_exigir_roles("cajero", "admin", "sote"))               # corrección de deudas


PERU_TZ = timezone(timedelta(hours=-5))


def a_lima(dt, fmt: str = "%d/%m/%Y %H:%M"):
    """Convierte un datetime a hora Lima (UTC-5) y formatea para frontend."""
    if dt is None:
        return None
    if getattr(dt, "tzinfo", None) is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(PERU_TZ).strftime(fmt)


def _inicio_dia_peru_utc(fecha=None):
    """
    Retorna medianoche Perú convertida a UTC naive (para comparar con created_at).
    fecha: date object o None para hoy.
    Medianoche Perú (00:00 UTC-5) = 05:00 UTC
    """
    if fecha is None:
        ahora_peru = datetime.now(PERU_TZ)
        fecha = ahora_peru.date()
    # Medianoche Perú en UTC = fecha 05:00:00 UTC
    return datetime(fecha.year, fecha.month, fecha.day, 5, 0, 0)

def _fin_dia_peru_utc(fecha=None):
    """Fin del día Perú (23:59:59) convertido a UTC naive."""
    inicio = _inicio_dia_peru_utc(fecha)
    return inicio + timedelta(days=1)


@page_router.get("/caja")
async def pagina_caja(request: Request, member: Member = Depends(get_current_member),
                      db: Session = Depends(get_db)):
    _org = db.query(Organization).first()
    _cfg = (_org.config or {}) if _org else {}
    puede_nc = member.role in ("admin", "sote") or _cfg.get("cajera_puede_emitir_nc", False)
    return templates.TemplateResponse("pages/caja.html", {
        "request": request,
        "puede_emitir_nc": puede_nc,
        "member_role": member.role,
    })


PERU_TZ = timezone(timedelta(hours=-5))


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
    habilitado: bool = False
    condicion: str = "habil"      # NUEVO zClaude-97b
    # zClaude-97f: marca opcional de transeúnte
    es_transeunte: bool = False
    fecha_fin_transeunte: Optional[str] = None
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
    # zClaude-77: clasificacion para el modal de fraccionamiento
    mostrar: bool = True
    preseleccionada: bool = True
    bloqueada: bool = False
    categoria: str = "historica"

    class Config:
        from_attributes = True


class ItemCobro(BaseModel):
    """Item individual a cobrar"""
    tipo: str = "deuda"
    deuda_id: Optional[int] = None
    concepto_id: Optional[int] = None
    descripcion: str = ""
    cantidad: int = 1
    monto_unitario: float = 0
    monto_total: float = 0
    # Tanda 52 (E3): tipo «cuota_mes» = cuota ordinaria de ese año y mes (se crea en el mismo cobro si no existe).
    anio: Optional[int] = None
    mes: Optional[int] = None


# Pago mixto: catálogo de medios permitidos en el desglose.
_MEDIOS_VALIDOS = {"efectivo", "tarjeta", "yape", "plin", "transferencia"}


class MedioPago(BaseModel):
    """Un medio dentro de un pago mixto (varios medios en una operación)."""
    metodo: str
    monto: float
    referencia: Optional[str] = None


class RegistrarCobroRequest(BaseModel):
    """Request para registrar un cobro"""
    colegiado_id: Optional[int] = None
    items: List[ItemCobro]
    total: float
    metodo_pago: str = "efectivo"
    referencia_pago: Optional[str] = None
    observaciones: Optional[str] = None
    tipo_comprobante: str = "03"
    cliente_ruc: Optional[str] = None
    cliente_razon_social: Optional[str] = None
    cliente_direccion: Optional[str] = None
    forma_pago: str = "contado"
    # zClaude-98a: datos del cliente cuando es Público general y pide boleta a su DNI
    cliente_dni: Optional[str] = None
    cliente_nombres: Optional[str] = None
    # Pago mixto (opción b): si viene, es el desglose de medios. Retrocompatible:
    # sin `medios` → flujo actual con `metodo_pago` único.
    medios: Optional[List[MedioPago]] = None

    @model_validator(mode="after")
    def _validar_medios(self):
        if self.medios:
            for m in self.medios:
                if (m.metodo or "").lower() not in _MEDIOS_VALIDOS:
                    raise ValueError(f"Método no válido en el desglose: {m.metodo}")
                if not m.monto or m.monto <= 0:
                    raise ValueError("Cada medio del desglose debe tener monto > 0")
            suma = round(sum(m.monto for m in self.medios), 2)
            if abs(suma - round(self.total, 2)) > 0.01:
                raise ValueError(f"El desglose (S/{suma:.2f}) no suma el total (S/{self.total:.2f})")
        return self


class CobroResponse(BaseModel):
    success: bool
    mensaje: str
    payment_id: Optional[int] = None
    total: float = 0
    comprobante_emitido: Optional[bool] = None
    comprobante_numero: Optional[str] = None
    comprobante_pdf: Optional[str] = None
    comprobante_estado: Optional[str] = None
    comprobante_mensaje: Optional[str] = None


# ============================================================
# SCHEMAS EGRESOS
# ============================================================

class EgresoRequest(BaseModel):
    monto: float
    concepto: str
    responsable: str
    detalle: Optional[str] = None
    tipo: str = "gasto"

class LiquidarEgresoRequest(BaseModel):
    monto_factura: float
    numero_documento: Optional[str] = None
    observaciones: Optional[str] = None


# zClaude-78: alta rapida de colegiado desde /caja
class AltaRapidaSchema(BaseModel):
    dni: str = Field(..., min_length=8, max_length=8)
    apellidos_nombres: str = Field(..., min_length=4, max_length=300)
    telefono: str = Field(..., min_length=9, max_length=9)
    email: EmailStr
    # zClaude-97f: marca opcional de transeúnte
    es_transeunte: bool = False
    fecha_fin_transeunte: Optional[date] = None

    @field_validator("dni")
    @classmethod
    def dni_solo_digitos(cls, v):
        if not v.isdigit():
            raise ValueError("DNI debe ser 8 dígitos numéricos")
        return v

    @field_validator("telefono")
    @classmethod
    def whatsapp_peruano(cls, v):
        if not _re_z78.match(r"^9\d{8}$", v):
            raise ValueError("WhatsApp debe ser 9 dígitos comenzando en 9")
        return v

    @field_validator("apellidos_nombres")
    @classmethod
    def texto_valido(cls, v):
        v = v.strip()
        if not _re_z78.match(r"^[A-Za-zÁÉÍÓÚÑáéíóúñ\s\.\-]+$", v):
            raise ValueError("Solo letras, espacios, guiones y puntos")
        return v


# ============================================================
# ENDPOINTS
# ============================================================

@router.get("/buscar-colegiado", dependencies=[_T22_CONSULTA])
async def buscar_colegiado(
    q: str = Query(..., min_length=2, description="DNI, matrícula o nombre"),
    db: Session = Depends(get_db),
):
    """
    Busca colegiados por DNI, código de matrícula o nombre.
    Retorna lista con resumen de deudas.
    """
    # Tanda 30: buscador ÚNICO (matrícula con cualquier prefijo, DNI y nombre parciales).
    from app.services.buscador_colegiado import buscar_colegiados
    colegiados = buscar_colegiados(db, q, limit=20)

    # Tanda 15: la deuda del buscador y de la cabecera es LA misma que la de Secretaría, la ficha
    # y el motor de habilidad (deuda_total_colegiado). Antes sumaba el monto ORIGINAL de toda deuda
    # pendiente, incluidas las marcadas como condonadas que conservaban saldo.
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
            habilitado=(col.condicion in ('habil', 'vitalicio')),
            condicion=(col.condicion or "habil"),   # NUEVO zClaude-97b
            # zClaude-97f
            es_transeunte=bool(getattr(col, 'es_transeunte', False)),
            fecha_fin_transeunte=(col.fecha_fin_transeunte.isoformat()
                                  if getattr(col, 'fecha_fin_transeunte', None) else None),
            total_deuda=float(_det["total"] or 0),
            deudas_pendientes=_n,
        ))

    return resultados


@router.get("/meses/{colegiado_id}", dependencies=[_T22_CONSULTA])
async def meses_por_anio(colegiado_id: int, anio: Optional[int] = None, db: Session = Depends(get_db)):
    """Tanda 52 (E3): los 12 meses de un año para «Pagar meses» (solo lectura; la lógica está en cuotas_mes_service)."""
    from app.services.cuotas_mes_service import hoy_lima as _t52_hoy, situacion_anio as _t52_situacion
    colegiado = db.query(Colegiado).filter(Colegiado.id == colegiado_id).first()
    if not colegiado:
        raise HTTPException(404, detail="Colegiado no encontrado")
    return _t52_situacion(db, colegiado, int(anio or (_t52_hoy().year + 1)))


@router.get("/deudas/{colegiado_id}", dependencies=[_T22_CONSULTA])
async def obtener_deudas(
    colegiado_id: int,
    db: Session = Depends(get_db),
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
        # Para status='pending' la deuda no tiene pagos aplicados → saldo = amount.
        # Defensivo contra corrupción donde balance quedó en 0 tras revertir.
        if d.status == "pending":
            saldo = monto
        else:
            saldo = float(d.balance or 0)
        clasif = clasificar_deuda_para_fraccionamiento(d)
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
            **clasif,
        ))

    return {
        "colegiado": {
            "id": colegiado.id,
            "dni": colegiado.dni,
            "codigo_matricula": colegiado.codigo_matricula,
            "apellidos_nombres": colegiado.apellidos_nombres,
            "habilitado": (colegiado.condicion in ('habil', 'vitalicio')),
            "condicion": (colegiado.condicion or "habil"),   # NUEVO zClaude-97b
            # zClaude-97f
            "es_transeunte": bool(getattr(colegiado, 'es_transeunte', False)),
            "fecha_fin_transeunte": (colegiado.fecha_fin_transeunte.isoformat()
                                     if getattr(colegiado, 'fecha_fin_transeunte', None) else None),
        },
        "deudas": resultado,
        "total_deuda": sum(d.saldo for d in resultado),
    }


# zClaude-78: alta rapida de colegiado desde /caja
@router.post("/colegiado/alta-rapida")
async def colegiado_alta_rapida(
    payload: AltaRapidaSchema,
    db: Session = Depends(get_db),
    member: Member = Depends(get_current_member),
):
    """
    Registro inmediato de colegiado desde /caja.
    - Asigna matrícula 10-NNNN auto (siguiente disponible).
    - Reintenta hasta 5 veces ante carrera concurrente (IntegrityError).
    - NO crea User ni genera deudas.
    """
    if member.role not in ("cajero", "secretaria", "tesorero", "admin", "sote"):
        raise HTTPException(403, "Acceso restringido")

    org = db.query(Organization).first()
    if not org:
        raise HTTPException(500, "Sin organización configurada")

    # 1. DNI duplicado
    existente = db.query(Colegiado).filter(Colegiado.dni == payload.dni).first()
    if existente:
        raise HTTPException(
            409,
            detail={
                "code": "DNI_EXISTE",
                "colegiado_id": existente.id,
                "codigo_matricula": existente.codigo_matricula,
                "apellidos_nombres": existente.apellidos_nombres,
            },
        )

    MAX_INTENTOS = 5
    for intento in range(MAX_INTENTOS):
        codigo_matricula = calcular_siguiente_matricula(db)
        try:
            nuevo = Colegiado(
                organization_id=org.id,
                codigo_matricula=codigo_matricula,
                dni=payload.dni,
                apellidos_nombres=payload.apellidos_nombres.upper().strip(),
                telefono=payload.telefono.strip(),
                email=payload.email.lower().strip(),
                condicion="habil",
                fecha_colegiatura=datetime.now(PERU_TZ),
                tiene_dni_real=True,
                tipo_documento="DNI",
                # zClaude-97f: marca opcional de transeúnte
                es_transeunte=bool(payload.es_transeunte),
                fecha_fin_transeunte=payload.fecha_fin_transeunte,
            )
            db.add(nuevo)
            db.commit()
            db.refresh(nuevo)
            logger.info(
                "[zClaude-78] Alta rápida colegiado id=%s mat=%s dni=%s por member_id=%s",
                nuevo.id, codigo_matricula, payload.dni, member.id,
            )

            # DER-COL: pre-generar la deuda de Derecho de Colegiatura CON SALDO
            # (status='pending', balance=monto_base) para cobro parcial por la rama
            # item.tipo=='deuda' de registrar_cobro. Monto desde conceptos_cobro.monto_base
            # (NO hardcodeado). Idempotente; no bloquea el alta si falla.
            try:
                concepto_der = db.query(ConceptoCobro).filter(
                    ConceptoCobro.organization_id == org.id,
                    ConceptoCobro.codigo == "DER-COL",
                ).first()
                if concepto_der and float(concepto_der.monto_base or 0) > 0:
                    ya_der = db.query(Debt).filter(
                        Debt.colegiado_id == nuevo.id,
                        Debt.concepto_cobro_id == concepto_der.id,
                    ).first()
                    if not ya_der:
                        _monto_der = float(concepto_der.monto_base)
                        db.add(Debt(
                            organization_id=org.id,
                            colegiado_id=nuevo.id,
                            concepto_cobro_id=concepto_der.id,
                            concept=concepto_der.nombre,
                            debt_type="derecho",
                            amount=_monto_der,
                            balance=_monto_der,
                            status="pending",
                            estado_gestion="vigente",
                            origen="caja",
                            fecha_generacion=datetime.now(PERU_TZ).date(),
                        ))
                        # CAMBIO 1b: nace INHÁBIL con DER-COL pendiente (saldo>0), SOLO si
                        # se creó la deuda. Así el blindaje Opción B no revierte: nace
                        # inhabil → cobro parcial sigue inhabil → cobro total → habil.
                        nuevo.condicion = "inhabil"
                        nuevo.motivo_inhabilidad = "DER-COL pendiente"
                        db.commit()
            except Exception as e:
                db.rollback()
                logger.error("[DER-COL] Error pre-generando deuda DER-COL para %s: %s",
                             nuevo.codigo_matricula, e)

            # zClaude-97g: generar cuotas ordinarias del año en curso
            cuotas_resultado = {"generadas": 0, "omitidas": 0, "errores": 0}
            try:
                cuotas_resultado = generar_cuotas_para_colegiado_nuevo(
                    db=db,
                    colegiado=nuevo,
                    organization_id=org.id,
                )
                if cuotas_resultado.get("generadas", 0) > 0:
                    db.commit()
                logger.info(
                    "[zClaude-97g] Cuotas generadas para %s: %d generadas, %d omitidas, %d errores",
                    nuevo.codigo_matricula,
                    cuotas_resultado.get("generadas", 0),
                    cuotas_resultado.get("omitidas", 0),
                    cuotas_resultado.get("errores", 0),
                )
            except Exception as e:
                # NO bloqueamos el alta si falla la generación de cuotas
                db.rollback()
                logger.error(
                    "[zClaude-97g] Error generando cuotas para %s: %s",
                    nuevo.codigo_matricula, e,
                )

            return {
                "id": nuevo.id,
                "codigo_matricula": nuevo.codigo_matricula,
                "dni": nuevo.dni,
                "apellidos_nombres": nuevo.apellidos_nombres,
                "email": nuevo.email,
                "telefono": nuevo.telefono,
                "condicion": nuevo.condicion,
                # CAMBIO 1b: reflejar la condición real (INHÁBIL si nació con DER-COL pendiente).
                "habilitado": nuevo.condicion in ("habil", "vitalicio"),
                # zClaude-97g: información de cuotas generadas
                "cuotas_generadas": cuotas_resultado.get("generadas", 0),
                # zClaude-97f
                "es_transeunte": bool(nuevo.es_transeunte),
                "fecha_fin_transeunte": (nuevo.fecha_fin_transeunte.isoformat()
                                         if nuevo.fecha_fin_transeunte else None),
                "fecha_colegiatura": nuevo.fecha_colegiatura.isoformat() if nuevo.fecha_colegiatura else None,
                "total_deuda": 0.0,
                "deudas_pendientes": 0,
            }
        except IntegrityError as e:
            db.rollback()
            msg = str(getattr(e, "orig", e)).lower()
            if "matricula" in msg and intento < MAX_INTENTOS - 1:
                continue  # carrera: otro cajero ganó esta matrícula
            if "dni" in msg:
                # DNI duplicado en ventana de carrera
                ya = db.query(Colegiado).filter(Colegiado.dni == payload.dni).first()
                raise HTTPException(
                    409,
                    detail={
                        "code": "DNI_EXISTE",
                        "colegiado_id": ya.id if ya else None,
                        "codigo_matricula": ya.codigo_matricula if ya else None,
                        "apellidos_nombres": ya.apellidos_nombres if ya else None,
                    },
                )
            logger.error("[zClaude-78] IntegrityError no recuperable: %s", e)
            raise HTTPException(500, "No se pudo registrar el colegiado")

    raise HTTPException(500, "No se pudo asignar matrícula tras varios intentos")


# zClaude-79: vista previa antes de capturar datos en el modal
@router.get("/colegiado/proxima-matricula")
async def colegiado_proxima_matricula(
    db: Session = Depends(get_db),
    member: Member = Depends(get_current_member),
):
    """
    Devuelve la matrícula que SE ASIGNARÍA en este momento (referencial,
    no reservada) y el último colegiado registrado con prefijo 10-.
    """
    if member.role not in ("cajero", "secretaria", "tesorero", "admin", "sote"):
        raise HTTPException(403, "Acceso restringido")

    proxima = calcular_siguiente_matricula(db)

    sql = text("""
        SELECT id, codigo_matricula, apellidos_nombres, fecha_colegiatura, created_at
        FROM colegiados
        WHERE codigo_matricula LIKE :prefijo
        ORDER BY id DESC
        LIMIT 1
    """)
    row = db.execute(sql, {"prefijo": "10-%"}).fetchone()

    ultimo = None
    if row:
        fecha_iso = None
        if row.fecha_colegiatura:
            fecha_iso = row.fecha_colegiatura.date().isoformat() \
                if hasattr(row.fecha_colegiatura, "date") \
                else str(row.fecha_colegiatura)
        elif row.created_at:
            fecha_iso = row.created_at.date().isoformat() \
                if hasattr(row.created_at, "date") \
                else str(row.created_at)
        ultimo = {
            "matricula": row.codigo_matricula,
            "nombre_completo": (row.apellidos_nombres or "").strip(),
            "fecha_inscripcion": fecha_iso,
        }

    return {
        "proxima_matricula": proxima,
        "ultimo_registrado": ultimo,
    }


@router.get("/conceptos", dependencies=[_T22_CONSULTA])
async def listar_conceptos(
    categoria: Optional[str] = None,
    solo_publico: bool = False,
    db: Session = Depends(get_db),
):
    """Lista conceptos de cobro disponibles para la caja."""
    query = db.query(ConceptoCobro).filter(ConceptoCobro.activo == True)

    if categoria:
        query = query.filter(ConceptoCobro.categoria == categoria)
    if solo_publico:
        query = query.filter(ConceptoCobro.aplica_a_publico == True)

    conceptos = query.order_by(ConceptoCobro.orden, ConceptoCobro.nombre).all()

    return [{
        "id": c.id,
        "codigo": c.codigo,
        "nombre": c.nombre,
        "nombre_corto": c.nombre_corto,
        "categoria": c.categoria,
        "monto_base": c.monto_base,
        "permite_monto_libre": c.permite_monto_libre,
        "afecto_igv": c.afecto_igv,
        "requiere_colegiado": c.requiere_colegiado,
        "maneja_stock": c.maneja_stock,
        "stock_actual": c.stock_actual if c.maneja_stock else None,
    } for c in conceptos]


@router.get("/categorias", dependencies=[_T22_CONSULTA])
async def listar_categorias(db: Session = Depends(get_db)):
    """Lista las categorías de conceptos que tienen conceptos activos"""
    categorias = db.query(
        ConceptoCobro.categoria,
        func.count(ConceptoCobro.id).label("total")
    ).filter(
        ConceptoCobro.activo == True
    ).group_by(ConceptoCobro.categoria).order_by(ConceptoCobro.categoria).all()

    NOMBRES = {
        "cuotas": "Cuotas", "constancias": "Constancias", "derechos": "Derechos",
        "capacitacion": "Capacitación", "alquileres": "Alquileres",
        "recreacion": "Recreación", "mercaderia": "Mercadería",
        "multas": "Multas", "eventos": "Eventos", "otros": "Otros",
    }

    return [{
        "codigo": cat,
        "nombre": NOMBRES.get(cat, cat.title()),
        "total": total,
    } for cat, total in categorias]


# ============================================================
# COBRAR — Endpoint principal
# ============================================================

@router.post("/cobrar", response_model=CobroResponse)
async def registrar_cobro(
    cobro: RegistrarCobroRequest,
    db: Session = Depends(get_db),
    member: Member = Depends(get_current_member),
):
    """
    Registra un cobro presencial.
    1. Valida items  2. Crea Payment  3. Marca deudas pagadas
    4. Actualiza stock  5. Emite comprobante vía facturalo.pro
    """
    # Seguridad: el cobro exige sesión y rol de caja. Roles = los que registraron
    # cobros en los últimos 90 días (cajero, admin) + sote.
    if member.role not in ("cajero", "admin", "sote"):
        raise HTTPException(403, detail="Acceso restringido: tu rol no puede registrar cobros")

    ahora = datetime.now(PERU_TZ)

    org = db.query(Organization).first()
    if not org:
        raise HTTPException(500, detail="Sin organización configurada")

    colegiado = None
    if cobro.colegiado_id:
        colegiado = db.query(Colegiado).filter(
            Colegiado.id == cobro.colegiado_id
        ).first()
        if not colegiado:
            raise HTTPException(404, detail="Colegiado no encontrado")
        # zClaude-97i: validacion defensa - colegiado debe tener DNI valido
        # antes de emitir comprobante SUNAT (cliente_num_doc es NOT NULL).
        # Solo bloqueamos si va a haber emisión de boleta (tipo 03) sin RUC forzado.
        _tipo = (cobro.tipo_comprobante or "03").strip()
        _ruc  = (cobro.cliente_ruc or "").strip()
        if _tipo == "03" and not _ruc:
            _dni = (colegiado.dni or "").strip()
            if len(_dni) != 8 or not _dni.isdigit():
                raise HTTPException(
                    status_code=422,
                    detail={
                        "code": "DNI_FALTA",
                        "mensaje": f"El colegiado {colegiado.codigo_matricula} no tiene DNI registrado. Pasalo por Secretaria para regularizar antes de cobrar.",
                        "colegiado_id": colegiado.id,
                        "codigo_matricula": colegiado.codigo_matricula,
                        "apellidos_nombres": colegiado.apellidos_nombres,
                    },
                )

    # ── Validar y procesar items ──
    total_calculado = 0
    items_procesados = []
    deudas_a_pagar = []

    for item in cobro.items:
        # Tanda 52 (E3 «pagar cualquier mes y año»): año + mes → deuda concreta. Si no existe se CREA aquí, sin commit:
        # el único commit de este cobro la confirma; si el cobro falla, no queda nada. Luego sigue como una deuda más.
        if item.tipo == "cuota_mes":
            from app.services.cuotas_mes_service import resolver_item as _t52_resolver
            try:
                _t52_deuda, _ = _t52_resolver(db, colegiado, item.anio, item.mes, item.monto_total,
                                              actor_user_id=member.user_id, actor_rol=member.role)
            except ValueError as _t52_e:
                raise HTTPException(409, detail=str(_t52_e))
            item = ItemCobro(tipo="deuda", deuda_id=_t52_deuda.id, monto_total=item.monto_total or 0)
        if item.tipo == "deuda" and item.deuda_id:
            deuda = db.query(Debt).filter(
                Debt.id == item.deuda_id,
                Debt.status.in_(["pending", "partial"]),
            ).first()
            if not deuda:
                raise HTTPException(400, detail=f"Deuda {item.deuda_id} no encontrada o ya pagada")
            # Tanda 13 (autorizado por Duilio — protección del dinero): un cobro solo puede imputar
            # deudas del colegiado al que se emite la boleta. Antes se aceptaba la deuda de otro.
            if deuda.colegiado_id != cobro.colegiado_id:
                raise HTTPException(400, detail=(
                    f"La deuda {item.deuda_id} no pertenece al colegiado de este cobro. "
                    "Vuelve a buscar al colegiado y arma el cobro de nuevo."))

            # Para status='pending' la deuda no tiene pagos aplicados → saldo = amount.
            if deuda.status == "pending":
                saldo = float(deuda.amount or 0)
            else:
                saldo = float(deuda.balance or 0)

            # zClaude-96: monto a aplicar viene del frontend como item.monto_total.
            # Si no llega o es 0, asumimos pago total (compatibilidad hacia atrás).
            monto_aplicar = float(item.monto_total) if item.monto_total and item.monto_total > 0 else saldo

            # Validar rango: 0 < monto_aplicar <= saldo (tolerancia de céntimo).
            if monto_aplicar <= 0:
                raise HTTPException(400, detail=f"Monto inválido para deuda {item.deuda_id}: debe ser mayor a 0")
            if monto_aplicar > saldo + 0.01:
                raise HTTPException(400, detail=f"Monto S/{monto_aplicar:.2f} excede el saldo S/{saldo:.2f} de la deuda {item.deuda_id}")

            items_procesados.append({
                "tipo": "deuda",
                "deuda_id": deuda.id,
                "descripcion": f"{deuda.concept or 'Cuota'} {deuda.periodo or ''}".strip(),
                "monto": monto_aplicar,
                "monto_total": monto_aplicar,
                "saldo_original": saldo,
            })
            deudas_a_pagar.append({"deuda": deuda, "aplicar": monto_aplicar, "saldo_previo": saldo})
            total_calculado += monto_aplicar

        elif item.tipo == "concepto" and item.concepto_id:
            concepto = db.query(ConceptoCobro).filter(
                ConceptoCobro.id == item.concepto_id,
                ConceptoCobro.activo == True,
            ).first()
            if not concepto:
                raise HTTPException(400, detail=f"Concepto {item.concepto_id} no encontrado")

            if concepto.permite_monto_libre:
                monto = item.monto_unitario if item.monto_unitario > 0 else concepto.monto_base
            else:
                monto = concepto.monto_base

            if monto <= 0:
                raise HTTPException(400, detail=f"Monto inválido para {concepto.nombre}")

            if concepto.maneja_stock:
                if concepto.stock_actual < item.cantidad:
                    raise HTTPException(400,
                        detail=f"Stock insuficiente de {concepto.nombre}: disponible {concepto.stock_actual}")

            monto_total = monto * item.cantidad
            items_procesados.append({
                "tipo": "concepto",
                "concepto_id": concepto.id,
                "codigo": concepto.codigo,
                "descripcion": concepto.nombre,
                "cantidad": item.cantidad,
                "monto_unitario": monto,
                "monto_total": monto_total,
                "afecto_igv": concepto.afecto_igv,
            })
            total_calculado += monto_total

            if concepto.maneja_stock:
                concepto.stock_actual -= item.cantidad

        else:
            if item.monto_total <= 0:
                raise HTTPException(400, detail="Item sin monto")
            items_procesados.append({
                "tipo": "libre",
                "descripcion": item.descripcion or "Otros",
                "cantidad": item.cantidad,
                "monto_total": item.monto_total,
            })
            total_calculado += item.monto_total

    if not items_procesados:
        raise HTTPException(400, detail="No hay items para cobrar")

    if abs(total_calculado - cobro.total) > 0.02:
        raise HTTPException(400,
            detail=f"Total no coincide: calculado={total_calculado:.2f}, enviado={cobro.total:.2f}")

    # ── CREAR PAYMENT ──
    descripciones = [i["descripcion"] for i in items_procesados]
    descripcion_pago = "; ".join(descripciones[:5])
    if len(descripciones) > 5:
        descripcion_pago += f" (+{len(descripciones) - 5} más)"

    # Incluir IDs de deudas en notes para reconstruir en facturación.
    # zClaude-96: deudas_a_pagar ahora es lista de dicts; extraer .deuda.id
    ids_deudas = [str(item_dp["deuda"].id) for item_dp in deudas_a_pagar]
    ids_str = ",".join(ids_deudas)

    # Conceptos sin Debt asociado (ej. constancias con genera_deuda=False)
    # se serializan en base64 para que _construir_items los emita como ítems.
    conceptos_para_boleta = [
        {
            "nombre": i["descripcion"],
            "monto_unitario": float(i.get("monto_unitario") or 0) or float(i["monto_total"]) / max(int(i.get("cantidad", 1)), 1),
            "monto_total": float(i["monto_total"]),
            "cantidad": int(i.get("cantidad", 1)),
            "codigo": i.get("codigo") or "SRV001",
        }
        for i in items_procesados
        if i["tipo"] == "concepto"
    ]
    notes_str = f"[CAJA] {descripcion_pago} [DEBT_IDS:{ids_str}]"
    if conceptos_para_boleta:
        cb = base64.b64encode(
            json.dumps(conceptos_para_boleta, ensure_ascii=False).encode("utf-8")
        ).decode("ascii")
        notes_str += f" [CONCEPTOS_B64:{cb}]"

    # Pago mixto: si viene desglose de medios, el método del payment es 'mixto'
    # (o el método único si es un solo medio). Retrocompatible: sin medios → metodo_pago.
    _medios = cobro.medios or None
    _es_mixto = bool(_medios and len(_medios) > 1)
    _pm = "mixto" if _es_mixto else (_medios[0].metodo.lower() if _medios else cobro.metodo_pago)

    payment = Payment(
        organization_id=org.id,
        colegiado_id=cobro.colegiado_id,
        amount=Decimal(str(cobro.total)),
        payment_method=_pm,
        operation_code=cobro.referencia_pago,
        notes=notes_str,
        status="approved",
        reviewed_at=ahora,
    )

    if cobro.tipo_comprobante == "01" and cobro.cliente_ruc:
        payment.pagador_tipo = "empresa"
        payment.pagador_documento = cobro.cliente_ruc
        payment.pagador_nombre = cobro.cliente_razon_social
    # zClaude-98a: boleta a Público general con DNI real → se persiste como
    # 'tercero' y FacturacionService._obtener_datos_cliente lo emite con tipo_doc=1.
    # Si el DNI queda en el default 99999999 (o vacío), NO se fuerza: la boleta
    # genérica conserva el comportamiento actual (tipo_doc 0 / CLIENTE VARIOS).
    elif (cobro.tipo_comprobante == "03" and colegiado is None
          and (cobro.cliente_dni or "").strip() not in ("", "99999999")):
        _dni_cli = (cobro.cliente_dni or "").strip()
        _nom_cli = (cobro.cliente_nombres or "").strip().upper()
        if not (_dni_cli.isdigit() and len(_dni_cli) == 8):
            raise HTTPException(400, detail="DNI del cliente debe tener 8 dígitos numéricos")
        if len(_nom_cli) < 3:
            raise HTTPException(400, detail="Apellidos y Nombres del cliente son obligatorios (mín. 3 caracteres)")
        payment.pagador_tipo = "tercero"
        payment.pagador_documento = _dni_cli
        payment.pagador_nombre = _nom_cli

    db.add(payment)
    db.flush()

    # Pago mixto: persistir el desglose de medios (solo si mixto). Un pago simple
    # NO crea splits → arqueo lo suma por payment_method (retrocompat).
    if _es_mixto:
        for md in _medios:
            db.execute(text("""
                INSERT INTO payment_splits (payment_id, metodo, monto, operation_code, created_at)
                VALUES (:pid, :m, :mo, :oc, NOW())
            """), {"pid": payment.id, "m": md.metodo.lower(),
                   "mo": md.monto, "oc": (md.referencia or None)})

    # ── zClaude-FIXFRACC (partes b+c): SINCRONIZAR el PLAN de fraccionamiento ──
    # Bug histórico: al cobrar una cuota de fracc, /cobrar pagaba la DEUDA ESPEJO
    # (debt_type='fraccionamiento') pero NO sincronizaba fraccionamiento_cuotas /
    # saldo_pendiente / cuota_inicial_pagada / habilidad → cuota "·sin enlace",
    # saldo stale, colegiado no habilitado (y constancia sin emitir). Aquí se cierra
    # el circuito, ANTES del bloque de certificado para que la inicial habilite y la
    # constancia salga hábil. Aditivo, idempotente (skip si la cuota ya está pagada).
    import re as _re_fx
    from app.services.fraccionamiento_service import (
        pagar_cuota_fraccionamiento as _pagar_cuota_fx,
    )
    _pago_inicial_fracc = False
    _hab_hasta_fracc = None
    _fracc_hab_id = None
    for _dp in deudas_a_pagar:
        _d = _dp["deuda"]
        if getattr(_d, "debt_type", None) != "fraccionamiento" or not getattr(_d, "fraccionamiento_id", None):
            continue
        _aplicar = float(_dp["aplicar"])
        _saldo_previo = float(_dp["saldo_previo"])
        if (_saldo_previo - _aplicar) > 0.01:
            continue  # solo sincroniza en pago COMPLETO de la cuota
        _m = _re_fx.search(r"num:(\d+)", _d.notes or "")
        if not _m:
            continue
        _ncuota = int(_m.group(1))
        _cuota = db.query(FraccionamientoCuota).filter(
            FraccionamientoCuota.fraccionamiento_id == _d.fraccionamiento_id,
            FraccionamientoCuota.numero_cuota == _ncuota,
        ).first()
        if not _cuota or _cuota.pagada:
            continue
        _fr = db.query(Fraccionamiento).filter(Fraccionamiento.id == _d.fraccionamiento_id).first()
        if not _fr or _fr.estado != "activo":
            continue
        _res_fx = _pagar_cuota_fx(
            db=db, fraccionamiento_id=_d.fraccionamiento_id, numero_cuota=_ncuota,
            monto=_aplicar, metodo_pago=_pm,
            operador_nota=f"[CAJA #{payment.id}] sync cuota fracc (FIXFRACC)",
            payment_obj=payment,
        )
        # Cuota MENSUAL: extiende la habilidad hasta el fin del mes de la cuota, igual
        # que Secretaría (registrar-pago-cuota-fracc). Se queda con la fecha más lejana
        # si se pagan varias cuotas en el mismo cobro.
        if _ncuota != 0 and _res_fx.get("habilidad_hasta"):
            _hh = date.fromisoformat(_res_fx["habilidad_hasta"])
            if _hab_hasta_fracc is None or _hh > _hab_hasta_fracc:
                _hab_hasta_fracc = _hh
                _fracc_hab_id = _d.fraccionamiento_id   # tanda 16: plan de la cuota más lejana
        # enlace cuota -> deuda espejo (debt_id no mapeado en ORM -> SQL crudo)
        db.execute(text("UPDATE fraccionamiento_cuotas SET debt_id=:d WHERE id=:cid"),
                   {"d": _d.id, "cid": _cuota.id})
        if _ncuota == 0:
            _pago_inicial_fracc = True

    # Habilitación por CONCESIÓN del inicial (el motor no rehabilita con fracc activo;
    # mismo criterio que refinanciar_core). Solo al pagar la cuota 0.
    if _pago_inicial_fracc and colegiado is not None and \
       colegiado.condicion not in ("vitalicio", "fallecido", "retirado"):
        _fin_mes = fin_de_mes(ahora)                       # día, en hora de Lima
        colegiado.condicion = "habil"
        colegiado.habilidad_vence = vence_hasta(_fin_mes)  # fecha sin hora (00:00 UTC)
        colegiado.fecha_actualizacion_condicion = ahora
    # Cuota mensual pagada: hábil hasta el fin del mes de esa cuota (nunca acorta).
    # Tanda 16: si el cobro adelanta cuotas o completa el plan, no pasa del fin del último
    # periodo que cubren las deudas del plan (ni de la cuota del mes): app/utils/habilidad_plan.py
    if _hab_hasta_fracc is not None and _fracc_hab_id:
        from app.utils.habilidad_plan import limitar as _limitar_hab_plan
        _hab_hasta_fracc = _limitar_hab_plan(db, _fracc_hab_id, _hab_hasta_fracc, ahora.date())   # ahora = hora de Lima
    if _hab_hasta_fracc is not None and colegiado is not None and \
       colegiado.condicion not in ("vitalicio", "fallecido", "retirado"):
        _actual = fecha_habilidad(colegiado.habilidad_vence)
        colegiado.condicion = "habil"
        if _actual is None or _hab_hasta_fracc > _actual:
            colegiado.habilidad_vence = vence_hasta(_hab_hasta_fracc)
        colegiado.fecha_actualizacion_condicion = ahora
    db.flush()

    # ── Si el cobro incluye Constancia de Habilidad, emitir certificado
    #    para que la vigencia se registre y refleje en boleta/observaciones. ──
    incluye_const_hab = any(
        (it.get("codigo") or "").strip().upper() == "CONST-HAB"
        for it in items_procesados if it.get("tipo") == "concepto"
    )
    if incluye_const_hab and cobro.colegiado_id:
        try:
            from app.services.emitir_certificado_service import emitir_certificado_automatico
            from datetime import date as _date_cls, time as _time_cls, timezone as _tz_cls
            res_cert = emitir_certificado_automatico(
                db=db,
                colegiado_id=cobro.colegiado_id,
                payment_id=payment.id,
            )
            if res_cert.get("emitido") and res_cert.get("vigencia_hasta") and colegiado:
                fv = _date_cls.fromisoformat(res_cert["vigencia_hasta"])
                colegiado.habilidad_vence = datetime.combine(fv, _time_cls.min, tzinfo=_tz_cls.utc)
                if hasattr(colegiado, "condicion") and colegiado.condicion not in ("vitalicio",):
                    colegiado.condicion = "habil"
            db.flush()
        except Exception as e:
            logger.warning(f"Error emitiendo certificado en cobro #{payment.id}: {e}")

    # ── APLICAR PAGOS A DEUDAS (zClaude-96: soporta pagos parciales) ──
    for item_dp in deudas_a_pagar:
        deuda = item_dp["deuda"]
        aplicar = float(item_dp["aplicar"])
        saldo_previo = float(item_dp["saldo_previo"])

        # Nuevo balance: saldo previo menos lo aplicado.
        nuevo_balance = max(0.0, saldo_previo - aplicar)
        deuda.balance = nuevo_balance
        deuda.status = "paid" if nuevo_balance <= 0.01 else "partial"

        # Trazabilidad del monto aplicado por deuda.
        db.execute(
            text("""
                INSERT INTO payment_debts (payment_id, debt_id, amount_applied)
                VALUES (:pid, :did, :amt)
            """),
            {"pid": payment.id, "did": deuda.id, "amt": aplicar},
        )

    logger.info(f"[CAJA cobro #{payment.id}] {len(deudas_a_pagar)} deuda(s) aplicada(s); total={cobro.total:.2f}")

    # ── GENERAR DEUDAS para conceptos que genera_deuda ──
    for item in items_procesados:
        if item["tipo"] == "concepto":
            concepto = db.query(ConceptoCobro).filter(
                ConceptoCobro.id == item["concepto_id"]
            ).first()
            if concepto and concepto.genera_deuda and cobro.colegiado_id:
                nueva_deuda = Debt(
                    organization_id=org.id,
                    colegiado_id=cobro.colegiado_id,
                    concept=concepto.nombre,
                    amount=Decimal(str(item["monto_total"])),
                    balance=0,
                    status="paid",
                )
                db.add(nueva_deuda)

    # ── RECALCULAR CONDICIÓN tras aplicar pagos (patrón de secretaria.py) ──
    # Antes el cobro por caja aplicaba pagos pero NO recalculaba la condición
    # (salvo si incluía Constancia), dejando inhábil a quien pagaba sus cuotas.
    # Si NO fue constancia, el motor oficial la sincroniza (umbrales 3/1/1) y se
    # aplica la regla +3 meses por pago completo de diciembre sin multas.
    if colegiado and not incluye_const_hab and colegiado.condicion not in ("vitalicio", "fallecido", "retirado"):
        from app.services.evaluar_habilidad import sincronizar_condicion
        # registrar_cobro no recibe `request`; `org` ya está cargado en scope.
        org_data = {"id": org.id, "config": {}}
        _cond_previa = colegiado.condicion
        sincronizar_condicion(db, colegiado, org_data, solo_rehabilitar=True, origen="caja.cobrar")   # tanda 51
        # Opción B (solo rehabilitar): un pago solo puede mejorar la condición.
        # Si el motor la pasó de habil→inhabil, revertir — así un pago no deshace
        # overrides manuales (dispensas del Decano / correcciones).
        if _cond_previa == "habil" and colegiado.condicion == "inhabil":
            colegiado.condicion = "habil"
            # no tocar habilidad_vence ni motivo_inhabilidad en este caso

        # Tanda 51: «hábil hasta» con la función única (cualquier año, sin huecos; año completo sin multas → 31/03
        # del año siguiente; nunca acorta). Reemplaza la regla anterior de «diciembre pagado → 31/03».
        if any(getattr(d["deuda"], "debt_type", None) == "cuota_ordinaria" for d in deudas_a_pagar):
            from app.utils.habilidad_hasta import extender_tras_pago
            extender_tras_pago(db, colegiado, ahora.date())

    db.commit()

    # ═══ EMITIR COMPROBANTE ELECTRÓNICO ═══
    comprobante_info = {}
    try:
        service = FacturacionService(db, org.id)

        if service.esta_configurado():
            tipo = cobro.tipo_comprobante or "03"

            forzar_cliente = None
            if tipo == "01" and cobro.cliente_ruc:
                forzar_cliente = {
                    "tipo_doc": "6",
                    "num_doc": cobro.cliente_ruc,
                    "nombre": cobro.cliente_razon_social or "",
                    "direccion": cobro.cliente_direccion or "",
                    "email": "",
                }

            resultado = await service.emitir_comprobante_por_pago(
                payment_id=payment.id,
                tipo=tipo,
                forzar_datos_cliente=forzar_cliente,
                sede_id="1",
                forma_pago=cobro.forma_pago,
                observaciones_caja=cobro.observaciones,
            )
            logger.info(f"FACTURALO RESULTADO: {resultado}")

            comprobante_info = {
                "comprobante_emitido": resultado.get("success", False),
                "comprobante_numero": resultado.get("numero_formato"),
                "comprobante_pdf": resultado.get("pdf_url"),
                "comprobante_estado": "aceptado" if resultado.get("success") else "error",
                "comprobante_mensaje": resultado.get("error"),
            }
        else:
            comprobante_info = {
                "comprobante_emitido": False,
                "comprobante_mensaje": "Facturación no configurada",
            }

    except Exception as e:
        logger.error(f"Error facturación: {e}", exc_info=True)
        comprobante_info = {
            "comprobante_emitido": False,
            "comprobante_mensaje": f"Error: {str(e)[:100]}",
        }

    # ── zClaude-97o Hook 6.1: notificación push de pago en caja ──
    # No bloquea el cobro: cualquier fallo se traga en el except.
    # Este endpoint no tiene member autenticado → actor_user_id=None
    # (el cajero no está en seeds de notif_role_categoria.pagos, no recibe push).
    try:
        from app.services.notif_service import disparar_evento
        _extra_ids = []
        if colegiado and colegiado.member and colegiado.member.user_id:
            _extra_ids = [colegiado.member.user_id]
        disparar_evento(
            db=db,
            organization_id=org.id,
            evento_tipo="pago_caja",
            audiencia="categoria:pagos",
            payload={
                "colegiado_id": colegiado.id if colegiado else None,
                "colegiado_nombre": (colegiado.apellidos_nombres if colegiado else None) or "Público general",
                "matricula": (colegiado.codigo_matricula if colegiado else None) or "—",
                "monto": float(payment.amount),
                "conceptos": descripcion_pago,
                "cobrador_nombre": "Caja Oficina",
                "comprobante_numero": comprobante_info.get("comprobante_numero") or "",
                "url_detalle": f"/caja/pago/{payment.id}",
            },
            actor_user_id=None,
            destinatarios_extra_ids=_extra_ids,
        )
        db.commit()
    except Exception as e:
        logger.warning(f"[notif] Error disparando pago_caja: {e}")

    return CobroResponse(
        success=True,
        mensaje=f"Cobro registrado: S/ {cobro.total:.2f} - {cobro.metodo_pago}",
        payment_id=payment.id,
        total=cobro.total,
        **comprobante_info,
    )


# ════════════════════════════════════════════════════════════
# VISTA PREVIA — genera PDF sin tocar BD ni SUNAT
# ════════════════════════════════════════════════════════════

@router.post("/cobrar/preview", dependencies=[_T22_CONSULTA])
async def preview_cobro(
    cobro: RegistrarCobroRequest,
    db: Session = Depends(get_db),
):
    """
    Genera un PDF de vista previa del comprobante que se emitiría,
    sin reservar correlativo, sin persistir Payment/Comprobante
    y sin enviar a SUNAT. Devuelve el PDF en base64.

    Recibe exactamente los mismos parámetros que POST /cobrar.
    """
    import base64
    from app.services.pdf_preview_boleta import generar_pdf_preview

    org = db.query(Organization).first()
    if not org:
        return {"ok": False, "error": "Sin organización configurada"}

    # ── Validar items y construir listas en memoria (sin db.add) ──
    total_calculado = 0.0
    deudas_mock: list = []
    items_mock: list = []

    for item in cobro.items:
        if item.tipo == "deuda" and item.deuda_id:
            deuda = db.query(Debt).filter(
                Debt.id == item.deuda_id,
                Debt.status.in_(["pending", "partial"]),
            ).first()
            if not deuda:
                return {"ok": False, "error": f"Deuda {item.deuda_id} no encontrada o ya pagada"}
            if deuda.status == "pending":
                saldo = float(deuda.amount or 0)
            else:
                saldo = float(deuda.balance or 0)

            # zClaude-96: monto a aplicar (pago parcial). Mismo criterio que /cobrar.
            monto_aplicar = float(item.monto_total) if item.monto_total and item.monto_total > 0 else saldo
            if monto_aplicar <= 0:
                return {"ok": False, "error": f"Monto inválido para deuda {item.deuda_id}: debe ser mayor a 0"}
            if monto_aplicar > saldo + 0.01:
                return {"ok": False, "error": f"Monto S/{monto_aplicar:.2f} excede el saldo S/{saldo:.2f} de la deuda {item.deuda_id}"}

            deudas_mock.append(deuda)
            items_mock.append({
                "tipo": "deuda",
                "deuda_id": deuda.id,
                "descripcion": f"{deuda.concept or 'Cuota'} {deuda.periodo or ''}".strip(),
                "monto": monto_aplicar,
                "monto_total": monto_aplicar,
            })
            total_calculado += monto_aplicar

        elif item.tipo == "concepto" and item.concepto_id:
            concepto = db.query(ConceptoCobro).filter(
                ConceptoCobro.id == item.concepto_id,
                ConceptoCobro.activo == True,
            ).first()
            if not concepto:
                return {"ok": False, "error": f"Concepto {item.concepto_id} no encontrado"}
            if concepto.permite_monto_libre:
                monto = item.monto_unitario if item.monto_unitario > 0 else concepto.monto_base
            else:
                monto = concepto.monto_base
            if monto <= 0:
                return {"ok": False, "error": f"Monto inválido para {concepto.nombre}"}
            monto_total = monto * item.cantidad
            items_mock.append({
                "tipo": "concepto",
                "concepto_id": concepto.id,
                "codigo": concepto.codigo,
                "descripcion": concepto.nombre,
                "cantidad": item.cantidad,
                "monto_unitario": monto,
                "monto_total": monto_total,
                "afecto_igv": concepto.afecto_igv,
            })
            total_calculado += monto_total

        else:
            if item.monto_total <= 0:
                return {"ok": False, "error": "Item sin monto"}
            items_mock.append({
                "tipo": "libre",
                "descripcion": item.descripcion or "Otros",
                "cantidad": item.cantidad,
                "monto_total": item.monto_total,
            })
            total_calculado += item.monto_total

    if not items_mock:
        return {"ok": False, "error": "No hay items para cobrar"}

    if abs(total_calculado - cobro.total) > 0.02:
        return {"ok": False,
                "error": f"Total no coincide: calculado={total_calculado:.2f}, enviado={cobro.total:.2f}"}

    # ── Payment simulado (NO se agrega a la sesión) ──
    ahora = datetime.now(PERU_TZ)
    descripciones = [i["descripcion"] for i in items_mock]
    descripcion_pago = "; ".join(descripciones[:5])
    if len(descripciones) > 5:
        descripcion_pago += f" (+{len(descripciones) - 5} más)"
    ids_deudas = [str(d.id) for d in deudas_mock]
    ids_str = ",".join(ids_deudas)

    conceptos_para_boleta = [
        {
            "nombre": i["descripcion"],
            "monto_unitario": float(i.get("monto_unitario") or 0) or float(i["monto_total"]) / max(int(i.get("cantidad", 1)), 1),
            "monto_total": float(i["monto_total"]),
            "cantidad": int(i.get("cantidad", 1)),
            "codigo": i.get("codigo") or "SRV001",
        }
        for i in items_mock
        if i["tipo"] == "concepto"
    ]
    notes_str = f"[CAJA] {descripcion_pago} [DEBT_IDS:{ids_str}]"
    if conceptos_para_boleta:
        cb = base64.b64encode(
            json.dumps(conceptos_para_boleta, ensure_ascii=False).encode("utf-8")
        ).decode("ascii")
        notes_str += f" [CONCEPTOS_B64:{cb}]"

    payment_mock = Payment(
        organization_id=org.id,
        colegiado_id=cobro.colegiado_id,
        amount=float(cobro.total),
        payment_method=cobro.metodo_pago,
        operation_code=cobro.referencia_pago,
        notes=notes_str,
        status="approved",
        reviewed_at=ahora,
    )
    payment_mock.created_at = ahora
    if cobro.tipo_comprobante == "01" and cobro.cliente_ruc:
        payment_mock.pagador_tipo = "empresa"
        payment_mock.pagador_documento = cobro.cliente_ruc
        payment_mock.pagador_nombre = cobro.cliente_razon_social
    # zClaude-98a: vista previa de boleta a Público general con DNI real (defensivo, sin raise)
    elif (cobro.tipo_comprobante == "03" and not cobro.colegiado_id
          and (cobro.cliente_dni or "").strip() not in ("", "99999999")):
        _dni_prev = (cobro.cliente_dni or "").strip()
        if _dni_prev.isdigit() and len(_dni_prev) == 8:
            payment_mock.pagador_tipo = "tercero"
            payment_mock.pagador_documento = _dni_prev
            payment_mock.pagador_nombre = (cobro.cliente_nombres or "").strip().upper()

    # ── Simular vigencia si el preview incluye CONST-HAB (no emite certificado real) ──
    incluye_const_hab_prev = any(
        (it.get("codigo") or "").strip().upper() == "CONST-HAB"
        for it in items_mock if it.get("tipo") == "concepto"
    )
    if incluye_const_hab_prev and cobro.colegiado_id:
        try:
            from app.services.emitir_certificado_service import calcular_vigencia
            from datetime import date as _date_p, time as _time_p, timezone as _tz_p
            colegiado_prev = db.query(Colegiado).filter(
                Colegiado.id == cobro.colegiado_id
            ).first()
            if colegiado_prev:
                en_fracc = bool(getattr(colegiado_prev, "tiene_fraccionamiento", False))
                fv_sim = calcular_vigencia(_date_p.today(), en_fracc)
                # Setear in-memory (sin commit) para que _construir_items lo lea.
                colegiado_prev.habilidad_vence = datetime.combine(
                    fv_sim, _time_p.min, tzinfo=_tz_p.utc
                )
        except Exception as e:
            logger.warning(f"Preview: error simulando vigencia CONST-HAB: {e}")

    # ── Reutilizar pipeline: cliente + items exactamente como en /cobrar real ──
    try:
        service = FacturacionService(db, org.id)
        tipo = cobro.tipo_comprobante or "03"

        forzar_cliente = None
        if tipo == "01" and cobro.cliente_ruc:
            forzar_cliente = {
                "tipo_doc": "6",
                "num_doc": cobro.cliente_ruc,
                "nombre": cobro.cliente_razon_social or "",
                "direccion": cobro.cliente_direccion or "",
                "email": "",
            }

        cliente_data = service._obtener_datos_cliente(payment_mock, forzar_cliente)
        items_doc = service._construir_items(payment_mock, tipo)

        # Serie resuelta igual que en emisión real (sin reservar correlativo)
        from app.services.facturacion import obtener_serie
        serie = obtener_serie(tipo, sede_id="1", config=service.config) if service.config else (
            "F001" if tipo == "01" else "B001"
        )

        # Totales
        subtotal = float(cobro.total)
        cfg = service.config
        if cfg and cfg.tipo_afectacion_igv == "10" and (cfg.porcentaje_igv or 0) > 0:
            # Precios incluyen IGV — descomponer
            pct = float(cfg.porcentaje_igv) / 100
            subtotal = round(float(cobro.total) / (1 + pct), 2)
            igv = round(float(cobro.total) - subtotal, 2)
        else:
            igv = 0.0
        total = float(cobro.total)

        matricula = None
        if cobro.colegiado_id:
            colegiado = db.query(Colegiado).filter(
                Colegiado.id == cobro.colegiado_id
            ).first()
            if colegiado:
                matricula = colegiado.codigo_matricula

        org_nombre_txt = (cfg.razon_social if cfg and cfg.razon_social else getattr(org, 'name', '')) or ""
        org_ruc_txt = (cfg.ruc if cfg and cfg.ruc else "") or ""
        org_direccion_txt = (cfg.direccion if cfg and cfg.direccion else "") or ""

        # ── Pie de habilidad para preview (mismo formato que la boleta real) ──
        from datetime import date as _d_now
        obs_habilidad_prev = ""
        if cobro.colegiado_id:
            col_obs = db.query(Colegiado).filter(Colegiado.id == cobro.colegiado_id).first()
            fv_obs = getattr(col_obs, "habilidad_vence", None) if col_obs else None
            if fv_obs:
                fv_obs_d = fecha_habilidad(fv_obs)
                if fv_obs_d >= _d_now.today():
                    fv_obs_str = fv_obs_d.strftime("%d/%m/%Y")
                    if incluye_const_hab_prev:
                        obs_habilidad_prev = f"CONSTANCIA DE HABILIDAD VÁLIDA HASTA {fv_obs_str}"
                    else:
                        obs_habilidad_prev = f"Colegiado HÁBIL hasta {fv_obs_str}"

        obs_caja_prev = (cobro.observaciones or "").strip()
        obs_partes = [p for p in (obs_habilidad_prev, obs_caja_prev) if p]
        obs_final_prev = " | ".join(obs_partes) if obs_partes else None

        pdf_bytes = generar_pdf_preview(
            tipo_comprobante=tipo,
            serie=serie,
            cliente=cliente_data,
            items=items_doc,
            subtotal=subtotal,
            igv=igv,
            total=total,
            forma_pago=cobro.forma_pago,
            metodo_pago=cobro.metodo_pago,
            org_nombre=org_nombre_txt,
            org_ruc=org_ruc_txt,
            org_direccion=org_direccion_txt,
            matricula=matricula,
            observaciones=obs_final_prev,
        )

        return {
            "ok": True,
            "pdf_base64": base64.b64encode(pdf_bytes).decode("ascii"),
            "nombre": f"preview_{serie}.pdf",
            "total": total,
            "items_count": len(items_doc),
        }
    except Exception as e:
        logger.error(f"Error generando preview: {e}", exc_info=True)
        return {"ok": False, "error": f"Error generando preview: {str(e)[:200]}"}


# ════════════════════════════════════════════════════════════
# AGREGAR ESTE ENDPOINT EN caja.py (después del endpoint /cobrar)
# ════════════════════════════════════════════════════════════

# ════════════════════════════════════════════════════════════
# AGREGAR ESTOS 2 ENDPOINTS EN caja.py
# (después del endpoint /cobrar)
#
# Imports necesarios al inicio de caja.py:
#   from starlette.responses import StreamingResponse
#   import httpx
# ════════════════════════════════════════════════════════════


@router.get("/comprobante/{payment_id}", dependencies=[_T22_CONSULTA])
async def obtener_comprobante_pago(
    payment_id: int,
    db: Session = Depends(get_db),
):
    """
    Consulta el comprobante de un pago.
    Si pdf_url no existe localmente, consulta facturalo.pro y actualiza.
    Retorna proxy URL (no la URL directa de facturalo.pro).
    """
    payment = db.query(Payment).filter(Payment.id == payment_id).first()
    if not payment:
        raise HTTPException(404, detail="Pago no encontrado")

    comp = db.query(Comprobante).filter(
        Comprobante.payment_id == payment_id,
        Comprobante.tipo.in_(["01", "03"]),
    ).order_by(Comprobante.created_at.desc()).first()

    if not comp:
        raise HTTPException(404, detail="Comprobante no encontrado")

    # Si no tenemos datos de SUNAT, consultar facturalo.pro
    if (not comp.pdf_url or comp.status == "pending") and comp.facturalo_id:
        try:
            config = db.query(ConfiguracionFacturacion).filter(
                ConfiguracionFacturacion.organization_id == payment.organization_id,
                ConfiguracionFacturacion.activo == True,
            ).first()

            if config and config.facturalo_token:
                async with httpx.AsyncClient(timeout=10.0) as client:
                    r = await client.get(
                        f"{config.facturalo_url}/comprobantes/{comp.facturalo_id}",
                        headers={
                            "X-API-Key": config.facturalo_token,
                            "X-API-Secret": config.facturalo_secret,
                        },
                    )
                    if r.status_code == 200:
                        data = r.json()
                        comp_data = data.get("comprobante", data)
                        archivos = data.get("archivos", {})

                        if archivos.get("pdf_url") or comp_data.get("pdf_url"):
                            comp.pdf_url = archivos.get("pdf_url") or comp_data.get("pdf_url")
                        if archivos.get("xml_url"):
                            comp.xml_url = archivos["xml_url"]
                        if comp_data.get("hash_cpe") and not comp.sunat_hash:
                            comp.sunat_hash = comp_data["hash_cpe"]
                        if comp_data.get("estado") == "aceptado" and comp.status == "pending":
                            comp.status = "accepted"
                            comp.sunat_response_description = comp_data.get("mensaje_sunat")
                            comp.sunat_response_code = str(comp_data.get("codigo_sunat", "0"))

                        db.commit()
        except Exception as e:
            logger.warning(f"Error consultando facturalo.pro: {e}")

    # Retornar proxy URL en lugar de la URL directa de facturalo.pro
    proxy_pdf = f"/api/caja/comprobante/{payment_id}/pdf" if (comp.pdf_url or comp.facturalo_id) else None

    estado_label, estado_color = get_estado_display(comp)
    return {
        "payment_id": payment_id,
        "comprobante_id": comp.id,
        "tipo": comp.tipo,
        "numero_formato": get_numero_display(comp),
        "status": comp.status,
        "estado_label": estado_label,
        "estado_color": estado_color,
        "pdf_url": proxy_pdf,
        "sunat_hash": comp.sunat_hash,
        "sunat_response": comp.sunat_response_description,
    }


@router.get("/comprobante/{payment_id}/pdf", dependencies=[_T22_CONSULTA])
async def descargar_pdf_comprobante(
    payment_id: int,
    db: Session = Depends(get_db),
):
    """
    Proxy: descarga el PDF desde facturalo.pro con autenticación
    y lo retransmite al navegador del usuario.
    """
    payment = db.query(Payment).filter(Payment.id == payment_id).first()
    if not payment:
        raise HTTPException(404, detail="Pago no encontrado")

    comp = db.query(Comprobante).filter(
        Comprobante.payment_id == payment_id,
        Comprobante.tipo.in_(["01", "03"]),
    ).order_by(Comprobante.created_at.desc()).first()

    if not comp:
        raise HTTPException(404, detail="Comprobante no encontrado")

    if not comp.facturalo_id:
        raise HTTPException(404, detail="Comprobante sin ID en facturalo.pro")

    config = db.query(ConfiguracionFacturacion).filter(
        ConfiguracionFacturacion.organization_id == payment.organization_id,
        ConfiguracionFacturacion.activo == True,
    ).first()

    if not config or not config.facturalo_token:
        raise HTTPException(500, detail="Facturación no configurada")

    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            r = await client.get(
                f"{config.facturalo_url}/comprobantes/{comp.facturalo_id}/pdf",
                headers={
                    "X-API-Key": config.facturalo_token,
                    "X-API-Secret": config.facturalo_secret,
                },
            )

            if r.status_code != 200:
                raise HTTPException(502, detail=f"Error obteniendo PDF: {r.status_code}")

            content_type = r.headers.get("content-type", "application/pdf")
            numero_fmt = f"{comp.serie}-{str(comp.numero).zfill(8)}"

            return StreamingResponse(
                iter([r.content]),
                media_type=content_type,
                headers={
                    "Content-Disposition": f'inline; filename="{numero_fmt}.pdf"',
                },
            )

    except httpx.TimeoutException:
        raise HTTPException(504, detail="Timeout obteniendo PDF")
    except httpx.RequestError as e:
        raise HTTPException(502, detail=f"Error de conexión: {str(e)}")


@router.get("/comprobantes/{comprobante_id}/pdf", dependencies=[_T22_CONSULTA])
async def descargar_pdf_por_comprobante(
    comprobante_id: int,
    db: Session = Depends(get_db),
):
    """Proxy PDF por id de comprobante (soporta boleta, factura y notas de crédito/débito)."""
    comp = db.query(Comprobante).filter(Comprobante.id == comprobante_id).first()
    if not comp:
        raise HTTPException(404, detail="Comprobante no encontrado")
    if not comp.facturalo_id:
        raise HTTPException(404, detail="Comprobante sin ID en facturalo.pro")

    config = db.query(ConfiguracionFacturacion).filter(
        ConfiguracionFacturacion.organization_id == comp.organization_id,
        ConfiguracionFacturacion.activo == True,
    ).first()
    if not config or not config.facturalo_token:
        raise HTTPException(500, detail="Facturación no configurada")

    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            r = await client.get(
                f"{config.facturalo_url}/comprobantes/{comp.facturalo_id}/pdf",
                headers={
                    "X-API-Key": config.facturalo_token,
                    "X-API-Secret": config.facturalo_secret,
                },
            )
            if r.status_code != 200:
                raise HTTPException(502, detail=f"Error obteniendo PDF: {r.status_code}")

            content_type = r.headers.get("content-type", "application/pdf")
            numero_fmt = f"{comp.serie}-{str(comp.numero).zfill(8)}"
            return StreamingResponse(
                iter([r.content]),
                media_type=content_type,
                headers={
                    "Content-Disposition": f'inline; filename="{numero_fmt}.pdf"',
                },
            )
    except httpx.TimeoutException:
        raise HTTPException(504, detail="Timeout obteniendo PDF")
    except httpx.RequestError as e:
        raise HTTPException(502, detail=f"Error de conexión: {str(e)}")


# ============================================================
# RESUMEN Y ÚLTIMOS COBROS
# ============================================================

@router.get("/resumen-dia", dependencies=[_T22_CONSULTA])
async def resumen_del_dia(db: Session = Depends(get_db)):
    """Resumen de cobros del día para la pantalla de caja."""
    ahora = datetime.now(PERU_TZ)
    inicio_dia = _inicio_dia_peru_utc()

    pagos_dia = db.query(Payment).filter(
        Payment.status.in_(["approved", "anulado"]),
        Payment.created_at >= inicio_dia,
        Payment.notes.like("[CAJA]%"),
    ).all()

    total = sum(float(p.amount or 0) for p in pagos_dia)
    cantidad = len(pagos_dia)

    por_metodo = {}
    for p in pagos_dia:
        metodo = p.payment_method or "efectivo"
        if metodo not in por_metodo:
            por_metodo[metodo] = {"cantidad": 0, "total": 0}
        por_metodo[metodo]["cantidad"] += 1
        por_metodo[metodo]["total"] += float(p.amount or 0)

    return {
        "fecha": ahora.strftime("%d/%m/%Y"),
        "total_cobrado": total,
        "cantidad_operaciones": cantidad,
        "por_metodo": por_metodo,
        "hora_actual": ahora.strftime("%H:%M"),
    }


@router.get("/ultimos-cobros", dependencies=[_T22_CONSULTA])
async def ultimos_cobros(
    limit: int = Query(10, ge=1, le=50),
    db: Session = Depends(get_db),
):
    """Últimos cobros realizados en caja (para el historial)"""
    ahora = datetime.now(PERU_TZ)
    inicio_dia = _inicio_dia_peru_utc()

    pagos = db.query(Payment).filter(
        Payment.notes.like("[CAJA]%"),
        Payment.created_at >= inicio_dia,
    ).order_by(Payment.created_at.desc()).limit(limit).all()

    from app.utils.notas_pago import descripcion_legible as _dl2, mapa_deudas_para_notas as _mn2
    _mapa2 = _mn2(db, [p.notes for p in pagos])
    resultado = []
    for p in pagos:
        col = None
        if p.colegiado_id:
            col = db.query(Colegiado).filter(Colegiado.id == p.colegiado_id).first()

        resultado.append({
            "id": p.id,
            "hora": a_lima(p.created_at, "%H:%M") or "",
            "colegiado": col.apellidos_nombres if col else "Público general",
            "matricula": col.codigo_matricula if col else None,
            "concepto": _dl2(p.notes, _mapa2),
            "monto": float(p.amount or 0),
            "metodo": p.payment_method or "efectivo",
            "referencia": p.operation_code,
            "status": p.status,
        })

    return resultado


# ============================================================
# SESIÓN DE CAJA
# ============================================================

class AbrirCajaRequest(BaseModel):
    monto_apertura: float = 0
    centro_costo_id: int = 1

class CerrarCajaRequest(BaseModel):
    monto_cierre: float
    observaciones: Optional[str] = None


@router.post("/abrir-caja", dependencies=[_T24_CAJA])
async def abrir_caja(
    datos: AbrirCajaRequest,
    db: Session = Depends(get_db),
    member: Member = Depends(get_current_member),
):
    """Abre una sesión de caja. Solo 1 por centro de costo."""
    from app.models import SesionCaja

    ahora = datetime.now(PERU_TZ)

    caja_abierta = db.query(SesionCaja).filter(
        SesionCaja.centro_costo_id == datos.centro_costo_id,
        SesionCaja.estado == "abierta",
    ).first()

    if caja_abierta:
        cajero = db.query(UsuarioAdmin).filter(
            UsuarioAdmin.id == caja_abierta.usuario_admin_id
        ).first()
        raise HTTPException(400, detail={
            "error": f"Ya hay una caja abierta por {cajero.nombre_completo if cajero else 'otro usuario'}",
            "sesion_id": caja_abierta.id,
        })

    centro = db.query(CentroCosto).filter(CentroCosto.id == datos.centro_costo_id).first()
    if not centro:
        raise HTTPException(404, detail="Centro de costo no encontrado")

    org = db.query(Organization).first()

    # Atribuir la caja al UsuarioAdmin del usuario LOGUEADO (por user_id), NO al primero.
    usuario_admin = db.query(UsuarioAdmin).filter(
        UsuarioAdmin.organization_id == org.id,
        UsuarioAdmin.user_id == member.user_id,
        UsuarioAdmin.activo == True,
    ).first()
    if not usuario_admin:
        raise HTTPException(400, detail=(
            "Tu usuario no está registrado como cajero en el sistema de caja. "
            "Pide a un administrador que te dé de alta antes de abrir caja."))

    sesion = SesionCaja(
        organization_id=org.id,
        centro_costo_id=datos.centro_costo_id,
        usuario_admin_id=usuario_admin.id,
        fecha=ahora,
        estado="abierta",
        monto_apertura=Decimal(str(datos.monto_apertura)),
        hora_apertura=ahora,
    )

    db.add(sesion)
    db.commit()
    db.refresh(sesion)

    # Hook doble-cierre de aportes: al abrir caja (respaldo del cron del 1er día),
    # congela la foto PROVISIONAL del mes que terminó si aún no se hizo. Idempotente,
    # en sesión propia y silencioso: jamás afecta la apertura de caja.
    try:
        from app.database import SessionLocal as _SL
        from app.services.aportes_junta_service import cerrar_provisional_vencidos
        _db2 = _SL()
        try:
            cerrar_provisional_vencidos(_db2, organizacion_id=org.id)
        finally:
            _db2.close()
    except Exception:
        pass

    return {
        "success": True,
        "mensaje": f"Caja abierta en {centro.nombre} con S/ {datos.monto_apertura:.2f}",
        "sesion_id": sesion.id,
    }


_METODOS_EFECTIVO = {"efectivo", "cash", "en efectivo"}


def _pago_es_mixto(db: Session, payment_id: int) -> bool:
    """True si el pago tiene desglose de medios (payment_splits) → pago mixto."""
    return db.query(PaymentSplit.id).filter(
        PaymentSplit.payment_id == payment_id
    ).first() is not None


def _calcular_totales_sesion(db: Session, organization_id: int, hora_apertura):
    """
    Suma SOLO payments que tienen boleta o factura aceptada por SUNAT desde
    la apertura de esta sesión. Parte de comprobantes y hace JOIN a payments
    para garantizar que no entran pagos huérfanos (sin comprobante emitido).
    """
    subq = (
        db.query(Comprobante.payment_id)
        .join(Payment, Payment.id == Comprobante.payment_id)
        .filter(
            Comprobante.organization_id == organization_id,
            Comprobante.tipo.in_(["01", "03"]),
            Comprobante.status.in_(["accepted", "anulado"]),  # bruto: incluye anuladas (se restan aparte con las NC)
            Comprobante.payment_id.isnot(None),
            Comprobante.created_at >= hora_apertura,
            # Fase 0 — solo lo que ENTRÓ por caja física (o contingencia). Excluye
            # portal (bug B800) y externos (fecha pasada). El origen es el mecanismo;
            # el cinturón payment_method<>'openpay' es la red si un openpay quedara sin etiquetar.
            func.coalesce(Payment.origen, "caja_fisica").in_(["caja_fisica", "contingencia"]),
            func.lower(func.coalesce(Payment.payment_method, "")) != "openpay",
        )
        .subquery()
    )

    # Pago mixto: (a) pagos SIN splits → por payment_method (histórico + simple);
    # (b) pagos MIXTOS → por método del desglose (payment_splits). Así 170 va a
    # efectivo y 430 a digital en vez de todo a un solo lado.
    res_simple = (
        db.query(
            func.lower(Payment.payment_method).label("metodo"),
            func.sum(Payment.amount).label("total"),
        )
        .filter(Payment.id.in_(subq))
        .filter(~exists().where(PaymentSplit.payment_id == Payment.id))
        .group_by(func.lower(Payment.payment_method))
        .all()
    )
    res_split = (
        db.query(
            func.lower(PaymentSplit.metodo).label("metodo"),
            func.sum(PaymentSplit.monto).label("total"),
        )
        .filter(PaymentSplit.payment_id.in_(subq))
        .group_by(func.lower(PaymentSplit.metodo))
        .all()
    )
    por_metodo = {}
    for r in list(res_simple) + list(res_split):
        k = (r.metodo or "").strip()
        por_metodo[k] = por_metodo.get(k, 0.0) + float(r.total or 0)

    cobros_efectivo = sum(v for k, v in por_metodo.items() if k in _METODOS_EFECTIVO)
    cobros_digital = sum(v for k, v in por_metodo.items() if k not in _METODOS_EFECTIVO)
    # cantidad = nº de OPERACIONES (pagos), no de splits.
    cantidad = db.query(func.count(Payment.id)).filter(Payment.id.in_(subq)).scalar() or 0

    return cobros_efectivo, cobros_digital, cantidad


def _calcular_anulaciones_sesion(db: Session, organization_id: int, hora_apertura, hasta=None):
    """Anulaciones (NC tipo 07) atribuidas a la sesión por NC.created_at, clasificadas
    efectivo/digital según el método de la boleta ORIGINAL (nc.payment_id = pago original).
    Resuelve mismo-día y diferido sin marca manual. hasta=None → en vivo (sesión abierta);
    hasta=hora_cierre → congela al cerrar. Retorna (anul_efectivo, anul_digital)."""
    base_filters = [
        Comprobante.organization_id == organization_id,
        Comprobante.tipo == "07",
        Comprobante.created_at >= hora_apertura,
    ]
    if hasta is not None:
        base_filters.append(Comprobante.created_at <= hasta)

    # (a) NC de pagos SIN splits → por payment_method del pago original (como hoy).
    filas_simple = (
        db.query(
            func.lower(Payment.payment_method).label("metodo"),
            func.coalesce(func.sum(Comprobante.total), 0).label("total"),
        )
        .join(Payment, Payment.id == Comprobante.payment_id)
        .filter(*base_filters)
        .filter(~exists().where(PaymentSplit.payment_id == Payment.id))
        .group_by(func.lower(Payment.payment_method))
        .all()
    )
    # (b) NC de pagos MIXTOS → por método del desglose original. Como la NC parcial
    # sobre mixto está prohibida (v1), la reversa es total = suma de los splits.
    filas_split = (
        db.query(
            func.lower(PaymentSplit.metodo).label("metodo"),
            func.coalesce(func.sum(PaymentSplit.monto), 0).label("total"),
        )
        .join(Comprobante, Comprobante.payment_id == PaymentSplit.payment_id)
        .filter(*base_filters)
        .group_by(func.lower(PaymentSplit.metodo))
        .all()
    )
    por_metodo = {}
    for r in list(filas_simple) + list(filas_split):
        k = (r.metodo or "").strip()
        por_metodo[k] = por_metodo.get(k, 0.0) + float(r.total or 0)
    anul_ef = sum(v for k, v in por_metodo.items() if k in _METODOS_EFECTIVO)
    anul_dig = sum(v for k, v in por_metodo.items() if k not in _METODOS_EFECTIVO)
    return anul_ef, anul_dig


@router.get("/export-comprobantes-dia")
async def export_comprobantes_dia(
    centro_costo_id: int = Query(1),
    db: Session = Depends(get_db),
    member: Member = Depends(get_current_member),
):
    """Export a Excel de los comprobantes de la sesión de caja actual (una fila
    por concepto). Si no hay sesión abierta, usa el inicio del día. Incluye
    01/03/07/08; las NC (07) van con IMPORTE negativo. Solo lectura."""
    if member.role not in ("cajero", "secretaria", "tesorero", "admin", "sote", "decano"):
        raise HTTPException(403, "Acceso restringido")

    from app.models import SesionCaja
    sesion = db.query(SesionCaja).filter(
        SesionCaja.centro_costo_id == centro_costo_id,
        SesionCaja.estado == "abierta",
    ).first()
    desde = sesion.hora_apertura if (sesion and sesion.hora_apertura) else _inicio_dia_peru_utc()

    from app.services.export_comprobantes_dia import generar_export_comprobantes
    from fastapi.responses import Response
    xls = generar_export_comprobantes(db, member.organization_id, desde)
    fname = f"comprobantes_dia_{datetime.now(PERU_TZ).strftime('%Y%m%d_%H%M')}.xlsx"
    return Response(
        content=xls,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )


@router.get("/sesion-actual", dependencies=[_T22_CONSULTA])
async def sesion_actual(
    centro_costo_id: int = Query(1),
    db: Session = Depends(get_db),
):
    """Retorna la sesión de caja abierta del centro de costo."""
    from app.models import SesionCaja, EgresoCaja

    sesion = db.query(SesionCaja).filter(
        SesionCaja.centro_costo_id == centro_costo_id,
        SesionCaja.estado == "abierta",
    ).first()

    if not sesion:
        return {"sesion": None, "caja_abierta": False}

    total_efectivo, total_digital, cantidad = _calcular_totales_sesion(
        db, sesion.organization_id, sesion.hora_apertura
    )

    total_egresos = float(
        db.query(func.coalesce(func.sum(EgresoCaja.monto), 0)).filter(
            EgresoCaja.sesion_caja_id == sesion.id
        ).scalar() or 0
    )

    monto_apertura = float(sesion.monto_apertura or 0)
    anul_ef, anul_dig = _calcular_anulaciones_sesion(db, sesion.organization_id, sesion.hora_apertura)
    total_esperado = monto_apertura + (total_efectivo - anul_ef) - total_egresos

    cajero = db.query(UsuarioAdmin).filter(UsuarioAdmin.id == sesion.usuario_admin_id).first()
    centro = db.query(CentroCosto).filter(CentroCosto.id == sesion.centro_costo_id).first()

    return {
        "caja_abierta": True,
        "sesion": {
            "id": sesion.id,
            "estado": sesion.estado,
            "cajero": cajero.nombre_completo if cajero else "?",
            "centro_costo": centro.nombre if centro else "?",
            "fecha": sesion.fecha.astimezone(PERU_TZ).strftime("%d/%m/%Y") if sesion.fecha else "",
            "hora_apertura": sesion.hora_apertura.astimezone(PERU_TZ).strftime("%H:%M") if sesion.hora_apertura else "",
            "monto_apertura": monto_apertura,
            "total_cobros_efectivo": total_efectivo,
            "total_cobros_digital": total_digital,
            "total_anulaciones_efectivo": anul_ef,
            "total_anulaciones_digital": anul_dig,
            "total_egresos": total_egresos,
            "cantidad_operaciones": cantidad,
            "total_esperado": total_esperado,
            "total_general": total_efectivo + total_digital,
        }
    }


@router.post("/cerrar-caja/{sesion_id}", dependencies=[_T24_CAJA])
async def cerrar_caja(
    sesion_id: int,
    datos: CerrarCajaRequest,
    db: Session = Depends(get_db),
    member: Member = Depends(get_current_member),
):
    """Cierra una sesión de caja. El cajero declara cuánto tiene."""
    from app.models import SesionCaja, EgresoCaja

    ahora = datetime.now(PERU_TZ)

    sesion = db.query(SesionCaja).filter(
        SesionCaja.id == sesion_id,
        SesionCaja.estado == "abierta",
    ).first()

    if not sesion:
        raise HTTPException(404, detail="Sesión no encontrada o ya cerrada")

    total_efectivo, total_digital, cantidad = _calcular_totales_sesion(
        db, sesion.organization_id, sesion.hora_apertura
    )

    total_egresos = float(
        db.query(func.coalesce(func.sum(EgresoCaja.monto), 0)).filter(
            EgresoCaja.sesion_caja_id == sesion.id
        ).scalar() or 0
    )

    monto_apertura = float(sesion.monto_apertura or 0)
    anul_ef, anul_dig = _calcular_anulaciones_sesion(
        db, sesion.organization_id, sesion.hora_apertura, hasta=ahora
    )
    total_esperado = monto_apertura + (total_efectivo - anul_ef) - total_egresos
    diferencia = datos.monto_cierre - total_esperado

    sesion.estado = "cerrada"
    sesion.total_cobros_efectivo = Decimal(str(total_efectivo))
    sesion.total_cobros_digital = Decimal(str(total_digital))
    sesion.total_anulaciones_efectivo = Decimal(str(anul_ef))
    sesion.total_anulaciones_digital = Decimal(str(anul_dig))
    sesion.total_egresos = Decimal(str(total_egresos))
    sesion.cantidad_operaciones = cantidad
    sesion.total_esperado = Decimal(str(total_esperado))
    sesion.monto_cierre = Decimal(str(datos.monto_cierre))
    sesion.diferencia = Decimal(str(diferencia))
    sesion.hora_cierre = ahora
    sesion.observaciones_cierre = datos.observaciones

    # Registrar quién CIERRA (si tiene UsuarioAdmin; cerrado_por_id es nullable → no bloquea).
    ua_cierre = db.query(UsuarioAdmin).filter(
        UsuarioAdmin.organization_id == sesion.organization_id,
        UsuarioAdmin.user_id == member.user_id,
        UsuarioAdmin.activo == True,
    ).first()
    if ua_cierre:
        sesion.cerrado_por_id = ua_cierre.id

    alerta = ""
    if abs(diferencia) > 50:
        if not datos.observaciones:
            raise HTTPException(400,
                detail="Diferencia mayor a S/ 50.00 — se requiere observación obligatoria")
        alerta = f" ⚠ Diferencia: S/ {diferencia:+.2f}"

    db.commit()

    return {
        "success": True,
        "mensaje": f"Caja cerrada.{alerta}",
        "resumen": {
            "monto_apertura": monto_apertura,
            "total_cobros_efectivo": total_efectivo,
            "total_cobros_digital": total_digital,
            "total_anulaciones_efectivo": anul_ef,
            "total_anulaciones_digital": anul_dig,
            "total_egresos": total_egresos,
            "cantidad_operaciones": cantidad,
            "total_esperado": total_esperado,
            "monto_cierre": datos.monto_cierre,
            "diferencia": diferencia,
        }
    }


@router.get("/cierre-caja/{sesion_id}/pdf", dependencies=[_T22_CONSULTA])
async def pdf_cierre_caja(sesion_id: int, db: Session = Depends(get_db)):
    """Genera y descarga el PDF de cierre de caja."""
    from app.models import SesionCaja, EgresoCaja, Organization, CentroCosto, UsuarioAdmin
    from app.services.pdf_cierre_caja import generar_pdf_cierre

    sesion = db.query(SesionCaja).filter(SesionCaja.id == sesion_id).first()
    if not sesion:
        raise HTTPException(404, detail="Sesión no encontrada")

    if sesion.estado == "abierta":
        raise HTTPException(400, detail="La sesión aún está abierta. Cierre la caja primero.")

    # Datos de contexto
    org = db.query(Organization).filter(Organization.id == sesion.organization_id).first()
    org_nombre = org.name if org else "Organización"

    centro = db.query(CentroCosto).filter(CentroCosto.id == sesion.centro_costo_id).first()
    sede_nombre = centro.nombre if centro else "Sede Principal"

    cajero = db.query(UsuarioAdmin).filter(UsuarioAdmin.id == sesion.usuario_admin_id).first()
    cajero_nombre = cajero.nombre_completo if cajero else "Cajero"

    # Pagos de la sesión (fix timezone: usar hora_apertura y hora_cierre)
    pagos = db.query(Payment).filter(
        Payment.status.in_(["approved", "anulado"]),
        Payment.notes.like("[CAJA]%"),
        Payment.created_at >= sesion.hora_apertura,
    ).order_by(Payment.created_at.asc()).all()

    # Si la sesión está cerrada, filtrar hasta hora de cierre
    if sesion.hora_cierre:
        pagos = [p for p in pagos if p.created_at <= sesion.hora_cierre]

    # Egresos
    egresos = db.query(EgresoCaja).filter(
        EgresoCaja.sesion_caja_id == sesion.id
    ).order_by(EgresoCaja.created_at.asc()).all()

    # Comprobantes emitidos para estos pagos
    payment_ids = [p.id for p in pagos]
    comprobantes = []
    if payment_ids:
        comprobantes = db.query(Comprobante).filter(
            Comprobante.payment_id.in_(payment_ids),
        ).order_by(Comprobante.created_at.asc()).all()

    # Pago mixto: desglose por pago para que el PDF descomponga los medios (efectivo,
    # tarjeta, ...) en vez de una fila "MIXTO". Dict {payment_id: [(metodo, monto), ...]}.
    splits_por_pago = {}
    if payment_ids:
        for ps in db.query(PaymentSplit).filter(
            PaymentSplit.payment_id.in_(payment_ids)
        ).all():
            splits_por_pago.setdefault(ps.payment_id, []).append(
                (ps.metodo, float(ps.monto or 0))
            )

    # Generar PDF
    pdf_bytes = generar_pdf_cierre(
        sesion=sesion,
        org_nombre=org_nombre,
        sede_nombre=sede_nombre,
        cajero_nombre=cajero_nombre,
        pagos=pagos,
        egresos=egresos,
        comprobantes=comprobantes,
        splits_por_pago=splits_por_pago,
    )

    # Nombre del archivo
    fecha_str = "sin-fecha"
    if sesion.hora_apertura:
        from datetime import timezone as tz, timedelta as td
        TZ_PERU = tz(td(hours=-5))
        h = sesion.hora_apertura
        if h.tzinfo is None:
            h = h.replace(tzinfo=tz.utc)
        fecha_str = h.astimezone(TZ_PERU).strftime("%Y%m%d")

    filename = f"cierre_caja_{sesion.id}_{fecha_str}.pdf"

    return StreamingResponse(
        io.BytesIO(pdf_bytes),
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'inline; filename="{filename}"',
            "Content-Length": str(len(pdf_bytes)),
        },
    )


# ══════════════════════════════════════════════════════════
# ENDPOINT PARA LISTAR SESIONES CERRADAS (para historial)
# ══════════════════════════════════════════════════════════

@router.get("/sesiones-caja", dependencies=[_T22_CONSULTA])
async def listar_sesiones(
    estado: Optional[str] = "cerrada",
    limit: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
):
    """Lista sesiones de caja para acceder a reportes de cierre."""
    from app.models import SesionCaja, UsuarioAdmin, CentroCosto

    query = db.query(SesionCaja).filter(SesionCaja.organization_id == 1)

    if estado:
        query = query.filter(SesionCaja.estado == estado)

    sesiones = query.order_by(SesionCaja.fecha.desc()).limit(limit).all()

    resultado = []
    for s in sesiones:
        cajero = db.query(UsuarioAdmin).filter(UsuarioAdmin.id == s.usuario_admin_id).first()
        centro = db.query(CentroCosto).filter(CentroCosto.id == s.centro_costo_id).first()

        from datetime import timezone as tz, timedelta as td
        TZ_PERU = tz(td(hours=-5))

        def _fmt(dt):
            if not dt:
                return None
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=tz.utc)
            return dt.astimezone(TZ_PERU).strftime("%d/%m/%Y %H:%M")

        resultado.append({
            "id": s.id,
            "fecha": _fmt(s.fecha),
            "estado": s.estado,
            "cajero": cajero.nombre_completo if cajero else "-",
            "sede": centro.nombre if centro else "-",
            "hora_apertura": _fmt(s.hora_apertura),
            "hora_cierre": _fmt(s.hora_cierre),
            "total_cobros": float((s.total_cobros_efectivo or 0) + (s.total_cobros_digital or 0)),
            "total_egresos": float(s.total_egresos or 0),
            "diferencia": float(s.diferencia or 0),
            "cantidad_operaciones": s.cantidad_operaciones or 0,
        })

    return {"sesiones": resultado}

# ============================================================
# EGRESOS
# ============================================================

@router.post("/egreso", dependencies=[_T24_EGRESO])
async def registrar_egreso(
    datos: EgresoRequest,
    centro_costo_id: int = Query(1),
    db: Session = Depends(get_db),
    member = Depends(get_current_member),
):
    """Registra un egreso de caja. Estado inicial: pendiente."""
    from app.models import SesionCaja, EgresoCaja

    sesion = db.query(SesionCaja).filter(
        SesionCaja.centro_costo_id == centro_costo_id,
        SesionCaja.estado == "abierta",
    ).first()

    if not sesion:
        raise HTTPException(400, detail="No hay caja abierta")
    if datos.monto <= 0:
        raise HTTPException(400, detail="Monto debe ser mayor a 0")
    if not datos.responsable or not datos.responsable.strip():
        raise HTTPException(400, detail="Debe indicar el responsable")
    if not datos.concepto or not datos.concepto.strip():
        raise HTTPException(400, detail="Debe indicar el concepto/motivo")
    
    # ── Control de límites ──
    from app.services.limites_operacion import verificar_limite
    limite = verificar_limite(
        db=db,
        org_id=sesion.organization_id,
        operacion='registrar_egreso',
        monto=datos.monto,
        rol=member.role,
    )
    if not limite.permitido:
        raise HTTPException(status_code=403, detail={
            "requiere_aprobacion": True,
            "mensaje": limite.mensaje,
            "aprobador": limite.aprobador,
        })

    org = db.query(Organization).first()

    egreso = EgresoCaja(
        sesion_caja_id=sesion.id,
        organization_id=org.id,
        monto=Decimal(str(datos.monto)),
        concepto=datos.concepto.strip(),
        detalle=datos.detalle,
        tipo=datos.tipo,
        responsable=datos.responsable.strip(),
        estado="pendiente",
    )

    db.add(egreso)
    db.commit()
    db.refresh(egreso)

    return {
        "success": True,
        "mensaje": f"Egreso registrado: S/ {datos.monto:.2f} — {datos.concepto} → {datos.responsable}",
        "egreso_id": egreso.id,
    }


@router.get("/egresos/{sesion_id}", dependencies=[_T22_CONSULTA])
async def listar_egresos(sesion_id: int, db: Session = Depends(get_db)):
    """Lista egresos de una sesión"""
    from app.models import EgresoCaja

    egresos = db.query(EgresoCaja).filter(
        EgresoCaja.sesion_caja_id == sesion_id
    ).order_by(EgresoCaja.created_at.desc()).all()

    return [{
        "id": e.id,
        "monto": float(e.monto),
        "monto_factura": float(e.monto_factura) if e.monto_factura is not None else None,
        "monto_devuelto": float(e.monto_devuelto or 0),
        "concepto": e.concepto,
        "detalle": e.detalle,
        "responsable": e.responsable or "",
        "tipo": e.tipo,
        "estado": e.estado or "pendiente",
        "numero_documento": e.numero_documento,
        "hora": e.created_at.astimezone(PERU_TZ).strftime("%H:%M") if e.created_at else "",
    } for e in egresos]


@router.get("/historial-sesiones", dependencies=[_T22_CONSULTA])
async def historial_sesiones(
    centro_costo_id: Optional[int] = None,
    limit: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
):
    """Historial de sesiones de caja."""
    from app.models import SesionCaja

    query = db.query(SesionCaja)
    if centro_costo_id:
        query = query.filter(SesionCaja.centro_costo_id == centro_costo_id)

    sesiones = query.order_by(SesionCaja.fecha.desc()).limit(limit).all()

    resultado = []
    for s in sesiones:
        cajero = db.query(UsuarioAdmin).filter(UsuarioAdmin.id == s.usuario_admin_id).first()
        centro = db.query(CentroCosto).filter(CentroCosto.id == s.centro_costo_id).first()

        resultado.append({
            "id": s.id,
            "fecha": s.fecha.strftime("%d/%m/%Y") if s.fecha else "",
            "centro_costo": centro.nombre if centro else "?",
            "cajero": cajero.nombre_completo if cajero else "?",
            "estado": s.estado,
            "monto_apertura": float(s.monto_apertura or 0),
            "total_cobros": float(s.total_cobros_efectivo or 0) + float(s.total_cobros_digital or 0),
            "total_egresos": float(s.total_egresos or 0),
            "total_esperado": float(s.total_esperado or 0),
            "monto_cierre": float(s.monto_cierre) if s.monto_cierre is not None else None,
            "diferencia": float(s.diferencia) if s.diferencia is not None else None,
            "cantidad_operaciones": s.cantidad_operaciones or 0,
            "hora_apertura": a_lima(s.hora_apertura, "%H:%M") or "",
            "hora_cierre": a_lima(s.hora_cierre, "%H:%M") or "",
        })

    return resultado


@router.post("/egreso/{egreso_id}/liquidar")
async def liquidar_egreso(
    egreso_id: int,
    datos: LiquidarEgresoRequest,
    db: Session = Depends(get_db),
    member: Member = Depends(get_current_member),
):
    """Liquida un egreso: factura recibida + vuelto."""
    # Seguridad: misma lista de roles que /cobrar.
    if member.role not in ("cajero", "admin", "sote"):
        raise HTTPException(403, detail="Acceso restringido: tu rol no puede liquidar egresos")

    from app.models import EgresoCaja

    ahora = datetime.now(PERU_TZ)

    egreso = db.query(EgresoCaja).filter(
        EgresoCaja.id == egreso_id,
        EgresoCaja.estado == "pendiente",
    ).first()

    if not egreso:
        raise HTTPException(404, detail="Egreso no encontrado o ya liquidado")

    monto_entregado = float(egreso.monto)

    if datos.monto_factura < 0:
        raise HTTPException(400, detail="Monto de factura inválido")
    if datos.monto_factura > monto_entregado:
        raise HTTPException(400,
            detail=f"Factura (S/ {datos.monto_factura:.2f}) mayor al monto entregado (S/ {monto_entregado:.2f})")

    monto_devuelto = monto_entregado - datos.monto_factura

    egreso.monto_factura = Decimal(str(datos.monto_factura))
    egreso.monto_devuelto = Decimal(str(monto_devuelto))
    egreso.estado = "liquidado"
    egreso.liquidado_at = ahora
    egreso.numero_documento = datos.numero_documento
    if datos.observaciones:
        egreso.detalle = (egreso.detalle or "") + f"\n[Liquidación] {datos.observaciones}"

    db.commit()

    msg = f"Egreso liquidado. Factura: S/ {datos.monto_factura:.2f}"
    if monto_devuelto > 0:
        msg += f" — Vuelto: S/ {monto_devuelto:.2f} regresa a caja"

    return {
        "success": True,
        "mensaje": msg,
        "monto_factura": datos.monto_factura,
        "monto_devuelto": monto_devuelto,
    }


@router.get("/egresos-actual", dependencies=[_T22_CONSULTA])
async def egresos_sesion_actual(
    centro_costo_id: int = Query(1),
    db: Session = Depends(get_db),
):
    """Egresos de la sesión de caja actual (abierta)"""
    from app.models import SesionCaja, EgresoCaja

    sesion = db.query(SesionCaja).filter(
        SesionCaja.centro_costo_id == centro_costo_id,
        SesionCaja.estado == "abierta",
    ).first()

    if not sesion:
        return {"egresos": [], "totales": {"entregado": 0, "facturado": 0, "devuelto": 0, "pendientes": 0}}

    egresos = db.query(EgresoCaja).filter(
        EgresoCaja.sesion_caja_id == sesion.id
    ).order_by(EgresoCaja.created_at.desc()).all()

    total_entregado = sum(float(e.monto or 0) for e in egresos)
    total_facturado = sum(float(e.monto_factura or 0) for e in egresos if e.estado == "liquidado")
    total_devuelto = sum(float(e.monto_devuelto or 0) for e in egresos if e.estado == "liquidado")
    pendientes = sum(1 for e in egresos if e.estado == "pendiente")

    return {
        "sesion_id": sesion.id,
        "egresos": [{
            "id": e.id,
            "monto": float(e.monto),
            "monto_factura": float(e.monto_factura) if e.monto_factura is not None else None,
            "monto_devuelto": float(e.monto_devuelto or 0),
            "concepto": e.concepto,
            "responsable": e.responsable or "",
            "tipo": e.tipo,
            "estado": e.estado or "pendiente",
            "numero_documento": e.numero_documento,
            "hora": e.created_at.astimezone(PERU_TZ).strftime("%H:%M") if e.created_at else "",
        } for e in egresos],
        "totales": {
            "entregado": total_entregado,
            "facturado": total_facturado,
            "devuelto": total_devuelto,
            "neto": total_entregado - total_devuelto,
            "pendientes": pendientes,
        }
    }


# ============================================================
# COMPROBANTES Y ANULACIÓN
# ============================================================


def _descripcion_legible(notes, debts_por_id=None):
    """Descripción legible (marcadores ocultos, resumen). Fuente única:
    app.utils.notas_pago.descripcion_legible. Con debts_por_id resume por concepto+rango."""
    from app.utils.notas_pago import descripcion_legible as _dl
    return _dl(notes, debts_por_id)


def _pagos_con_anulacion_pendiente(db: Session, payment_ids) -> set:
    """Tanda 13 (aditivo, solo lectura): ids de pago con una solicitud de anulación PENDIENTE.
    La pantalla muestra «Anulación solicitada» y deshabilita «Anular» mientras siga pendiente;
    si el Administrador la rechaza, deja de estar pendiente y el botón vuelve a habilitarse."""
    ids = [int(x) for x in payment_ids if x]
    if not ids:
        return set()
    try:
        from app.models import SolicitudAnulacion
        return {r[0] for r in db.query(SolicitudAnulacion.payment_id).filter(
            SolicitudAnulacion.payment_id.in_(ids), SolicitudAnulacion.estado == "pendiente").all()}
    except Exception:
        return set()


@router.get("/historial-cobros", dependencies=[_T22_CONSULTA])
async def historial_cobros(
    fecha: str,
    metodo_pago: Optional[str] = None,
    db: Session = Depends(get_db),
):
    """Historial de cobros de caja por fecha."""
    try:
        dia = datetime.strptime(fecha, "%Y-%m-%d")
    except ValueError:
        raise HTTPException(400, detail="Formato de fecha inválido. Use YYYY-MM-DD")

    # Medianoche Perú (00:00 UTC-5) = 05:00 UTC
    # Railway guarda created_at/reviewed_at en UTC
    dia_inicio = dia.replace(hour=5, minute=0, second=0, microsecond=0)
    dia_fin = dia_inicio + timedelta(days=1)

    query = db.query(Payment).filter(
        Payment.status.in_(["approved", "anulado"]),
        Payment.reviewed_at >= dia_inicio,
        Payment.reviewed_at < dia_fin,
        Payment.notes.ilike("%[CAJA]%"),
    )

    if metodo_pago:
        query = query.filter(Payment.payment_method == metodo_pago)

    cobros = query.order_by(Payment.reviewed_at.desc()).limit(200).all()

    from app.utils.notas_pago import descripcion_legible as _desc_legible, mapa_deudas_para_notas as _mapa_notas
    _mapa = _mapa_notas(db, [p.notes for p in cobros])
    _pend_anul = _pagos_con_anulacion_pendiente(db, [p.id for p in cobros])   # tanda 13

    operaciones = []
    for p in cobros:
        numero_comprobante = None
        try:
            comp = db.query(Comprobante).filter(
                Comprobante.payment_id == p.id,
                Comprobante.tipo.in_(["01", "03"]),
            ).order_by(Comprobante.created_at.desc()).first()
            if comp:
                numero_comprobante = f"{comp.serie}-{str(comp.numero).zfill(8)}"
        except Exception:
            pass

        # Convertir hora a Perú para mostrar
        hora_peru = p.reviewed_at.replace(tzinfo=timezone.utc).astimezone(PERU_TZ) if p.reviewed_at else None

        operaciones.append({
            "id": p.id,
            "amount": float(p.amount or 0),
            "metodo_pago": p.payment_method,
            "descripcion_legible": _desc_legible(p.notes, _mapa),
            "reviewed_at": hora_peru.isoformat() if hora_peru else None,
            "numero_comprobante": numero_comprobante,
            "status": p.status,
            "anulacion_pendiente": p.id in _pend_anul,   # tanda 13 (aditivo)
        })

    return {"operaciones": operaciones}


# ══════════════════════════════════════════════════════════
# REEMPLAZAR en caja.py — el endpoint anular_cobro completo
# ══════════════════════════════════════════════════════════

@router.post("/anular-cobro")
async def anular_cobro(
    request: Request,
    db: Session = Depends(get_db),
    member = Depends(get_current_member),
):
    """
    Anula un cobro:
    1. Emite Nota de Crédito ante SUNAT (si hay comprobante)
    2. Marca payment como anulado
    3. Revierte deudas a pendiente
    4. Revierte stock si aplica
    """
    data = await request.json()
    payment_id = data.get("payment_id")
    motivo_codigo = data.get("motivo_codigo", "01")
    motivo_texto = data.get("motivo_texto", "Anulación de la operación")
    monto = data.get("monto")  # None = total, float = parcial
    observaciones = data.get("observaciones", "")

    # ── Validaciones ──
    payment = db.query(Payment).filter(Payment.id == payment_id).first()
    if not payment:
        raise HTTPException(404, detail="Pago no encontrado")
    if payment.status == "anulado":
        raise HTTPException(400, detail="Este cobro ya fue anulado")

    monto_anular = float(monto) if monto is not None else float(payment.amount)
    es_parcial = abs(monto_anular - float(payment.amount)) > 0.01

    # Pago mixto: la anulación parcial aún no está soportada (v1). Solo total.
    if es_parcial and _pago_es_mixto(db, payment.id):
        raise HTTPException(400, detail="La anulación parcial de pagos con varios medios "
                                        "estará disponible pronto; por ahora anula el total.")

    # ── Barrera NC configurable: admin/sote SIEMPRE pueden; la cajera solo si el
    #    flag organizations.config.cajera_puede_emitir_nc == True (leído FRESCO de BD,
    #    para que el toggle del SOTE surta efecto inmediato). Default: no puede. ──
    if member.role not in ("admin", "sote"):
        _org = db.query(Organization).filter(Organization.id == payment.organization_id).first()
        if not ((_org.config or {}) if _org else {}).get("cajera_puede_emitir_nc", False):
            raise HTTPException(
                403,
                detail="Solo el Administrador puede emitir Notas de Crédito. Comuníquese con el Administrador.",
            )

    # ── Control de límites ──
    from app.services.limites_operacion import verificar_limite
    limite = verificar_limite(
        db=db,
        org_id=payment.organization_id,
        operacion='anular_cobro',
        monto=monto_anular,
        rol=member.role,
    )
    if not limite.permitido:
        # Guardar solicitud pendiente para aprobación
        db.execute(text("""
            INSERT INTO operaciones_pendientes
                (organization_id, operacion, monto, solicitado_por,
                 aprobador_requerido, datos_json, estado, created_at)
            VALUES
                (:org, 'anular_cobro', :monto, :solicitado_por,
                 :aprobador, :datos, 'pendiente', NOW())
        """), {
            'org': payment.organization_id,
            'monto': monto_anular,
            'solicitado_por': member.id,
            'aprobador': limite.aprobador,
            'datos': json.dumps({
                'payment_id': payment_id,
                'motivo_codigo': motivo_codigo,
                'motivo_texto': motivo_texto,
                'observaciones': observaciones,
            }),
        })
        db.commit()
        raise HTTPException(status_code=403, detail={
            "requiere_aprobacion": True,
            "mensaje": limite.mensaje,
            "aprobador": limite.aprobador,
        })

    # ⚠️ ESPEJO: la orquestación que sigue (emitir NC → marcar anulado → restaurar
    #    deudas → revertir stock) está DUPLICADA en anulacion_service.ejecutar_anulacion
    #    (camino admin-approve del flujo de dos pasos). Si cambias algo aquí, replícalo
    #    allá y viceversa. Se decidió NO refactorizar (código fiscal probado, cero riesgo).
    # ── Emitir Nota de Crédito si hay comprobante ──
    nota_credito_info = None
    nc_pdf_url = None
    comp = db.query(Comprobante).filter(
        Comprobante.payment_id == payment_id,
        Comprobante.status == "accepted",
        Comprobante.tipo.in_(["01", "03"]),  # Solo boletas/facturas, no NC sobre NC
    ).first()

    if comp:
        try:
            facturacion = FacturacionService(db, payment.organization_id)

            if facturacion.esta_configurado():
                resultado_nc = await facturacion.emitir_nota_credito(
                    comprobante_original_id=comp.id,
                    motivo_codigo=motivo_codigo,
                    motivo_texto=motivo_texto,
                    monto=monto_anular,
                )

                if resultado_nc["success"]:
                    nota_credito_info = resultado_nc["numero_formato"]
                    nc_pdf_url = resultado_nc.get("pdf_url")
                    logger.info(f"NC emitida: {nota_credito_info} para pago #{payment_id}")
                else:
                    # NC falló pero continuamos con la anulación local
                    logger.error(f"NC falló para pago #{payment_id}: {resultado_nc.get('error')}")
                    nota_credito_info = f"Error NC: {resultado_nc.get('error', 'desconocido')}"
            else:
                nota_credito_info = "Facturación no configurada, comprobante anulado solo localmente"

            # Marcar comprobante original como anulado
            comp.status = "anulado"
            comp.observaciones = (comp.observaciones or "") + f"\n[ANULADO] {motivo_texto}"

        except Exception as e:
            logger.error(f"Error emitiendo NC para pago #{payment_id}: {e}", exc_info=True)
            nota_credito_info = f"Error NC: {str(e)}"

    # ── Revertir deudas ──
    deudas_revertidas = 0
    deudas_restauradas_ids: list = []
    deudas_omitidas_ids: list = []
    mensajes_restauracion: list = []
    if payment.colegiado_id:
        if es_parcial:
            # Parcial: revertir solo las deudas que correspondan al monto
            # (lógica histórica por substring de concept en notes; fuera de
            # scope del bug zClaude-82 que aplica a anulación total).
            notas = payment.notes or ""
            deudas = db.query(Debt).filter(
                Debt.colegiado_id == payment.colegiado_id,
                Debt.status == "paid",
            ).order_by(Debt.periodo.desc()).all()

            monto_pendiente = monto_anular
            for deuda in deudas:
                if monto_pendiente <= 0:
                    break
                if deuda.concept and deuda.concept in notas:
                    deuda.status = "pending"
                    deuda.balance = deuda.amount
                    monto_pendiente -= float(deuda.amount)
                    deudas_revertidas += 1
        else:
            # Total: restauración automática vía [DEBT_IDS:] en payment.notes
            # (zClaude-82). Fix del bug donde la coincidencia por substring
            # de concept en notes no disparaba la reversión.
            comp_sn = (
                f"{comp.serie}-{comp.numero}" if comp
                else f"PAY-{payment.id}"
            )
            (
                deudas_restauradas_ids,
                deudas_omitidas_ids,
                mensajes_restauracion,
            ) = restaurar_deudas_por_anulacion(
                db=db,
                payment_id=payment.id,
                user_id=member.id,
                comprobante_serie_numero=comp_sn,
            )
            deudas_revertidas = len(deudas_restauradas_ids)

            # Si el pago anulado cubría cuotas de un plan: la cuota, el saldo del plan
            # y su deuda espejo vuelven atrás (misma transacción que la anulación).
            # ⚠️ ESPEJO: mismo bloque en anulacion_service.ejecutar_anulacion.
            from app.services.fraccionamiento_service import revertir_cuotas_por_pago
            _cuotas_fx_revertidas = revertir_cuotas_por_pago(db, payment.id, etiqueta=f"anulación {comp_sn}")
            deudas_revertidas += len(_cuotas_fx_revertidas)

            if mensajes_restauracion:
                logger.info(
                    "Anulación pago=%s comp=%s: restauradas=%s, omitidas=%s",
                    payment.id,
                    comp_sn,
                    deudas_restauradas_ids,
                    deudas_omitidas_ids,
                )

            # Persistir resumen en observaciones del comprobante (si existe)
            if comp is not None:
                resumen = (
                    f"\n[RESTAURACIÓN-AUTO] "
                    f"{len(deudas_restauradas_ids)} deuda(s) restaurada(s), "
                    f"{len(deudas_omitidas_ids)} omitida(s)."
                )
                comp.observaciones = (comp.observaciones or "") + resumen

    # ── Revertir stock ──
    if not es_parcial:
        try:
            for item_note in (payment.notes or "").split(";"):
                item_note = item_note.strip()
                if not item_note:
                    continue
                concepto = db.query(ConceptoCobro).filter(
                    ConceptoCobro.nombre.ilike(f"%{item_note[:30]}%"),
                    ConceptoCobro.maneja_stock == True,
                ).first()
                if concepto:
                    concepto.stock_actual += 1
        except Exception:
            pass

    # ── Marcar anulado (solo si NC fue exitosa o no había comprobante) ──
    nc_exitosa = nota_credito_info and "Error" not in str(nota_credito_info)
    sin_comprobante = comp is None

    if nc_exitosa or sin_comprobante:
        motivo_full = motivo_texto
        if observaciones:
            motivo_full += f". {observaciones}"
        if nc_exitosa:
            motivo_full += f" [NC: {nota_credito_info}]"

        if es_parcial:
            payment.notes = (payment.notes or "") + f"\n[NC PARCIAL S/{monto_anular:.2f}] {motivo_full}"
        else:
            payment.status = "anulado"
            payment.notes = (payment.notes or "") + f"\n[ANULADO] {motivo_full}"

        db.commit()

        # ── Re-evaluar habilidad DESPUÉS de confirmar la anulación (total o parcial) ──
        # Transacción propia: un fallo aquí NUNCA afecta la anulación ya commiteada.
        # ⚠️ ESPEJO: mismo bloque en anulacion_service.ejecutar_anulacion.
        try:
            if payment.colegiado_id:
                from app.services.evaluar_habilidad import sincronizar_condicion
                _col_hab = db.query(Colegiado).filter(Colegiado.id == payment.colegiado_id).first()
                if _col_hab is not None:
                    _org_hab = {"id": payment.organization_id, "config": {}}
                    if locals().get("_cuotas_fx_revertidas"):
                        # Cuota de plan anulada: inicial → se retira la habilidad;
                        # otra cuota → vencimiento anterior + re-evaluación.
                        from app.services.fraccionamiento_service import aplicar_habilidad_tras_reversion
                        aplicar_habilidad_tras_reversion(db, _col_hab, _cuotas_fx_revertidas, _org_hab)
                    else:
                        sincronizar_condicion(db, _col_hab, _org_hab)
                    db.commit()
        except Exception as _e_hab:
            try:
                db.rollback()
            except Exception:
                pass
            logger.warning(f"Re-evaluación de habilidad tras anular pago #{payment_id} falló: {_e_hab}")

        return {
            "success": True,
            "mensaje": f"{'Anulación parcial' if es_parcial else 'Cobro anulado'}. {deudas_revertidas} deuda(s) revertida(s).",
            "nota_credito": nota_credito_info,
            "nc_pdf_url": nc_pdf_url,
            "monto_anulado": monto_anular,
            "es_parcial": es_parcial,
            "deudas_restauradas": deudas_restauradas_ids,
            "deudas_omitidas": deudas_omitidas_ids,
        }
    else:
        # NC falló — NO tocar el pago, devolver error
        db.rollback()
        return {
            "success": False,
            "detail": f"No se pudo emitir la Nota de Crédito: {nota_credito_info}",
        }


@router.post("/solicitar-anulacion", dependencies=[_T24_SOLICITUD])
async def solicitar_anulacion(
    request: Request,
    db: Session = Depends(get_db),
    member = Depends(get_current_member),
):
    """Paso 1 del flujo de dos pasos: la Cajera SOLICITA (no emite NC).
    Crea una solicitud en estado 'pendiente' para que el Administrador la resuelva.
    (La emisión directa sigue en /anular-cobro, según el toggle cajera_puede_emitir_nc.)"""
    from app.models import SolicitudAnulacion
    from app.services.anulacion_service import crear_solicitud

    data = await request.json()
    payment_id = data.get("payment_id")
    motivo_codigo = data.get("motivo_codigo", "01")
    motivo_interno = (data.get("motivo_interno") or "").strip()
    monto = data.get("monto")

    payment = db.query(Payment).filter(Payment.id == payment_id).first()
    if not payment:
        raise HTTPException(404, detail="Pago no encontrado")
    if payment.status == "anulado":
        raise HTTPException(400, detail="Este cobro ya fue anulado")

    dup = db.query(SolicitudAnulacion).filter(
        SolicitudAnulacion.payment_id == payment_id,
        SolicitudAnulacion.estado == "pendiente",
    ).first()
    if dup:
        raise HTTPException(400, detail="Ya existe una solicitud pendiente para este cobro")

    comp = db.query(Comprobante).filter(
        Comprobante.payment_id == payment_id,
        Comprobante.status == "accepted",
        Comprobante.tipo.in_(["01", "03"]),
    ).first()
    monto_val = float(monto) if monto is not None else None
    es_parcial = monto_val is not None and abs(monto_val - float(payment.amount)) > 0.01

    # Pago mixto: la anulación parcial aún no está soportada (v1). Solo total.
    if es_parcial and _pago_es_mixto(db, payment_id):
        raise HTTPException(400, detail="La anulación parcial de pagos con varios medios "
                                        "estará disponible pronto; por ahora anula el total.")

    sol = await crear_solicitud(
        db, org_id=payment.organization_id,
        comprobante_id=(comp.id if comp else None), payment_id=payment_id,
        colegiado_id=payment.colegiado_id, monto=monto_val, es_parcial=es_parcial,
        motivo_sunat=motivo_codigo, motivo_interno=motivo_interno,
        solicitante=member, request=request,
    )
    return {"success": True, "solicitud_id": sol.id,
            "mensaje": "Solicitud de anulación enviada al Administrador."}


@router.get("/comprobante/{payment_id}", dependencies=[_T22_CONSULTA])
async def ver_comprobante(payment_id: int, db: Session = Depends(get_db)):
    """Detalle de comprobante(s) asociados a un pago."""
    comps = db.query(Comprobante).filter(
        Comprobante.payment_id == payment_id,
    ).order_by(Comprobante.created_at.asc()).all()

    if not comps:
        raise HTTPException(404, detail="No hay comprobantes para este pago")

    return {
        "comprobantes": [
            {
                "id": c.id,
                "tipo": c.tipo,
                "tipo_nombre": {"01": "Factura", "03": "Boleta", "07": "Nota de Crédito", "08": "Nota de Débito"}.get(c.tipo, c.tipo),
                "serie": c.serie,
                "numero": c.numero,
                "numero_formato": get_numero_display(c),
                "fecha": c.created_at.replace(tzinfo=timezone.utc).astimezone(PERU_TZ).strftime("%d/%m/%Y %H:%M") if c.created_at else "",
                "cliente_nombre": c.cliente_nombre,
                "cliente_doc": c.cliente_num_doc,
                "total": float(c.total or 0),
                "status": c.status,
                "estado_label": get_estado_display(c)[0],
                "estado_color": get_estado_display(c)[1],
                "pdf_url": c.pdf_url,
                "sunat_response": c.sunat_response_description,
                "comprobante_ref_id": c.comprobante_ref_id,
                "observaciones": c.observaciones,
            }
            for c in comps
        ]
    }


@router.get("/comprobantes", dependencies=[_T22_CONSULTA])
async def listar_comps(
    buscar: Optional[str] = None,
    tipo: Optional[str] = None,
    estado: Optional[str] = None,
    fecha_desde: Optional[str] = None,
    fecha_hasta: Optional[str] = None,
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
):
    """
    Lista todos los comprobantes con filtros.
    Busca por: número comprobante, DNI/RUC, nombre cliente.
    """
    query = db.query(Comprobante).filter(
        Comprobante.organization_id == 1,
    )

    # Filtro por tipo
    if tipo:
        query = query.filter(Comprobante.tipo == tipo)

    # Filtro por estado
    if estado:
        query = query.filter(Comprobante.status == estado)

    # Filtro por fechas (convertir a UTC: medianoche Perú = 05:00 UTC)
    if fecha_desde:
        try:
            fd = datetime.strptime(fecha_desde, "%Y-%m-%d")
            query = query.filter(Comprobante.created_at >= fd.replace(hour=5))
        except ValueError:
            pass

    if fecha_hasta:
        try:
            fh = datetime.strptime(fecha_hasta, "%Y-%m-%d")
            query = query.filter(Comprobante.created_at < (fh + timedelta(days=1)).replace(hour=5))
        except ValueError:
            pass

    # Búsqueda por texto
    if buscar:
        buscar = buscar.strip()
        query = query.filter(
            (Comprobante.cliente_num_doc.ilike(f"%{buscar}%")) |
            (Comprobante.cliente_nombre.ilike(f"%{buscar}%")) |
            (Comprobante.serie.ilike(f"%{buscar}%")) |
            (Comprobante.observaciones.ilike(f"%{buscar}%"))
        )

    total = query.count()
    comprobantes = query.order_by(
        Comprobante.created_at.desc()
    ).offset((page - 1) * limit).limit(limit).all()

    _pend_anul = _pagos_con_anulacion_pendiente(db, [c.payment_id for c in comprobantes])   # tanda 13

    def _serialize(c):
        estado_label, estado_color = get_estado_display(c)
        return {
            "id": c.id,
            "tipo": c.tipo,
            "serie": c.serie,
            "numero": c.numero,
            "numero_formato": get_numero_display(c),
            "fecha": c.created_at.replace(tzinfo=timezone.utc).astimezone(PERU_TZ).strftime("%d/%m/%Y %H:%M") if c.created_at else "",
            "cliente_nombre": c.cliente_nombre,
            "cliente_doc": c.cliente_num_doc,
            "total": float(c.total or 0),
            "status": c.status,
            "estado_label": estado_label,
            "estado_color": estado_color,
            "payment_id": c.payment_id,
            "pdf_url": c.pdf_url,
            "comprobante_ref_id": c.comprobante_ref_id,
            "observaciones": c.observaciones,
            "sunat_response_description": c.sunat_response_description or "",
            "anulacion_pendiente": bool(c.payment_id) and c.payment_id in _pend_anul,   # tanda 13 (aditivo)
        }

    return {
        "comprobantes": [_serialize(c) for c in comprobantes],
        "total": total,
        "page": page,
        "pages": (total + limit - 1) // limit,
    }


@router.get("/comprobantes/{comprobante_id}/estado", dependencies=[_T22_CONSULTA])
async def estado_comprobante(
    comprobante_id: int,
    db: Session = Depends(get_db),
):
    """Devuelve estado actualizado de un comprobante."""
    comp = db.query(Comprobante).filter(
        Comprobante.id == comprobante_id,
        Comprobante.organization_id == 1,
    ).first()
    if not comp:
        raise HTTPException(404, detail="Comprobante no encontrado")
    return {
        "id": comp.id,
        "status": comp.status,
        "sunat_response_description": comp.sunat_response_description or "",
        "cdr_url": comp.cdr_url or "",
    }


@router.post("/comprobantes/{comprobante_id}/reenviar")
async def reenviar_comprobante(
    comprobante_id: int,
    db: Session = Depends(get_db),
    member: Member = Depends(get_current_member),
):
    """Reenvía a SUNAT (vía facturalo.pro) un comprobante en estado pending o rejected."""
    comp = db.query(Comprobante).filter(
        Comprobante.id == comprobante_id,
        Comprobante.organization_id == 1,
    ).first()
    if not comp:
        raise HTTPException(404, detail="Comprobante no encontrado")
    # Reenviar una NC (tipo 07) es emitir NC → solo admin/sote. Boletas/facturas (03/01) sin bloqueo.
    if comp.tipo == "07" and member.role not in ("admin", "sote"):
        raise HTTPException(403, detail="Solo el Administrador puede reenviar Notas de Crédito.")
    if comp.status not in ("pending", "rejected"):
        raise HTTPException(
            400,
            detail=f"No se puede reenviar: estado actual '{comp.status}'",
        )

    service = FacturacionService(db, comp.organization_id)
    if not service.esta_configurado():
        raise HTTPException(400, detail="Facturación no configurada")

    # Datos contextuales para el PDF
    colegiado = None
    payment = db.query(Payment).filter(Payment.id == comp.payment_id).first()
    if payment and payment.colegiado_id:
        colegiado = db.query(Colegiado).filter(
            Colegiado.id == payment.colegiado_id
        ).first()

    matricula = colegiado.codigo_matricula if colegiado else None
    estado_colegiado = None
    habil_hasta = None
    if colegiado:
        # zClaude-97b: tripartito VITALICIO / HÁBIL / INHÁBIL
        _cond = (getattr(colegiado, 'condicion', '') or '').lower()
        if _cond == 'vitalicio':
            estado_colegiado = "VITALICIO"
        elif getattr(colegiado, 'habilitado', False):
            estado_colegiado = "HÁBIL"
        else:
            estado_colegiado = "INHÁBIL"
        habil_hasta = service._calcular_vigencia(colegiado.id)

    org = db.query(Organization).filter(Organization.id == comp.organization_id).first()
    url_consulta = None
    if org:
        slug = getattr(org, 'slug', None) or getattr(org, 'domain', None)
        if slug:
            url_consulta = f"{slug}/consulta/habilidad"

    # Marcar como pending antes de reintentar
    comp.status = "pending"
    comp.sunat_response_description = "Reenviado manualmente — en cola"
    db.commit()

    try:
        resultado = await service._enviar_a_facturalo(
            comp,
            codigo_matricula=matricula,
            estado_colegiado=estado_colegiado,
            habil_hasta=habil_hasta,
            url_consulta=url_consulta,
            forma_pago="contado",
        )
    except Exception as e:
        comp.status = "rejected"
        comp.sunat_response_description = f"Error reenviando: {str(e)[:200]}"
        db.commit()
        raise HTTPException(500, detail=f"Error reenviando: {str(e)}")

    if resultado.get("success"):
        comp.status = "accepted"
        comp.facturalo_id = resultado.get("facturalo_id") or comp.facturalo_id
        comp.facturalo_response = resultado.get("response")
        comp.sunat_response_code = resultado.get("sunat_code", "0")
        comp.sunat_response_description = resultado.get("sunat_description")
        comp.sunat_hash = resultado.get("hash") or comp.sunat_hash
        comp.pdf_url = resultado.get("pdf_url") or comp.pdf_url
        comp.xml_url = resultado.get("xml_url") or comp.xml_url
        comp.cdr_url = resultado.get("cdr_url") or comp.cdr_url
    else:
        comp.status = "rejected"
        comp.facturalo_response = resultado.get("response")
        comp.sunat_response_description = resultado.get("error") or "Rechazado"
        comp.observaciones = resultado.get("error")

    db.commit()

    return {
        "ok": resultado.get("success", False),
        "status": comp.status,
        "sunat_response_description": comp.sunat_response_description or "",
        "mensaje": "Comprobante reenviado" if resultado.get("success") else (resultado.get("error") or "Rechazado"),
    }


@router.get("/consulta-ruc/{ruc}", dependencies=[_T22_CONSULTA])
async def consulta_ruc(ruc: str):
    """Consulta RUC en apis.net.pe (v1 + Authorization Bearer). Devuelve
    razon_social + direccion. Mismo patrón que api_tienda/portal_pagos.
    Fallback silencioso (campos None) para que el frontend deje editar a mano."""
    ruc = (ruc or "").strip()
    if not ruc.isdigit() or len(ruc) != 11:
        return {"razon_social": None, "direccion": None, "error": "RUC inválido"}
    try:
        headers = {"Accept": "application/json"}
        if APIS_NET_PE_KEY:
            headers["Authorization"] = f"Bearer {APIS_NET_PE_KEY}"
        async with httpx.AsyncClient(timeout=8.0) as client:
            r = await client.get(
                f"https://api.apis.net.pe/v1/ruc?numero={ruc}",
                headers=headers,
            )
        if r.status_code == 200:
            d = r.json()
            razon = d.get("nombre") or d.get("razonSocial") or ""
            direccion = d.get("direccion") or ""
            logger.info("[CAJA-RUC] %s -> %s", ruc, razon[:40] or "sin nombre")
            return {"razon_social": razon or None, "direccion": direccion}
        logger.warning("[CAJA-RUC] %s -> HTTP %s", ruc, r.status_code)
    except Exception as e:
        logger.warning("[CAJA-RUC] error consultando %s: %s", ruc, e)
    return {"razon_social": None, "direccion": None}


@router.get("/consulta-dni/{dni}", dependencies=[_T22_CONSULTA])
async def consulta_dni(dni: str):
    """Consulta DNI en RENIEC vía apis.net.pe — MISMO patrón que Facturalo/QueVendi:
    v2/reniec/dni + Authorization Bearer con APIS_NET_PE_TOKEN. RENIEN exige token
    (a diferencia del RUC v1 que tiene tier gratis). Fallback silencioso (nombre None)."""
    dni = (dni or "").strip()
    if not dni.isdigit() or len(dni) != 8:
        return {"nombre": None, "error": "DNI debe tener 8 dígitos"}
    if not APIS_NET_PE_TOKEN:
        logger.warning("[CAJA-DNI] APIS_NET_PE_TOKEN no configurado -> DNI no consultable")
        return {"nombre": None, "error": "Token apis.net.pe no configurado"}
    try:
        headers = {
            "Accept": "application/json",
            "Authorization": f"Bearer {APIS_NET_PE_TOKEN}",
        }
        async with httpx.AsyncClient(timeout=8.0) as client:
            r = await client.get(
                f"https://api.apis.net.pe/v2/reniec/dni?numero={dni}",
                headers=headers,
            )
        if r.status_code == 200:
            d = r.json()
            # Parseo igual que Facturalo: apellidoPaterno + apellidoMaterno + nombres.
            nombre = (
                f"{d.get('apellidoPaterno','')} {d.get('apellidoMaterno','')} {d.get('nombres','')}".strip()
                or d.get("nombreCompleto")
            )
            nombre = " ".join((nombre or "").split())  # colapsa espacios dobles
            logger.info("[CAJA-DNI] %s -> %s", dni, nombre[:40] or "sin nombre")
            return {"nombre": nombre or None}
        logger.warning("[CAJA-DNI] %s -> HTTP %s | %s", dni, r.status_code, r.text[:120])
    except Exception as e:
        logger.warning("[CAJA-DNI] error consultando %s: %s", dni, e)
    return {"nombre": None}



# ══════════════════════════════════════════════════════════════════════════════
# AGREGAR AL FINAL DE app/routers/caja.py
# Panel de corrección de datos — solo para registros antes del 01/04/2026
# ══════════════════════════════════════════════════════════════════════════════

from datetime import datetime as _dt

FECHA_CORTE_CORRECCION = _dt(2026, 4, 1)  # Solo datos anteriores a esta fecha


@router.get("/correccion/casos", dependencies=[_T22_CONSULTA])   # tanda 25
async def correccion_listar_casos(
    tipo: str = "todos",   # inhabil_sin_deuda | habil_con_deuda_alta | mixto | todos
    page: int = 1,
    member: Member = Depends(get_current_member),
    db: Session = Depends(get_db),
):
    """
    Lista casos sospechosos para revisión de Caja.
    Solo muestra registros creados antes del 01/04/2026.
    """
    from sqlalchemy import text as _text
    org_id = member.organization_id
    limit  = 30
    offset = (page - 1) * limit

    casos = []

    if tipo in ("inhabil_sin_deuda", "todos"):
        rows = db.execute(_text("""
            SELECT
                c.id, c.codigo_matricula, c.apellidos_nombres,
                c.condicion, c.motivo_inhabilidad,
                0::numeric as deuda_total,
                0 as num_deudas,
                'inhabil_sin_deuda' as tipo_caso,
                'Inhábil sin deudas registradas' as descripcion_caso
            FROM colegiados c
            WHERE c.organization_id = :org
              AND c.condicion = 'inhabil'
              AND NOT EXISTS (
                  SELECT 1 FROM debts d
                  WHERE d.colegiado_id = c.id
                    AND d.status IN ('pending','partial')
                    AND d.estado_gestion IN ('vigente','en_cobranza')
              )
            ORDER BY c.codigo_matricula
            LIMIT :lim OFFSET :off
        """), {"org": org_id, "lim": limit, "off": offset}).fetchall()
        casos += [dict(r._mapping) for r in rows]

    if tipo in ("habil_con_deuda_alta", "todos"):
        rows = db.execute(_text("""
            SELECT
                c.id, c.codigo_matricula, c.apellidos_nombres,
                c.condicion, c.motivo_inhabilidad,
                COALESCE(SUM(d.balance),0) as deuda_total,
                COUNT(d.id) as num_deudas,
                'habil_con_deuda_alta' as tipo_caso,
                'Hábil con deuda > S/250 sin fraccionamiento activo' as descripcion_caso
            FROM colegiados c
            JOIN debts d ON d.colegiado_id = c.id
                AND d.status IN ('pending','partial')
                AND d.estado_gestion IN ('vigente','en_cobranza')
            WHERE c.organization_id = :org
              AND c.condicion = 'habil'
              AND NOT EXISTS (
                  SELECT 1 FROM fraccionamientos f
                  WHERE f.colegiado_id = c.id AND f.estado = 'activo'
              )
            GROUP BY c.id, c.codigo_matricula, c.apellidos_nombres,
                     c.condicion, c.motivo_inhabilidad
            HAVING SUM(d.balance) > 250
            ORDER BY deuda_total DESC
            LIMIT :lim OFFSET :off
        """), {"org": org_id, "lim": limit, "off": offset}).fetchall()
        casos += [dict(r._mapping) for r in rows]

    if tipo in ("mixto", "todos"):
        rows = db.execute(_text("""
            SELECT
                c.id, c.codigo_matricula, c.apellidos_nombres,
                c.condicion, c.motivo_inhabilidad,
                0::numeric as deuda_total, 0 as num_deudas,
                'mixto' as tipo_caso,
                'Tiene deudas condonadas Y vigentes' as descripcion_caso
            FROM colegiados c
            WHERE c.organization_id = :org
              AND EXISTS (
                  SELECT 1 FROM debts d WHERE d.colegiado_id = c.id
                  AND d.estado_gestion = 'condonada'
                  AND d.created_at < :corte
              )
              AND EXISTS (
                  SELECT 1 FROM debts d WHERE d.colegiado_id = c.id
                  AND d.estado_gestion = 'vigente'
                  AND d.status IN ('pending','partial')
                  AND d.created_at < :corte
              )
            ORDER BY c.codigo_matricula
            LIMIT :lim OFFSET :off
        """), {"org": org_id, "lim": limit, "off": offset,
               "corte": FECHA_CORTE_CORRECCION}).fetchall()
        casos += [dict(r._mapping) for r in rows]

    # Totales para paginación
    total = db.execute(_text("""
        SELECT
          (SELECT COUNT(*) FROM colegiados c
           WHERE c.organization_id = :org AND c.condicion='inhabil'
           AND NOT EXISTS (SELECT 1 FROM debts d WHERE d.colegiado_id=c.id
               AND d.status IN ('pending','partial')
               AND d.estado_gestion IN ('vigente','en_cobranza'))) as inhabil_sin_deuda,
          (SELECT COUNT(*) FROM (
              SELECT c.id FROM colegiados c
              JOIN debts d ON d.colegiado_id=c.id
                  AND d.status IN ('pending','partial')
                  AND d.estado_gestion IN ('vigente','en_cobranza')
              WHERE c.organization_id=:org AND c.condicion='habil'
              AND NOT EXISTS (SELECT 1 FROM fraccionamientos f
                  WHERE f.colegiado_id=c.id AND f.estado='activo')
              GROUP BY c.id HAVING SUM(d.balance)>500) x) as habil_con_deuda_alta,
          (SELECT COUNT(*) FROM colegiados c
           WHERE c.organization_id=:org
           AND EXISTS (SELECT 1 FROM debts d WHERE d.colegiado_id=c.id
               AND d.estado_gestion='condonada' AND d.created_at < :corte)
           AND EXISTS (SELECT 1 FROM debts d WHERE d.colegiado_id=c.id
               AND d.estado_gestion='vigente' AND d.status IN ('pending','partial')
               AND d.created_at < :corte)) as mixto
    """), {"org": org_id, "corte": FECHA_CORTE_CORRECCION}).fetchone()

    import decimal as _decimal, json as _json
    from fastapi.responses import Response as _Response

    def _serial(obj):
        if isinstance(obj, _decimal.Decimal): return float(obj)
        if hasattr(obj, 'isoformat'): return obj.isoformat()
        raise TypeError(f"No serializable: {type(obj)}")

    return _Response(
        content=_json.dumps({
            "casos":       casos,
            "totales":     dict(total._mapping) if total else {},
            "page":        page,
            "limit":       limit,
            "fecha_corte": "2026-03-31",
        }, default=_serial),
        media_type="application/json"
    )


@router.get("/correccion/deudas/{colegiado_id}", dependencies=[_T22_CONSULTA])   # tanda 25
async def correccion_deudas_colegiado(
    colegiado_id: int,
    member: Member = Depends(get_current_member),
    db: Session = Depends(get_db),
):
    """Deudas corregibles de un colegiado (solo antes del 01/04/2026)."""
    from app.models_debt_management import Debt as _Debt
    deudas = db.query(_Debt).filter(
        _Debt.colegiado_id    == colegiado_id,
        _Debt.organization_id == member.organization_id,
        _Debt.created_at      < FECHA_CORTE_CORRECCION,
        _Debt.status.in_(["pending", "partial"]),
    ).order_by(_Debt.periodo).all()

    return JSONResponse([{
        "id":              d.id,
        "concept":         d.concept,
        "periodo":         d.periodo or "",
        "period_label":    d.period_label or d.concept,
        "debt_type":       d.debt_type,
        "amount":          float(d.amount),
        "balance":         float(d.balance),
        "status":          d.status,
        "estado_gestion":  d.estado_gestion,
        "lote_migracion":  d.lote_migracion or "",
        "created_at":      d.created_at.strftime("%Y-%m-%d") if d.created_at else "",
    } for d in deudas])


@router.post("/correccion/aplicar", dependencies=[_T24_CORRECCION])
async def correccion_aplicar(
    request: Request,
    member: Member = Depends(get_current_member),
    db: Session = Depends(get_db),
):
    """
    Aplica correcciones a un colegiado.
    Registra en log de auditoría.
    Body JSON:
    {
      "colegiado_id": 123,
      "condicion": "habil",          // opcional
      "motivo_nota": "Revisión caja — estaba al día según Excel",
      "deudas": [
        {"id": 456, "estado_gestion": "condonada"},
        {"id": 789, "estado_gestion": "vigente"}
      ]
    }
    """
    from sqlalchemy import text as _text
    from app.models_debt_management import Debt as _Debt
    from app.models import Colegiado as _Col

    data = await request.json()
    col_id   = data.get("colegiado_id")
    condicion = data.get("condicion")
    motivo   = (data.get("motivo_nota") or "").strip()
    deudas   = data.get("deudas", [])

    if not col_id:
        return JSONResponse({"error": "colegiado_id requerido"}, status_code=400)
    if not motivo:
        return JSONResponse({"error": "motivo_nota obligatorio"}, status_code=400)

    CONDICIONES_VALIDAS = {"habil", "inhabil", "fallecido", "vitalicio"}
    if condicion is not None and condicion not in CONDICIONES_VALIDAS:
        return JSONResponse(
            {"error": f"Condición inválida. Permitidas: {sorted(CONDICIONES_VALIDAS)}"},
            status_code=400,
        )
    if condicion in ("fallecido", "vitalicio") and not motivo:
        return JSONResponse(
            {"error": f"Motivo es obligatorio para marcar como {condicion.upper()}"},
            status_code=400,
        )

    col = db.query(_Col).filter(
        _Col.id == col_id,
        _Col.organization_id == member.organization_id
    ).first()
    if not col:
        return JSONResponse({"error": "Colegiado no encontrado"}, status_code=404)

    cambios = []

    # Cambio de condición
    if condicion and condicion != col.condicion:
        cambios.append(f"condicion: {col.condicion} → {condicion}")
        col.condicion = condicion
        if condicion == "habil":
            col.motivo_inhabilidad = None
            from datetime import date as _date
            col.habilidad_vence = _date(_date.today().year, 12, 31)
        elif condicion in ("fallecido", "vitalicio"):
            col.habilidad_vence = None

    # Cambios en deudas
    for dc in deudas:
        debt_id = dc.get("id")
        nuevo_eg = dc.get("estado_gestion")
        if not debt_id or not nuevo_eg:
            continue
        d = db.query(_Debt).filter(
            _Debt.id == debt_id,
            _Debt.colegiado_id == col_id,
            _Debt.created_at < FECHA_CORTE_CORRECCION,
        ).first()
        if not d:
            continue
        if d.estado_gestion != nuevo_eg:
            cambios.append(f"deuda#{debt_id} ({d.period_label or d.concept}): "
                           f"{d.estado_gestion} → {nuevo_eg}")
            d.estado_gestion = nuevo_eg

    if not cambios:
        return JSONResponse({"ok": True, "mensaje": "Sin cambios que aplicar"})

    # Log de auditoría
    db.execute(_text("""
        INSERT INTO caja_correccion_log
            (organization_id, colegiado_id, member_id, motivo, cambios, created_at)
        VALUES
            (:org, :col, :mem, :motivo, :cambios, NOW())
    """), {
        "org":    member.organization_id,
        "col":    col_id,
        "mem":    member.id,
        "motivo": motivo,
        "cambios": "\n".join(cambios),
    })

    db.commit()

    return JSONResponse({
        "ok":      True,
        "mensaje": f"{len(cambios)} cambio(s) aplicado(s)",
        "cambios": cambios,
    })


@router.get("/correccion/log", dependencies=[_T22_CONSULTA])   # tanda 25
async def correccion_log(
    page: int = 1,
    member: Member = Depends(get_current_member),
    db: Session = Depends(get_db),
):
    """Historial de correcciones realizadas."""
    from sqlalchemy import text as _text
    limit  = 50
    offset = (page - 1) * limit
    rows = db.execute(_text("""
        SELECT
            l.id, l.created_at,
            c.codigo_matricula, c.apellidos_nombres,
            m.role as operador_rol,
            u.name as operador_nombre,
            l.motivo, l.cambios
        FROM caja_correccion_log l
        JOIN colegiados c  ON c.id = l.colegiado_id
        JOIN members m     ON m.id = l.member_id
        JOIN users u       ON u.id = m.user_id
        WHERE l.organization_id = :org
        ORDER BY l.created_at DESC
        LIMIT :lim OFFSET :off
    """), {"org": member.organization_id, "lim": limit, "off": offset}).fetchall()

    return JSONResponse([dict(r._mapping) for r in rows])


# ═══════════════════════════════════════════════════════════
# FRACCIONAMIENTO — Detalle del plan + cuotas para tab de Caja
# ═══════════════════════════════════════════════════════════

@router.get("/fraccionamiento/{colegiado_id}", dependencies=[_T22_CONSULTA])
async def fraccionamiento_detalle_caja(
    colegiado_id: int,
    db: Session = Depends(get_db),
):
    """
    Devuelve el plan de fraccionamiento activo del colegiado + detalle de cuotas
    enlazadas a su Debt espejo. Si no hay plan activo: {"plan": null, "cuotas": []}.

    Estrategia para enlazar cuota → Debt:
      1. Si la columna fraccionamiento_cuotas.debt_id existe → usar.
      2. Si no, fallback por (fraccionamiento_id, debt_type='fraccionamiento')
         y matching por notes ('num:N') o por (monto, fecha_vencimiento).
    """
    from datetime import date as dt_date

    fracc = (
        db.query(Fraccionamiento)
        .filter(
            Fraccionamiento.colegiado_id == colegiado_id,
            Fraccionamiento.estado == "activo",
        )
        .order_by(Fraccionamiento.created_at.desc())
        .first()
    )
    if not fracc:
        return {"plan": None, "cuotas": []}

    cuotas = (
        db.query(FraccionamientoCuota)
        .filter(FraccionamientoCuota.fraccionamiento_id == fracc.id)
        .order_by(FraccionamientoCuota.numero_cuota)
        .all()
    )

    has_debt_id_col = db.execute(text("""
        SELECT 1 FROM information_schema.columns
         WHERE table_name='fraccionamiento_cuotas'
           AND column_name='debt_id'
         LIMIT 1
    """)).scalar() is not None

    cuota_debt_map: dict = {}

    if has_debt_id_col:
        rows = db.execute(text("""
            SELECT fc.id AS cuota_id, fc.debt_id,
                   d.id AS d_id, d.status AS d_status
              FROM fraccionamiento_cuotas fc
              LEFT JOIN debts d ON d.id = fc.debt_id
             WHERE fc.fraccionamiento_id = :fid
        """), {"fid": fracc.id}).fetchall()
        for r in rows:
            if r.d_id:
                cuota_debt_map[r.cuota_id] = {"id": r.d_id, "status": r.d_status}

    # Fallback para cuotas sin enlace
    falta = [c for c in cuotas if c.id not in cuota_debt_map]
    if falta:
        debts_fracc = (
            db.query(Debt)
            .filter(
                Debt.fraccionamiento_id == fracc.id,
                Debt.debt_type == "fraccionamiento",
            )
            .all()
        )
        for c in falta:
            mejor = None
            for d in debts_fracc:
                notes = (d.notes or "")
                if (
                    f"num:{c.numero_cuota} " in notes
                    or notes.endswith(f"num:{c.numero_cuota}")
                    or f"cuota_id:{c.id} " in notes
                    or notes.endswith(f"cuota_id:{c.id}")
                ):
                    mejor = d
                    break
            if mejor is None:
                for d in debts_fracc:
                    monto_ok = abs(float(d.amount or 0) - float(c.monto or 0)) < 0.01
                    fv = d.due_date.date() if d.due_date else None
                    if monto_ok and fv == c.fecha_vencimiento:
                        mejor = d
                        break
            if mejor is not None:
                cuota_debt_map[c.id] = {"id": mejor.id, "status": mejor.status}

    hoy = dt_date.today()
    cuotas_payload = []
    for c in cuotas:
        if c.pagada:
            estado = "pagada"
        elif c.fecha_vencimiento and c.fecha_vencimiento < hoy:
            estado = "vencida"
        else:
            estado = "pendiente"

        item = {
            "numero": c.numero_cuota,
            "monto": float(c.monto or 0),
            "fecha_vencimiento": c.fecha_vencimiento.isoformat() if c.fecha_vencimiento else None,
            "estado": estado,
            "pagada": bool(c.pagada),
            "fecha_pago": c.fecha_pago.isoformat() if c.fecha_pago else None,
            "vencida": (estado == "vencida"),
        }

        d_info = cuota_debt_map.get(c.id)
        if d_info and d_info.get("status") in ("pending", "partial"):
            item["debt_id"] = d_info["id"]

        cuotas_payload.append(item)

    plan_payload = {
        "id": fracc.id,
        "numero_solicitud": fracc.numero_solicitud,
        "estado": fracc.estado,
        "deuda_total_original": float(fracc.deuda_total_original or 0),
        "cuota_inicial": float(fracc.cuota_inicial or 0),
        "cuota_inicial_pagada": bool(fracc.cuota_inicial_pagada),
        "saldo_pendiente": float(fracc.saldo_pendiente or 0),
        "num_cuotas": fracc.num_cuotas,
        "monto_cuota": float(fracc.monto_cuota or 0),
        "cuotas_pagadas": fracc.cuotas_pagadas or 0,
        "cuotas_atrasadas": fracc.cuotas_atrasadas or 0,
        "fecha_inicio": fracc.fecha_inicio.isoformat() if fracc.fecha_inicio else None,
        "fecha_fin_estimada": fracc.fecha_fin_estimada.isoformat() if fracc.fecha_fin_estimada else None,
        "proxima_cuota_fecha": fracc.proxima_cuota_fecha.isoformat() if fracc.proxima_cuota_fecha else None,
        "proxima_cuota_numero": fracc.proxima_cuota_numero,
    }

    return {"plan": plan_payload, "cuotas": cuotas_payload}


# ══════════════════════════════════════════════════════════════════════════════
# SINCRONIZACIÓN DE ESTADOS SUNAT
# Recorre comprobantes accepted sin codigo_sunat y consulta facturalo.pro
# para traer el estado real del CDR de SUNAT.
# ══════════════════════════════════════════════════════════════════════════════

admin_caja_router = APIRouter(prefix="/admin/caja", tags=["Admin Caja"])


@admin_caja_router.get("/sync-sunat")
async def sync_sunat_estados(
    limit: int = Query(200, ge=1, le=1000),
    db: Session = Depends(get_db),
    member: Member = Depends(get_current_member),
):
    """
    Sincroniza el estado SUNAT de los comprobantes que Facturalo encoló
    (status='accepted') pero aún no tienen `codigo_sunat` en
    `facturalo_response → comprobante`.
    """
    # Solo admin, tesorero y sote: consulta a Facturalo con las credenciales del Colegio y escribe en comprobantes.
    if getattr(member, "role", None) not in ("admin", "tesorero", "sote"):
        raise HTTPException(status_code=403, detail="Solo admin o tesorero pueden sincronizar comprobantes")
    from sqlalchemy.orm.attributes import flag_modified

    candidatos = db.query(Comprobante).filter(
        Comprobante.organization_id == member.organization_id,
        Comprobante.status == "accepted",
        Comprobante.facturalo_id.isnot(None),
    ).order_by(Comprobante.created_at.desc()).limit(limit).all()

    pendientes = []
    for c in candidatos:
        fr = c.facturalo_response if isinstance(c.facturalo_response, dict) else {}
        comp = fr.get("comprobante") if isinstance(fr, dict) else None
        comp = comp if isinstance(comp, dict) else {}
        if comp.get("codigo_sunat") in (None, ""):
            pendientes.append(c)

    if not pendientes:
        return {
            "total_revisados": 0,
            "actualizados": 0,
            "errores": 0,
            "mensaje": "No hay comprobantes pendientes de sincronización",
        }

    config = db.query(ConfiguracionFacturacion).filter(
        ConfiguracionFacturacion.organization_id == member.organization_id,
        ConfiguracionFacturacion.activo == True,
    ).first()
    if not config or not config.facturalo_token:
        raise HTTPException(400, detail="Facturación no configurada para esta organización")

    actualizados = 0
    errores = 0
    detalles = []

    async with httpx.AsyncClient(timeout=15.0) as client:
        for c in pendientes:
            try:
                r = await client.get(
                    f"{config.facturalo_url}/comprobantes/{c.facturalo_id}",
                    headers={
                        "X-API-Key": config.facturalo_token,
                        "X-API-Secret": config.facturalo_secret,
                    },
                )
                if r.status_code != 200:
                    errores += 1
                    detalles.append({"id": c.id, "error": f"HTTP {r.status_code}"})
                    continue

                data = r.json() if r.content else {}
                comp_data = data.get("comprobante", data) if isinstance(data, dict) else {}
                if not isinstance(comp_data, dict):
                    errores += 1
                    continue

                codigo_sunat = comp_data.get("codigo_sunat")
                if codigo_sunat in (None, ""):
                    # SUNAT aún no procesa; lo dejamos para el próximo barrido
                    continue

                nuevo_fr = c.facturalo_response if isinstance(c.facturalo_response, dict) else {}
                existing = nuevo_fr.get("comprobante", {}) if isinstance(nuevo_fr.get("comprobante"), dict) else {}
                existing.update(comp_data)
                nuevo_fr["comprobante"] = existing
                c.facturalo_response = nuevo_fr
                flag_modified(c, "facturalo_response")

                if not c.sunat_response_code:
                    c.sunat_response_code = str(codigo_sunat)
                mensaje_sunat = comp_data.get("mensaje_sunat") or comp_data.get("estado")
                if mensaje_sunat and not c.sunat_response_description:
                    c.sunat_response_description = mensaje_sunat

                actualizados += 1
                detalles.append({
                    "id": c.id,
                    "facturalo_id": c.facturalo_id,
                    "codigo_sunat": str(codigo_sunat),
                    "numero_formato": comp_data.get("numero_formato"),
                })
            except httpx.HTTPError as e:
                errores += 1
                detalles.append({"id": c.id, "error": f"red: {str(e)[:120]}"})
                logger.warning(f"sync-sunat red error comp {c.id}: {e}")
            except Exception as e:
                errores += 1
                detalles.append({"id": c.id, "error": str(e)[:120]})
                logger.warning(f"sync-sunat error comp {c.id}: {e}")

    db.commit()

    return {
        "total_revisados": len(pendientes),
        "actualizados": actualizados,
        "errores": errores,
        "detalles": detalles[:50],
    }


# ════════════════════════════════════════════════════════════════════
# BINGAZO — zClaude-95
# ════════════════════════════════════════════════════════════════════
from app.services.bingazo_service import BingazoService
from datetime import date as _date_bingazo


class BingazoActivarRequest(BaseModel):
    año: int
    precio_unitario: float
    min_cartones: int = 15
    comision_pct: float = 12.0
    fecha_limite: str   # ISO 'YYYY-MM-DD'


class BingazoEntregarRequest(BaseModel):
    rango: str = ""
    entregados: bool = True


class BingazoAdicionalesRequest(BaseModel):
    cantidad: int
    rango: str = ""


class BingazoVoluntarioRequest(BaseModel):
    colegiado_id: int
    cartones: int = 0
    rango: str = ""


class BingazoManualRequest(BaseModel):
    colegiado_id: int


@router.post("/bingazo/activar", dependencies=[_T24_CAJA])
async def bingazo_activar(
    body: BingazoActivarRequest,
    db: Session = Depends(get_db),
    member: Member = Depends(get_current_member),
):
    """Activa el Bingazo del año especificado y genera deudas para no-vitalicios."""
    svc = BingazoService(db, member.organization_id)
    return svc.activar_evento(
        año=body.año,
        precio_unitario=Decimal(str(body.precio_unitario)),
        min_cartones=body.min_cartones,
        comision_pct=Decimal(str(body.comision_pct)),
        fecha_limite=_date_bingazo.fromisoformat(body.fecha_limite),
        activado_por=getattr(member, "name", None) or getattr(member, "email", None) or "caja",
    )


@router.get("/bingazo/estado/{colegiado_id}", dependencies=[_T22_CONSULTA])   # tanda 25
async def bingazo_estado(
    colegiado_id: int,
    año: Optional[int] = None,
    db: Session = Depends(get_db),
    member: Member = Depends(get_current_member),
):
    """Estado del Bingazo para un colegiado en el año actual o uno específico."""
    svc = BingazoService(db, member.organization_id)
    return svc.obtener_estado_colegiado(colegiado_id, año=año)


@router.post("/bingazo/asignacion/{asignacion_id}/entregar", dependencies=[_T24_CAJA])
async def bingazo_entregar(
    asignacion_id: int,
    body: BingazoEntregarRequest,
    db: Session = Depends(get_db),
    member: Member = Depends(get_current_member),
):
    """Registrar rango de cartones obligatorios entregados al colegiado."""
    svc = BingazoService(db, member.organization_id)
    return svc.entregar_obligatorios(asignacion_id, rango=body.rango, entregados=body.entregados)


@router.post("/bingazo/asignacion/{asignacion_id}/pedir-adicionales", dependencies=[_T24_CAJA])
async def bingazo_pedir_adicionales(
    asignacion_id: int,
    body: BingazoAdicionalesRequest,
    db: Session = Depends(get_db),
    member: Member = Depends(get_current_member),
):
    """Agregar N cartones adicionales con comisión."""
    svc = BingazoService(db, member.organization_id)
    return svc.pedir_adicionales(asignacion_id, body.cantidad, rango=body.rango)


@router.post("/bingazo/asignacion/{asignacion_id}/devolver-adicionales", dependencies=[_T24_CAJA])
async def bingazo_devolver(
    asignacion_id: int,
    body: BingazoAdicionalesRequest,
    db: Session = Depends(get_db),
    member: Member = Depends(get_current_member),
):
    """Devolver N cartones adicionales no vendidos."""
    svc = BingazoService(db, member.organization_id)
    return svc.devolver_adicionales(asignacion_id, body.cantidad)


@router.post("/bingazo/evento/{evento_id}/voluntario", dependencies=[_T24_CAJA])
async def bingazo_voluntario(
    evento_id: int,
    body: BingazoVoluntarioRequest,
    db: Session = Depends(get_db),
    member: Member = Depends(get_current_member),
):
    """Asignar cartones a vitalicio voluntariamente."""
    svc = BingazoService(db, member.organization_id)
    return svc.asignar_voluntario(evento_id, body.colegiado_id, body.cartones, body.rango)


@router.post("/bingazo/evento/{evento_id}/asignar-manual", dependencies=[_T24_CAJA])
async def bingazo_asignar_manual(
    evento_id: int,
    body: BingazoManualRequest,
    db: Session = Depends(get_db),
    member: Member = Depends(get_current_member),
):
    """Generar deuda + asignación para un colegiado registrado después de activar."""
    svc = BingazoService(db, member.organization_id)
    return svc.asignar_manual(evento_id, body.colegiado_id)


# ════════════════════════════════════════════════════════════
# Tanda 21 — Enlace PÚBLICO al PDF del comprobante (sin sesión, token firmado con vencimiento)
# ────────────────────────────────────────────────────────────
# · Token = <id del comprobante 6 bytes + día de vencimiento 3 bytes> . <HMAC-SHA256 truncado a 128 bits>,
#   en base64url (35 caracteres). La firma cubre id + organización + facturalo_id + vencimiento: no se puede
#   adivinar, ni pasar de un comprobante a otro, ni alargar la vigencia.
# · Vence a los 365 días de emitido el enlace. La fecha va DENTRO de la firma: no hay tabla ni SQL.
# · La clave sale de SECRET_KEY y del ENVIRONMENT: un enlace hecho en sandbox/demo/local no abre en producción
#   ni al revés. Sin SECRET_KEY propia (vacía, corta o de ejemplo) no se emite enlace.
# · Revocación: cambiar SECRET_KEY o la versión "v1" de la etiqueta invalida todos los enlaces.
# · El enlace solo entrega el PDF que ya ve el cajero (mismo proxy descargar_pdf_por_comprobante). No hay
#   página intermedia ni JSON con datos. Boleta/Factura no anuladas; organización del host.
# · Emitir el enlace exige INICIO DE SESIÓN y rol (cajero, secretaria, tesorero, admin, sote, decano). NO depende de la
#   sesión de caja: un admin o tesorero puede emitirlo con la caja cerrada.
# ════════════════════════════════════════════════════════════
import hmac as _t21_hmac
import hashlib as _t21_hashlib
import time as _t21_time
from fastapi.responses import HTMLResponse as _T21HTML

_T21_CLAVES_DE_EJEMPLO = {"secret_dev_key", "tu-clave-secreta", "changeme", "secret"}
_T21_ROLES = ("cajero", "secretaria", "tesorero", "admin", "sote", "decano")
_T21_DIAS_VIGENCIA = 365
_T21_CABECERAS = {"Cache-Control": "private, no-store", "X-Robots-Tag": "noindex, nofollow, noarchive",
                  "Referrer-Policy": "no-referrer"}


def _t21_hoy():
    # Día UTC (días desde 1970-01-01). El enlace vale hasta el final del día UTC de vencimiento.
    return int(_t21_time.time() // 86400)


def _t21_clave():
    sk = os.getenv("SECRET_KEY", "")
    if len(sk) < 16 or sk.strip().lower() in _T21_CLAVES_DE_EJEMPLO:
        return None
    ambiente = os.getenv("ENVIRONMENT", "").strip().lower() or "local"
    return _t21_hmac.new(sk.encode("utf-8"), ("comprobante-publico-v1|" + ambiente).encode("utf-8"),
                         _t21_hashlib.sha256).digest()


def _t21_firma(clave, comp, vence):
    msg = ("%s|%s|%s|%s" % (comp.id, comp.organization_id, comp.facturalo_id or "", vence)).encode("utf-8")
    return _t21_hmac.new(clave, msg, _t21_hashlib.sha256).digest()[:16]


def _t21_b64(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode("ascii")


def _t21_de_b64(s):
    if not s or any(ch not in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_" for ch in s):
        raise ValueError("token")
    b = base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))
    if _t21_b64(b) != s:          # forma canónica: cada enlace tiene una sola escritura válida
        raise ValueError("token")
    return b


def _t21_vence_iso(vence):
    return date.fromordinal(date(1970, 1, 1).toordinal() + int(vence)).isoformat()


def token_comprobante_publico(comp, hoy=None):
    # (token, día de vencimiento), o (None, None) si no se puede emitir (sin clave propia o sin Facturalo).
    clave = _t21_clave()
    if not clave or comp is None or not comp.facturalo_id or not comp.id:
        return None, None
    vence = (_t21_hoy() if hoy is None else hoy) + _T21_DIAS_VIGENCIA
    cab = int(comp.id).to_bytes(6, "big") + int(vence).to_bytes(3, "big")
    return _t21_b64(cab) + "." + _t21_b64(_t21_firma(clave, comp, vence)), vence


def _t21_resolver(db, token, org_id, hoy=None):
    # (comprobante, "ok") · (None, "vencido") · (None, "invalido"). La firma se valida ANTES del vencimiento.
    clave = _t21_clave()
    if not clave or not token or len(token) > 64 or token.count(".") != 1 or not org_id:
        return None, "invalido"
    a, b = token.split(".")
    try:
        cab = _t21_de_b64(a)
        firma = _t21_de_b64(b)
    except Exception:
        return None, "invalido"
    if len(cab) != 9 or len(firma) != 16:
        return None, "invalido"
    cid, vence = int.from_bytes(cab[:6], "big"), int.from_bytes(cab[6:], "big")
    if cid <= 0:
        return None, "invalido"
    comp = db.query(Comprobante).filter(Comprobante.id == cid).first()
    if (comp is None or comp.organization_id != org_id or comp.tipo not in ("01", "03")
            or comp.status in ("anulado", "rejected") or not comp.facturalo_id):
        return None, "invalido"
    if not _t21_hmac.compare_digest(firma, _t21_firma(clave, comp, vence)):
        return None, "invalido"
    if (_t21_hoy() if hoy is None else hoy) > vence:
        return None, "vencido"
    return comp, "ok"


def _t21_es_simulado(comp):
    try:
        from app.utils.candado_facturalo import es_produccion
        if not es_produccion():
            return True
    except Exception:
        return True
    etiqueta, _ = get_estado_display(comp)
    return str(etiqueta or "").upper().startswith("SIMULADO")


def _t21_pagina(codigo, titulo, texto):
    html = ('<!doctype html><html lang="es"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex">'
            '<title>%s</title></head><body style="font-family:system-ui,sans-serif;max-width:32rem;margin:15vh auto;'
            'padding:0 1rem;text-align:center;color:#333"><h1 style="font-size:1.3rem">%s</h1><p>%s</p></body></html>'
            % (titulo, titulo, texto))
    return _T21HTML(html, status_code=codigo, headers=dict(_T21_CABECERAS))


@router.get("/comprobante/{payment_id}/enlace-publico")
async def enlace_publico_comprobante(
    payment_id: int,
    db: Session = Depends(get_db),
    member: Member = Depends(get_current_member),
):
    # Tanda 21: ruta (relativa) del enlace público al PDF del comprobante de un pago.
    # Exige inicio de sesión y rol; NO depende de la sesión de caja (sirve con la caja cerrada).
    if member.role not in _T21_ROLES:
        raise HTTPException(403, detail="Acceso restringido")
    comp = db.query(Comprobante).filter(
        Comprobante.payment_id == payment_id,
        Comprobante.organization_id == member.organization_id,
        Comprobante.tipo.in_(["01", "03"]),
    ).order_by(Comprobante.created_at.desc()).first()
    if not comp:
        raise HTTPException(404, detail="Comprobante no encontrado")
    tok, vence = token_comprobante_publico(comp)
    return {
        "ruta": ("/comprobante/" + tok) if tok else None,
        "vence": _t21_vence_iso(vence) if vence else None,
        "numero": get_numero_display(comp),
        "simulado": _t21_es_simulado(comp),
        "motivo": None if tok else "Sin enlace público (falta SECRET_KEY propia o el comprobante aún no está en Facturalo)",
    }


@page_router.get("/comprobante/{token}")
async def comprobante_publico_pdf(token: str, request: Request, db: Session = Depends(get_db)):
    # Tanda 21: PDF del comprobante para el colegiado, sin iniciar sesión. Solo con token válido y vigente.
    org = getattr(request.state, "org", None) or {}
    org_id = org.get("id") if isinstance(org, dict) else getattr(org, "id", None)
    comp, estado = _t21_resolver(db, token, org_id)
    if estado == "vencido":
        return _t21_pagina(410, "Enlace vencido", "Este enlace ya venció. Pide al Colegio que te envíe uno nuevo.")
    if comp is None:
        return _t21_pagina(404, "Enlace no válido", "Revisa que el enlace esté completo o pide uno nuevo al Colegio.")
    resp = await descargar_pdf_por_comprobante(comp.id, db)
    for k, v in _T21_CABECERAS.items():
        resp.headers[k] = v
    return resp
