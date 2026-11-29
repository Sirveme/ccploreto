"""
app/routers/openpay.py
======================
Endpoints de integración OpenPay para ColegiosPro CCPL.

Rutas:
  POST /pagos/openpay/iniciar        → Crea cargo y redirige al checkout
  POST /pagos/openpay/webhook        → Recibe notificaciones de OpenPay
  GET  /portal/pago-resultado        → Página de resultado post-pago

Agregar en main.py:
    from app.routers.openpay import router as router_openpay
    app.include_router(router_openpay)
"""

import os
import json
import logging
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Request, Form, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse
from sqlalchemy.orm import Session
from sqlalchemy import text

from app.database import get_db
from app.models import Member
from app.utils.templates import templates
from app.routers.dashboard import get_current_member
from app.services.openpay_service import (
    crear_cargo_redirect,
    consultar_cargo,
    construir_redirect_url,
    construir_order_id,
    verificar_webhook_signature,
    verificar_webhook_ip,
    OpenPayError,
    APP_BASE_URL,
)

from app.models_debt_management import Fraccionamiento

#para el HANDLER de webhook, que no tiene autenticación ni sesión, se valida el webhook con la firma de OpenPay y se procesa igual aunque falle la verificación (queda en revisión manual).
from fastapi.responses import PlainTextResponse

logger = logging.getLogger(__name__)
router = APIRouter(tags=["openpay"])


# ── Tanda 22: acceso al resultado de un pago público por ENLACE FIRMADO (no por id correlativo) ──
# OpenPay vuelve a /pagos/resultado?payment=<id>&t=<firma>. La firma (HMAC-SHA256 de id + organización,
# 128 bits) se calcula con SECRET_KEY + ENVIRONMENT: no se puede adivinar ni pasar a otro pago. Sin tabla.
# La página deja una cookie HttpOnly «pago_publico» (2 días) para que su propio sondeo (estado, comprobante,
# consulta a OpenPay, PDF/XML) funcione sin cambiar la plantilla. También entran: el personal con sesión
# (cajero…decano) y el colegiado dueño del pago con su sesión. Sin acceso: la misma respuesta que «no existe».
# NO cambia el webhook, ni el cobro, ni la imputación, ni la emisión del comprobante.
import hmac as _t22_hmac
import hashlib as _t22_hashlib
import base64 as _t22_base64

_T22_CLAVES_DE_EJEMPLO = {"secret_dev_key", "tu-clave-secreta", "changeme", "secret"}
_T22_ROLES_PERSONAL = ("cajero", "secretaria", "tesorero", "admin", "sote", "decano")
_T22_COOKIE = "pago_publico"


def _t22_org_id(org):
    if isinstance(org, dict):
        return org.get("id")
    return getattr(org, "id", None) or (org if isinstance(org, int) else None)


def _t22_firma_pago(payment_id, org_id):
    sk = os.getenv("SECRET_KEY", "")
    if len(sk) < 16 or sk.strip().lower() in _T22_CLAVES_DE_EJEMPLO or not payment_id or not org_id:
        return None
    ambiente = os.getenv("ENVIRONMENT", "").strip().lower() or "local"
    clave = _t22_hmac.new(sk.encode("utf-8"), ("pago-publico-v1|" + ambiente).encode("utf-8"), _t22_hashlib.sha256).digest()
    firma = _t22_hmac.new(clave, ("%s|%s" % (int(payment_id), int(org_id))).encode("utf-8"), _t22_hashlib.sha256).digest()[:16]
    return _t22_base64.urlsafe_b64encode(firma).rstrip(b"=").decode("ascii")


def _t22_url_resultado(payment_id, org_id):
    t = _t22_firma_pago(payment_id, org_id)
    return f"{APP_BASE_URL}/pagos/resultado?payment={payment_id}" + (f"&t={t}" if t else "")


def _t22_acceso_pago(request, db, payment_id, org):
    oid = _t22_org_id(org)
    if not payment_id or not oid:
        return False
    esperado = _t22_firma_pago(payment_id, oid)
    if esperado:
        candidatos = [request.query_params.get("t") or ""]
        ck = request.cookies.get(_T22_COOKIE) or ""
        if ck.count(".") == 1 and ck.split(".")[0] == str(payment_id):
            candidatos.append(ck.split(".")[1])
        for c in candidatos:
            if c and len(c) <= 64 and _t22_hmac.compare_digest(c.encode("ascii", "ignore"), esperado.encode("ascii")):
                return True
    # Con sesión: el personal, o el colegiado dueño del pago.
    if not request.cookies.get("access_token"):
        return False
    try:
        m = get_current_member(request, db)
    except Exception:
        return False
    if m is None or m.organization_id != oid:
        return False
    if m.role in _T22_ROLES_PERSONAL:
        return True
    fila = db.execute(text("""
        SELECT 1 FROM payments p JOIN colegiados c ON c.id = p.colegiado_id
        WHERE p.id = :pid AND p.organization_id = :oid AND c.member_id = :mid
    """), {"pid": payment_id, "oid": oid, "mid": m.id}).fetchone()
    return fila is not None


def _t22_poner_cookie(resp, request, payment_id, org):
    t = _t22_firma_pago(payment_id, _t22_org_id(org))
    if t and request.query_params.get("t") and _t22_hmac.compare_digest(request.query_params.get("t").encode("ascii", "ignore"), t.encode("ascii")):
        https = (request.headers.get("x-forwarded-proto") or request.url.scheme) == "https"
        resp.set_cookie(_T22_COOKIE, f"{payment_id}.{t}", max_age=2 * 86400, httponly=True, samesite="lax",
                        secure=https, path="/")
    return resp


# ══════════════════════════════════════════════════════════════
# 1. INICIAR PAGO
#    El colegiado selecciona deudas y hace clic en "Pagar"
# ══════════════════════════════════════════════════════════════
@router.post("/pagos/openpay/iniciar", response_class=HTMLResponse)
async def openpay_iniciar_pago(
    request: Request,
    deuda_ids:         str   = Form(""),     # "123,456" — vacío en flujos sin IDs
    monto_directo:     float = Form(0.0),    # monto libre (pago directo o cuota inicial)
    fraccionamiento_id: int  = Form(None),   # si viene del simulador de fraccionamiento
    numero_cuota:      int   = Form(0),      # 0 = cuota inicial
    incluir_constancia:   str   = Form(""),     # "1" si quiere constancia (+S/10)
    tipo_comprobante:     str   = Form(""),     # "boleta" | "factura" | ""
    factura_ruc:          str   = Form(""),
    factura_razon_social: str   = Form(""),
    factura_direccion:    str   = Form(""),
    db: Session = Depends(get_db),
    current_member: Member = Depends(get_current_member),
):
    """
    Crea cargo OpenPay. Acepta tres flujos:

    FLUJO A — deuda_ids no vacío:
        Colegiado hábil selecciona deudas del modal. Se validan IDs en BD.

    FLUJO B — monto_directo > 0 sin fraccionamiento_id:
        Colegiado inhábil paga monto libre directamente (sin plan).

    FLUJO C — fraccionamiento_id + monto_directo:
        Colegiado inhábil paga cuota inicial de fraccionamiento.
    """
    from app.models import Colegiado, User

    col = db.query(Colegiado).filter(
        Colegiado.member_id == current_member.id
    ).first()
    if not col:
        return _err_html("Colegiado no encontrado.")

    user = db.query(User).filter(User.id == current_member.user_id).first()
    email = (getattr(user, 'email', '') or col.email or "sin-email@ccploreto.org.pe")

    con_constancia = (incluir_constancia == "1")
    MONTO_CONSTANCIA = 10.0

    # ── Determinar monto y descripción según flujo ─────────────
    ids = [int(x.strip()) for x in deuda_ids.split(",") if x.strip().isdigit()]

    if ids:
        # ── FLUJO A: pago por IDs de deudas ───────────────────
        deudas = db.execute(text("""
            SELECT id, concept, period_label, balance
            FROM debts
            WHERE id = ANY(:ids)
              AND colegiado_id = :cid
              AND status IN ('pending', 'partial')
              AND balance > 0
        """), {"ids": ids, "cid": col.id}).fetchall()

        if not deudas:
            return _err_html("Las deudas seleccionadas ya no están disponibles.")

        monto_base  = sum(float(d.balance) for d in deudas)
        conceptos   = ", ".join(d.period_label or d.concept for d in deudas)
        notas_pago  = {
            "flujo":                "deudas",
            "conceptos":            conceptos[:100],
            "tipo_comprobante":     tipo_comprobante or "boleta",
            "factura_ruc":          factura_ruc or None,
            "factura_razon_social": factura_razon_social or None,
            "factura_direccion":    factura_direccion or None,
        }
        debt_ids_db = [d.id for d in deudas]

    elif fraccionamiento_id and monto_directo > 0:
        # ── FLUJO C: cuota inicial de fraccionamiento ─────────
        fracc = db.query(Fraccionamiento).filter(
            Fraccionamiento.id == fraccionamiento_id,
            Fraccionamiento.colegiado_id == col.id,
            Fraccionamiento.estado == "activo",
        ).first()
        if not fracc:
            return _err_html("Plan de fraccionamiento no encontrado o ya no está activo.")

        monto_base = float(monto_directo)
        conceptos  = f"Cuota inicial fracc. {fracc.numero_solicitud}"
        notas_pago = {
            "flujo":                "fraccionamiento",
            "fracc_solicitud":      fracc.numero_solicitud,
            "numero_cuota":         numero_cuota,
            "tipo_comprobante":     tipo_comprobante or "boleta",
            "factura_ruc":          factura_ruc or None,
            "factura_razon_social": factura_razon_social or None,
            "factura_direccion":    factura_direccion or None,
        }
        debt_ids_db = []

    elif monto_directo > 0:
        # ── FLUJO B: pago directo libre ───────────────────────
        if monto_directo < 1:
            return _err_html("El monto mínimo de pago es S/ 1.00.")

        monto_base  = float(monto_directo)
        conceptos  = f"Abono a deuda - Mat. {col.codigo_matricula}"
        notas_pago = {
            "flujo":                "directo",
            "monto_base":           monto_base,
            "titular":              col.apellidos_nombres,
            "tipo_comprobante":     tipo_comprobante or "boleta",
            "factura_ruc":          factura_ruc or None,
            "factura_razon_social": factura_razon_social or None,
            "factura_direccion":    factura_direccion or None,
        }
        debt_ids_db = []

    else:
        return _err_html("Selecciona una deuda o ingresa un monto a pagar.")

    # Sumar constancia si aplica
    monto_total = monto_base + (MONTO_CONSTANCIA if con_constancia else 0)
    if con_constancia:
        if isinstance(notas_pago, dict):
            notas_pago["con_constancia"] = True
        else:
            notas_pago += " | +Constancia S/10"

    # ── Registrar payment pendiente ────────────────────────────
    result = db.execute(text("""
        INSERT INTO payments (
            organization_id, colegiado_id, member_id,
            amount, status, payment_method, notes, created_at, origen
        ) VALUES (
            :org, :cid, :mid,
            :amount, 'pendiente_openpay', 'openpay',
            :notes, now(), 'portal_openpay'
        ) RETURNING id
    """), {
        "org":    current_member.organization_id,
        "cid":    col.id,
        "mid":    current_member.id,
        "amount": monto_total,
        "notes":  json.dumps(notas_pago, ensure_ascii=False) if isinstance(notas_pago, dict) else notas_pago,
    })
    db.commit()
    payment_id = result.fetchone()[0]

    # Metadatos extra para el webhook
    if fraccionamiento_id:
        db.execute(text("""
            UPDATE payments
            SET notes = notes || :nota
            WHERE id = :pid
        """), {
            "nota": f" | fracc_id:{fraccionamiento_id} cuota:{numero_cuota}",
            "pid":  payment_id,
        })
        db.commit()

    # ── Construir URLs ─────────────────────────────────────────
    order_id     = construir_order_id(payment_id)
    redirect_url = (
        construir_redirect_url(col.id, debt_ids_db)
        if debt_ids_db
        else _t22_url_resultado(payment_id, col.organization_id)   # tanda 22: enlace firmado
    )

    # ── Llamar a OpenPay ───────────────────────────────────────
    try:
        cargo = await crear_cargo_redirect(
            order_id       = order_id,
            amount         = monto_total,
            description    = f"CCPL - {conceptos[:80]}",
            customer_name  = col.apellidos_nombres,
            customer_email = email,
            redirect_url   = redirect_url,
            due_hours      = 48,
        )
    except OpenPayError as e:
        logger.error(f"OpenPay error: {e.message} [{e.code}]")
        db.execute(text("""
            UPDATE payments SET status = 'error_openpay',
            notes = notes || :nota WHERE id = :pid
        """), {"nota": f" | Error: {e.message}", "pid": payment_id})
        db.commit()
        return _err_html(f"No se pudo conectar con la pasarela. {e.message}")

    # ── Guardar transaction_id ─────────────────────────────────
    transaction_id = cargo.get("id", "")
    checkout_url   = cargo.get("payment_method", {}).get("url", "")

    db.execute(text("""
        UPDATE payments
        SET status = 'esperando_pago',
            openpay_transaction_id = :txid,
            notes = notes || :nota
        WHERE id = :pid
    """), {
        "txid": transaction_id,
        "nota": f" | TX:{transaction_id}",
        "pid":  payment_id,
    })

    for did in debt_ids_db:
        db.execute(text("""
            INSERT INTO payment_debts (payment_id, debt_id)
            VALUES (:pid, :did) ON CONFLICT DO NOTHING
        """), {"pid": payment_id, "did": did})

    db.commit()
    logger.info(f"OpenPay cargo: order={order_id} tx={transaction_id} monto={monto_total} flujo={'ids' if ids else 'fracc' if fraccionamiento_id else 'directo'}")

    if not checkout_url:
        return _err_html("OpenPay no devolvió URL de pago. Contacta a soporte.")

    if request.headers.get("HX-Request"):
        from fastapi.responses import Response
        resp = Response(status_code=200)
        resp.headers["HX-Redirect"] = checkout_url
        return resp

    return RedirectResponse(url=checkout_url, status_code=302)


# ── Helper HTML error ──────────────────────────────────────────
def _err_html(msg: str) -> HTMLResponse:
    return HTMLResponse(f"""
    <div style="padding:12px;background:#fee2e2;border-radius:8px;color:#991b1b;font-size:13px;margin-top:8px;">
        ⚠ {msg}
    </div>
    """)


@router.post("/pagos/openpay/iniciar-publico", response_class=HTMLResponse)
async def openpay_iniciar_pago_publico(
    request: Request,
    deuda_ids: str = Form(...),
    colegiado_id_externo: int = Form(...),
    db: Session = Depends(get_db),
):
    """
    Versión sin login del inicio de pago OpenPay.
    Usada desde el partial pagos.html (home pública).
    El colegiado_id viene del frontend tras la búsqueda por DNI.
    """
    from app.models import Colegiado, User
    from sqlalchemy import text

    org = request.state.org
    if not org:
        raise HTTPException(status_code=400, detail="Organización no identificada")

    # Verificar que el colegiado pertenece a esta organización
    col = db.query(Colegiado).filter(
        Colegiado.id == colegiado_id_externo,
        Colegiado.organization_id == org["id"],
    ).first()
    if not col:
        return HTMLResponse("""
        <div class="pag-alert pag-alert-error">
            ⚠ Colegiado no válido. Recarga la página e intenta nuevamente.
        </div>""")

    # Parsear IDs de deudas
    try:
        ids = [int(x.strip()) for x in deuda_ids.split(",") if x.strip()]
    except ValueError:
        return HTMLResponse("""
        <div class="pag-alert pag-alert-error">
            ⚠ Selección de deudas inválida.
        </div>""")

    if not ids:
        return HTMLResponse("""
        <div class="pag-alert pag-alert-error">
            ⚠ Selecciona al menos una deuda para continuar.
        </div>""")

    # Consultar deudas — validar que pertenecen al colegiado
    deudas = db.execute(text("""
        SELECT id, concept, period_label, balance
        FROM debts
        WHERE id = ANY(:ids)
          AND colegiado_id = :cid
          AND organization_id = :oid
          AND status IN ('pending', 'parcial')
          AND balance > 0
    """), {"ids": ids, "cid": col.id, "oid": org["id"]}).fetchall()

    if not deudas:
        return HTMLResponse("""
        <div class="pag-alert pag-alert-error">
            ⚠ Las deudas seleccionadas ya no están disponibles o ya fueron pagadas.
        </div>""")

    monto_total = sum(float(d.balance) for d in deudas)
    conceptos   = ", ".join(d.period_label or d.concept for d in deudas)

    # Registrar payment pendiente
    result = db.execute(text("""
        INSERT INTO payments (
            organization_id, colegiado_id, member_id,
            amount, status, payment_method, notes, created_at, origen
        ) VALUES (
            :org, :cid, :mid,
            :amount, 'pendiente_openpay', 'openpay',
            :notes, now(), 'portal_openpay'
        ) RETURNING id
    """), {
        "org":    org["id"],
        "cid":    col.id,
        "mid":    col.member_id,
        "amount": monto_total,
        "notes":  f"OpenPay público | {conceptos}",
    })
    db.commit()
    payment_id = result.fetchone()[0]

    order_id     = construir_order_id(payment_id)
    # Resultado va a página neutral (sin login requerido)
    redirect_url = _t22_url_resultado(payment_id, org["id"])   # tanda 22: enlace firmado

    try:
        cargo = await crear_cargo_redirect(
            order_id       = order_id,
            amount         = monto_total,
            description    = f"CCPL - {conceptos[:80]}",
            customer_name  = col.apellidos_nombres,
            customer_email = col.email or "sin-email@ccploreto.org.pe",
            redirect_url   = redirect_url,
            due_hours      = 48,
        )
    except OpenPayError as e:
        logger.error(f"OpenPay público error: {e.message}")
        db.execute(text("""
            UPDATE payments SET status = 'error_openpay',
            notes = notes || :nota WHERE id = :pid
        """), {"nota": f" | Error: {e.message}", "pid": payment_id})
        db.commit()
        return HTMLResponse(f"""
        <div class="pag-alert pag-alert-error">
            ⚠ No se pudo conectar con la pasarela de pago. Intenta en unos minutos.
            <br><small style="opacity:.7">{e.message}</small>
        </div>""")

    transaction_id = cargo.get("id", "")
    checkout_url   = cargo.get("payment_method", {}).get("url", "")

    db.execute(text("""
        UPDATE payments
        SET status = 'esperando_pago',
            openpay_transaction_id = :txid,
            notes = notes || :nota
        WHERE id = :pid
    """), {
        "txid": transaction_id,
        "nota": f" | TX:{transaction_id}",
        "pid":  payment_id,
    })
    for deuda in deudas:
        db.execute(text("""
            INSERT INTO payment_debts (payment_id, debt_id)
            VALUES (:pid, :did) ON CONFLICT DO NOTHING
        """), {"pid": payment_id, "did": deuda.id})
    db.commit()

    if not checkout_url:
        return HTMLResponse("""
        <div class="pag-alert pag-alert-error">
            ⚠ OpenPay no devolvió URL de pago. Contacta a soporte.
        </div>""")

    # HTMX redirect
    from fastapi.responses import Response as FastResponse
    resp = FastResponse(status_code=200)
    resp.headers["HX-Redirect"] = checkout_url
    return resp


# ══════════════════════════════════════════════════════════════
# 2. WEBHOOK
#    OpenPay notifica cuando el pago se completa
# ══════════════════════════════════════════════════════════════
@router.post("/pagos/openpay/webhook")
async def openpay_webhook(
    request: Request,
    db: Session = Depends(get_db),
):
    """
    Recibe notificaciones POST de OpenPay.
    DEBE ser HTTPS, puerto 443, sin autenticación de cookie.
    Configurar en panel OpenPay → Webhooks.
    URL: https://ccploreto.org.pe/pagos/openpay/webhook

    Hardening (zClaude-81b):
      1. IP whitelist (opcional, si OPENPAY_WEBHOOK_ALLOWED_IPS está seteada).
      2. HMAC del payload (opcional, si OPENPAY_WEBHOOK_HMAC_SECRET está seteada).
      3. Re-consulta a OpenPay (defensa en profundidad — siempre activa).
    """
    # 1. IP real (Cloudflare → CF-Connecting-IP, fallback X-Forwarded-For, fallback request.client)
    remote_ip = (
        request.headers.get("CF-Connecting-IP")
        or request.headers.get("X-Forwarded-For", "").split(",")[0].strip()
        or (request.client.host if request.client else "0.0.0.0")
    )

    ip_ok, motivo_ip = verificar_webhook_ip(remote_ip)
    if not ip_ok:
        logger.warning(f"Webhook OpenPay rechazado por IP: {remote_ip} - {motivo_ip}")
        # 200 para no dar pista al atacante; no procesar.
        return JSONResponse({"received": True, "processed": False, "reason": "ip-rejected"})

    # 2. Leer cuerpo bruto (necesario tanto para HMAC como para JSON)
    body_bytes = await request.body()

    sig_ok, motivo_sig = verificar_webhook_signature(body_bytes, request.headers)
    if not sig_ok:
        logger.warning(f"Webhook OpenPay firma inválida: {motivo_sig}")
        return JSONResponse({"received": True, "processed": False, "reason": "signature-invalid"})

    # 3. Parsear payload
    try:
        data = json.loads(body_bytes)
    except json.JSONDecodeError:
        logger.error("OpenPay webhook: body no es JSON válido")
        raise HTTPException(status_code=400, detail="Invalid JSON")

    event_type = data.get("type", "")
    # Verificación de webhook por OpenPay
    if event_type == "verification":
        code = data.get("verification_code", "")
        logger.info(f"OpenPay webhook verificado: {code}")
        return JSONResponse({"verification_code": code})
    

    # Solo procesar pagos completados
    if event_type != "charge.succeeded":
        return JSONResponse({"received": True, "processed": False})

    transaction = data.get("transaction", {})
    tx_id       = transaction.get("id", "")
    order_id    = transaction.get("order_id", "")
    monto       = float(transaction.get("amount", 0))
    status_op   = transaction.get("status", "")

    if not tx_id or status_op != "completed":
        return JSONResponse({"received": True, "processed": False})

    # ── Verificar el cargo directamente con OpenPay (seguridad) ──
    try:
        cargo_verificado = await consultar_cargo(tx_id)
        if cargo_verificado.get("status") != "completed":
            logger.warning(f"Webhook recibido pero cargo {tx_id} no está completed")
            return JSONResponse({"received": True, "processed": False})
    except OpenPayError as e:
        logger.error(f"No se pudo verificar cargo {tx_id}: {e.message}")
        # Procesamos igual para no perder el pago — quedará en revisión manual
        logger.warning("Procesando sin verificación — revisar manualmente")

    # ── Buscar payment por transaction_id ──────────────────────
    # Búsqueda primaria: por columna openpay_transaction_id
    payment = db.execute(text("""
        SELECT p.id, p.colegiado_id, p.amount, p.status, p.organization_id, p.notes
        FROM payments p
        WHERE p.openpay_transaction_id = :txid
        LIMIT 1
    """), {"txid": tx_id}).fetchone()

    # Fallback A: buscar por tx_id embebido en notes (defensa en profundidad)
    if not payment:
        payment = db.execute(text("""
            SELECT p.id, p.colegiado_id, p.amount, p.status, p.organization_id, p.notes
            FROM payments p
            WHERE p.notes LIKE '{%'
              AND p.notes LIKE :tx_pattern
            LIMIT 1
        """), {"tx_pattern": f"%{tx_id}%"}).fetchone()

        if payment:
            db.execute(text("""
                UPDATE payments
                SET openpay_transaction_id = :tx
                WHERE id = :pid AND openpay_transaction_id IS NULL
            """), {"tx": tx_id, "pid": payment.id})
            logger.info(
                f"[OpenPay webhook] Payment {payment.id} encontrado por notes, "
                f"columna actualizada con tx_id={tx_id}"
            )

    # Fallback B: buscar por order_id en notes (legacy)
    if not payment:
        payment = db.execute(text("""
            SELECT p.id, p.colegiado_id, p.amount, p.status, p.organization_id, p.notes
            FROM payments p
            WHERE p.notes LIKE :order_pattern
            LIMIT 1
        """), {"order_pattern": f"%{order_id}%"}).fetchone()

    if not payment:
        logger.error(f"Webhook OpenPay: no se encontró payment para TX:{tx_id} order:{order_id}")
        # Devolver 200 para que OpenPay no reintente — registrar para revisión manual
        db.execute(text("""
            INSERT INTO openpay_webhooks_pendientes
                (transaction_id, order_id, amount, payload, created_at)
            VALUES (:txid, :oid, :amt, :payload, now())
            ON CONFLICT DO NOTHING
        """), {
            "txid":    tx_id,
            "oid":     order_id,
            "amt":     monto,
            "payload": json.dumps(data),
        })
        db.commit()
        return JSONResponse({"received": True, "processed": False, "note": "payment not found"})

    if payment.status in ("completado", "pagado", "approved"):
        # Ya fue procesado (webhook duplicado)
        return JSONResponse({"received": True, "processed": False, "note": "already processed"})

    # ══════════════════════════════════════════════════════════
    #  RAMA TIENDA PÚBLICA (sin colegiado_id, sin deudas)
    # ══════════════════════════════════════════════════════════
    try:
        notas_payment = json.loads(payment.notes or "{}") if payment.notes else {}
    except Exception:
        notas_payment = {}

    if notas_payment.get("flujo") == "tienda_publica_openpay":
        from app.models import Payment as _Payment, Organization as _Org
        from app.routers.api_tienda import _emitir_cpe_tienda_y_stock

        pay_obj = db.query(_Payment).filter(_Payment.id == payment.id).first()
        org_obj_t = db.query(_Org).filter(_Org.id == payment.organization_id).first()

        if pay_obj and org_obj_t:
            # 1. Marcar approved y commitear ANTES de emitir CPE
            #    (evita race condition: _emitir_cpe_tienda_y_stock lee status desde DB)
            pay_obj.status = "approved"
            try:
                pay_obj.paid_at = datetime.now(timezone.utc)
            except Exception:
                pass
            db.commit()
            # 2. Descontar stock + 3. Emitir CPE sede_id=8 (B800/F800)
            await _emitir_cpe_tienda_y_stock(db, pay_obj, org_obj_t)
            logger.info(f"[OpenPay webhook] Tienda pública procesada payment={pay_obj.id} tx={tx_id}")
            return JSONResponse({"received": True, "processed": True, "flujo": "tienda"})

        logger.error(f"[OpenPay webhook] Tienda: payment u org no encontrados payment={payment.id}")
        return JSONResponse({"received": True, "processed": False, "note": "tienda lookup failed"})

    # ── Marcar payment como pagado ─────────────────────────────
    db.execute(text("""
        UPDATE payments
        SET status = 'pagado',
            paid_at = now(),
            notes = notes || :nota
        WHERE id = :pid
    """), {
        "nota": f" | Confirmado OpenPay {tx_id}",
        "pid":  payment.id,
    })

    # ── Cerrar deudas vinculadas o imputar automáticamente ─────────
    deudas_vinculadas = db.execute(text("""
        SELECT debt_id FROM payment_debts WHERE payment_id = :pid
    """), {"pid": payment.id}).fetchall()

    if deudas_vinculadas:
        # FLUJO A: deudas específicas seleccionadas por el colegiado
        for d in deudas_vinculadas:
            db.execute(text("""
                UPDATE debts
                SET balance = 0,
                    status  = 'pagado',
                    updated_at = now()
                WHERE id = :did AND status IN ('pending', 'partial', 'parcial', 'esperando_pago')
            """), {"did": d.debt_id})
    else:
        # FLUJO B/C: pago libre o cuota inicial — imputar a más antigua primero
        from app.services.deuda_cuotas_service import imputar_pago_a_deudas
        resultado = imputar_pago_a_deudas(
            colegiado_id    = payment.colegiado_id,
            organization_id = payment.organization_id,
            monto_pagado    = float(payment.amount),
            payment_id      = payment.id,
            db              = db,
        )
        logger.info(
            f"Imputación automática: {resultado['deudas_cerradas']} deudas cerradas, "
            f"imputado S/{resultado['monto_imputado']:.2f}, "
            f"sobrante S/{resultado['monto_sobrante']:.2f}"
        )
        # Si hay sobrante, anotarlo en el payment para revisión manual
        if resultado['monto_sobrante'] > 0:
            db.execute(text("""
                UPDATE payments SET notes = notes || :nota WHERE id = :pid
            """), {
                "nota": f" | Sobrante S/{resultado['monto_sobrante']:.2f} pendiente de imputar",
                "pid":  payment.id,
            })

    # ── Recalcular habilidad del colegiado ──────────────────────
    # Verificar si ya no tiene deudas pendientes y actualizar condicion
    from app.services.evaluar_habilidad import evaluar_habilidad
    from app.services.deuda_cuotas_service import calcular_deuda_total as _svc_deuda

    deuda_info = _svc_deuda(payment.colegiado_id, payment.organization_id, db)
    col_obj = db.execute(text("SELECT * FROM colegiados WHERE id = :cid"),
        {"cid": payment.colegiado_id}).fetchone()
    org_obj = db.execute(text("SELECT * FROM organizations WHERE id = :oid"),
        {"oid": payment.organization_id}).fetchone()

    eval_hab = evaluar_habilidad(deuda_info, dict(org_obj._mapping), col_obj)
    if not eval_hab.debe_inhabilitar:
        db.execute(text("""
            UPDATE colegiados SET condicion = 'habil'
            WHERE id = :cid AND condicion = 'inhabil'
        """), {"cid": payment.colegiado_id})
        # SQL directo: la marca de aportes a la Junta no se entera sola (aditivo, nunca lanza).
        from app.services.aportes_marca_service import sincronizar_marca_aportes
        sincronizar_marca_aportes(db, [payment.colegiado_id])
        logger.info(f"Colegiado {payment.colegiado_id} → HÁBIL tras pago OpenPay")

    """
PATCH: app/routers/openpay.py
==============================
Buscar este bloque en el webhook (al final, antes del return):

    db.commit()
    logger.info(f"✅ Pago OpenPay procesado: payment={payment.id} tx={tx_id} monto={monto}")
    return JSONResponse({"received": True, "processed": True})

Reemplazar por el bloque completo de abajo.
"""

# ── REEMPLAZAR desde db.commit() hasta el return ──────────────────────────────

    db.commit()
    logger.info(f"✅ Pago OpenPay procesado: payment={payment.id} tx={tx_id} monto={monto}")

    # ── Emitir comprobante electrónico ────────────────────────────────────────
    # Solo si el colegiado solicitó comprobante al iniciar el pago.
    # Los datos de facturación se leen desde payment.notes (guardados en /iniciar).
    try:
        import json as _json
        notas = {}
        try:
            # payment.notes puede ser string JSON o texto libre
            raw_notes = db.execute(
                text("SELECT notes FROM payments WHERE id = :pid"),
                {"pid": payment.id}
            ).scalar()
            if raw_notes and raw_notes.strip().startswith("{"):
                notas = _json.loads(raw_notes)
        except Exception:
            pass

        tipo_comp = notas.get("tipo_comprobante")  # 'boleta' | 'factura' | None
        # Red de seguridad: pago de colegiado sin tipo → Boleta por defecto.
        # Garantiza que ningún pago confirmado quede sin comprobante.
        if not tipo_comp and payment.colegiado_id:
            tipo_comp = "boleta"

        if tipo_comp in ("boleta", "factura"):
            from app.services.facturacion import FacturacionService
            svc = FacturacionService(db, payment.organization_id)

            if svc.esta_configurado():
                tipo_doc     = "01" if tipo_comp == "factura" else "03"
                forzar_datos = None

                if tipo_comp == "factura":
                    ruc  = notas.get("factura_ruc")
                    rs   = notas.get("factura_razon_social") or "CLIENTE"
                    dire = notas.get("factura_direccion") or ""
                    if ruc:
                        forzar_datos = {
                            "tipo_doc":  "6",
                            "num_doc":   ruc,
                            "nombre":    rs,
                            "direccion": dire,
                            "email":     None,
                        }

                resultado_comp = await svc.emitir_comprobante_por_pago(
                    payment.id,
                    tipo                 = tipo_doc,
                    sede_id              = "8",          # B800/F800 (canal web)
                    forzar_datos_cliente = forzar_datos,
                )

                if resultado_comp.get("success"):
                    logger.info(
                        f"[OpenPay webhook] Comprobante emitido: "
                        f"{resultado_comp.get('numero_formato')} "
                        f"pdf={resultado_comp.get('pdf_url')}"
                    )
                else:
                    logger.warning(
                        f"[OpenPay webhook] Comprobante no emitido: "
                        f"{resultado_comp.get('error')}"
                    )
        else:
            logger.debug(
                f"[OpenPay webhook] payment={payment.id} sin solicitud de comprobante"
            )

    except Exception as e:
        # Error en facturación no revierte el pago — solo se registra
        logger.error(
            f"[OpenPay webhook] Error emitiendo comprobante payment={payment.id}: {e}",
            exc_info=True
        )

    # ── zClaude-97o Hook 6.2: notificación push de pago web (rama colegiado) ──
    # No bloquea el webhook: cualquier fallo se traga en el except.
    # `payment` es un Row de SQL crudo (sin relaciones ORM); se consulta el
    # colegiado por payment.colegiado_id para nombre/matrícula/user_id.
    try:
        from app.services.notif_service import disparar_evento
        col_notif = db.execute(text("""
            SELECT c.id, c.apellidos_nombres, c.codigo_matricula, m.user_id
            FROM colegiados c
            LEFT JOIN members m ON m.id = c.member_id
            WHERE c.id = :cid
        """), {"cid": payment.colegiado_id}).fetchone()
        _extra_ids = [col_notif.user_id] if (col_notif and col_notif.user_id) else []
        _conceptos = notas_payment.get("conceptos") if isinstance(notas_payment, dict) else None
        disparar_evento(
            db=db,
            organization_id=payment.organization_id,
            evento_tipo="pago_web",
            audiencia="categoria:pagos",
            payload={
                "colegiado_id": payment.colegiado_id,
                "colegiado_nombre": (col_notif.apellidos_nombres if col_notif else None) or "Colegiado",
                "matricula": (col_notif.codigo_matricula if col_notif else None) or "—",
                "monto": float(payment.amount),
                "conceptos": _conceptos or "Pago web",
                "url_detalle": f"/admin/pagos/{payment.id}",
            },
            actor_user_id=None,
            destinatarios_extra_ids=_extra_ids,
        )
        db.commit()
    except Exception as e:
        logger.warning(f"[notif] Error disparando pago_web: {e}")

    return JSONResponse({"received": True, "processed": True})


# ══════════════════════════════════════════════════════════════
# 3. PÁGINA DE RESULTADO
#    OpenPay redirige aquí después del checkout
# ══════════════════════════════════════════════════════════════
@router.get("/portal/pago-resultado", response_class=HTMLResponse)
async def portal_pago_resultado(
    request: Request,
    colegiado: int = None,
    deudas: str = "",
    db: Session = Depends(get_db),
    current_member: Member = Depends(get_current_member),
):
    """
    Página intermedia de espera/confirmación.
    OpenPay redirige aquí después del checkout.
    El pago real se confirma vía webhook — esta página
    muestra estado y refresca automáticamente.
    """
    from app.models import Colegiado
    col = db.query(Colegiado).filter(
        Colegiado.member_id == current_member.id
    ).first()

    # Buscar el último payment pendiente
    ultimo_pago = db.execute(text("""
        SELECT id, amount, status, openpay_transaction_id, created_at
        FROM payments
        WHERE colegiado_id = :cid
          AND payment_method = 'openpay'
        ORDER BY created_at DESC
        LIMIT 1
    """), {"cid": col.id if col else 0}).fetchone()

    return templates.TemplateResponse("pages/portal/pago_resultado.html", {
        "request":    request,
        "user":       current_member,
        "col":        col,
        "pago":       ultimo_pago,
        "org":        getattr(request.state, "org", {}),
    })


"""
PATCH 2: app/routers/openpay.py
================================
Añadir este endpoint AL FINAL del router, después de portal_pago_resultado.
Es la página de resultado para pagos públicos (sin login).
"""

@router.get("/pagos/resultado", response_class=HTMLResponse)
async def pago_resultado_publico(
    request: Request,
    payment: int = None,
    db: Session = Depends(get_db),
):
    """
    Página de resultado post-OpenPay para pagos públicos (sin login).
    OpenPay redirige aquí tras el checkout.
    Muestra estado y refresca automáticamente cada 5s hasta confirmar.
    """
    from sqlalchemy import text

    org = request.state.org
    pago = None

    if payment and _t22_acceso_pago(request, db, payment, org):   # tanda 22
        pago = db.execute(text("""
            SELECT p.id, p.amount, p.status, p.openpay_transaction_id,
                   c.apellidos_nombres, c.codigo_matricula
            FROM payments p
            JOIN colegiados c ON c.id = p.colegiado_id
            WHERE p.id = :pid
              AND p.organization_id = :oid
        """), {"pid": payment, "oid": org["id"] if org else 0}).fetchone()

    resp = templates.TemplateResponse("partials/pago_resultado_publico.html", {
        "request": request,
        "pago":    pago,
        "org":     org or {},
    })
    return _t22_poner_cookie(resp, request, payment, org) if pago else resp   # tanda 22


# ── Endpoint 1: consulta estado en BD (para el polling JS) ──
@router.get("/pagos/resultado/estado")
async def consultar_estado_pago(
    payment: int,
    request: Request,
    db: Session = Depends(get_db),
):
    """Consulta rápida del estado de un payment en BD."""
    from sqlalchemy import text
    org = request.state.org
    if not _t22_acceso_pago(request, db, payment, org):   # tanda 22
        return JSONResponse({"status": "not_found"}, status_code=404)
    row = db.execute(text("""
        SELECT status FROM payments
        WHERE id = :pid AND organization_id = :oid
    """), {"pid": payment, "oid": org["id"] if org else 0}).fetchone()

    if not row:
        return JSONResponse({"status": "not_found"}, status_code=404)
    return JSONResponse({"status": row.status})


# ── Endpoint 1b: consulta info del comprobante emitido (polling JS) ──
@router.get("/pagos/resultado/comprobante")
async def consultar_comprobante_de_pago(
    payment: int,
    request: Request,
    db: Session = Depends(get_db),
):
    """
    Consulta si existe comprobante emitido para un payment, y devuelve
    info para la página de gracias (PDF, XML, número formato SUNAT).

    Si el payment existe pero el comprobante aún no se ha emitido,
    devuelve {"comprobante": null} — el cliente debe seguir haciendo polling.
    """
    from sqlalchemy import text
    org = request.state.org
    if not _t22_acceso_pago(request, db, payment, org):   # tanda 22
        return JSONResponse({"error": "payment_not_found"}, status_code=404)

    payment_row = db.execute(text("""
        SELECT id, status
        FROM payments
        WHERE id = :pid AND organization_id = :oid
    """), {"pid": payment, "oid": org["id"] if org else 0}).fetchone()

    if not payment_row:
        return JSONResponse({"error": "payment_not_found"}, status_code=404)

    comp_row = db.execute(text("""
        SELECT id, serie, numero, status, tipo, total,
               pdf_url, xml_url, cdr_url,
               sunat_response_description, sunat_response_code
        FROM comprobantes
        WHERE payment_id = :pid
        ORDER BY id DESC
        LIMIT 1
    """), {"pid": payment}).fetchone()

    if not comp_row:
        return JSONResponse({
            "payment_id":     payment,
            "payment_status": payment_row.status,
            "comprobante":    None,
        })

    tipo_label = ("Factura" if comp_row.tipo == "01" else
                  "Boleta"  if comp_row.tipo == "03" else
                  "Comprobante")

    _t22_t = _t22_firma_pago(payment, _t22_org_id(org))   # tanda 22: los enlaces PDF/XML llevan la firma
    _t22_q = f"?t={_t22_t}" if _t22_t else ""
    try:
        numero_formato = f"{comp_row.serie}-{str(comp_row.numero).zfill(8)}"
    except Exception:
        numero_formato = f"{comp_row.serie or ''}-{comp_row.numero or ''}"

    return JSONResponse({
        "payment_id":     payment,
        "payment_status": payment_row.status,
        "comprobante": {
            "id":              comp_row.id,
            "serie":           comp_row.serie,
            "numero":          comp_row.numero,
            "numero_formato":  numero_formato,
            "tipo":            comp_row.tipo,
            "tipo_label":      tipo_label,
            "status":          comp_row.status,
            "total":           float(comp_row.total) if comp_row.total is not None else None,
            # URLs públicas: usamos proxy interno porque Facturalo exige headers
            # x-api-key / x-api-secret que no se pueden enviar desde un click público.
            "pdf_url":         f"/comprobantes/payment/{payment}/pdf{_t22_q}" if comp_row.pdf_url else None,
            "xml_url":         f"/comprobantes/payment/{payment}/xml{_t22_q}" if comp_row.xml_url else None,
            "cdr_url":         comp_row.cdr_url,
            "mensaje_sunat":   comp_row.sunat_response_description,
            "codigo_sunat":    comp_row.sunat_response_code,
        }
    })


# ── Endpoints proxy: PDF/XML del comprobante (zClaude-87 FIX 3) ──────
#  Facturalo exige headers X-API-Key / X-API-Secret. Credenciales se leen
#  desde la tabla configuracion_facturacion (no env vars) — mismo patrón
#  que app/services/facturacion.py:506-507.
async def _proxy_facturalo_archivo(
    payment_id: int,
    db: Session,
    campo: str,           # 'pdf_url' | 'xml_url'
    media_type: str,
    extension: str,
):
    from fastapi.responses import StreamingResponse
    from app.models import ConfiguracionFacturacion
    import httpx

    row = db.execute(text(f"""
        SELECT c.serie, c.numero, c.{campo} AS url, c.organization_id
        FROM comprobantes c
        WHERE c.payment_id = :pid
        ORDER BY c.id DESC
        LIMIT 1
    """), {"pid": payment_id}).fetchone()

    if not row or not row.url:
        raise HTTPException(status_code=404, detail="Comprobante no encontrado")

    config = db.query(ConfiguracionFacturacion).filter(
        ConfiguracionFacturacion.organization_id == row.organization_id,
        ConfiguracionFacturacion.activo == True,
    ).first()
    if not config or not config.facturalo_token:
        raise HTTPException(status_code=500, detail="Configuración Facturalo no encontrada")

    headers = {
        "X-API-Key":    config.facturalo_token,
        "X-API-Secret": config.facturalo_secret,
    }

    try:
        async with httpx.AsyncClient(timeout=30) as client:
            r = await client.get(row.url, headers=headers)
    except httpx.RequestError as e:
        raise HTTPException(status_code=502, detail=f"Facturalo: {e}")

    if r.status_code != 200:
        raise HTTPException(status_code=502, detail=f"Facturalo: HTTP {r.status_code}")

    try:
        numero_str = str(row.numero).zfill(8) if row.numero is not None else "00000000"
    except Exception:
        numero_str = str(row.numero or "00000000")
    filename = f"{row.serie or 'CPE'}-{numero_str}.{extension}"

    return StreamingResponse(
        iter([r.content]),
        media_type=media_type,
        headers={"Content-Disposition": f'inline; filename="{filename}"'},
    )


@router.get("/comprobantes/payment/{payment_id}/pdf")
async def proxy_pdf_comprobante(
    payment_id: int,
    request: Request,
    db: Session = Depends(get_db),
):
    """Sirve el PDF del comprobante asociado a un payment vía proxy a Facturalo."""
    if not _t22_acceso_pago(request, db, payment_id, getattr(request.state, "org", None)):   # tanda 22
        raise HTTPException(status_code=404, detail="Comprobante no encontrado")
    return await _proxy_facturalo_archivo(payment_id, db, "pdf_url", "application/pdf", "pdf")


@router.get("/comprobantes/payment/{payment_id}/xml")
async def proxy_xml_comprobante(
    payment_id: int,
    request: Request,
    db: Session = Depends(get_db),
):
    """Sirve el XML del comprobante asociado a un payment vía proxy a Facturalo."""
    if not _t22_acceso_pago(request, db, payment_id, getattr(request.state, "org", None)):   # tanda 22
        raise HTTPException(status_code=404, detail="Comprobante no encontrado")
    return await _proxy_facturalo_archivo(payment_id, db, "xml_url", "application/xml", "xml")


# ── Endpoint 2: consultar OpenPay directamente (fallback webhook) ──
@router.get("/pagos/openpay/consultar/{payment_id}")
async def consultar_openpay_directo(
    payment_id: int,
    request:    Request,
    db:         Session = Depends(get_db),
):
    """
    Consulta el estado real del cargo en OpenPay (GET al charge).
    Recomendación explícita del equipo OpenPay como fallback del webhook.
    Si OpenPay dice 'completed' pero BD no lo tiene → procesar ahora.
    """
    from sqlalchemy import text
    import httpx, base64

    org     = request.state.org
    if not _t22_acceso_pago(request, db, payment_id, org):   # tanda 22
        return JSONResponse({"status": "not_found"}, status_code=404)
    payment = db.execute(text("""
        SELECT id, status, openpay_transaction_id, colegiado_id, organization_id, amount
        FROM payments
        WHERE id = :pid AND organization_id = :oid
    """), {"pid": payment_id, "oid": org["id"] if org else 0}).fetchone()

    if not payment:
        return JSONResponse({"status": "not_found"}, status_code=404)

    # Si ya está pagado en BD, devolver directo
    if payment.status == "pagado":
        return JSONResponse({"status": "pagado"})

    tx_id = payment.openpay_transaction_id
    if not tx_id:
        return JSONResponse({"status": payment.status})

    # Consultar directamente a OpenPay (URL centralizada en openpay_service)
    try:
        from app.services.openpay_service import get_openpay_base_url, OPENPAY_SK
        creds = base64.b64encode(f"{OPENPAY_SK}:".encode()).decode()
        url   = f"{get_openpay_base_url()}/charges/{tx_id}"

        async with httpx.AsyncClient(timeout=10) as client:
            r    = await client.get(url, headers={"Authorization": f"Basic {creds}"})
            data = r.json()

        estado_op = data.get("status", "")
        logger.info(f"[ConsultaOpenPay] payment={payment_id} tx={tx_id} estado={estado_op}")

        # Si OpenPay dice completed pero BD no lo tiene → procesar
        if estado_op == "completed" and payment.status != "pagado":
            logger.warning(f"[ConsultaOpenPay] Webhook no llegó — procesando payment={payment_id}")

            db.execute(text("""
                UPDATE payments SET status = 'pagado', paid_at = NOW()
                WHERE id = :pid
            """), {"pid": payment_id})
            db.commit()

            # ── Imputar a deudas — igual que el webhook ──────────
            from app.services.deuda_cuotas_service import imputar_pago_a_deudas
            resultado = imputar_pago_a_deudas(
                colegiado_id    = payment.colegiado_id,
                organization_id = payment.organization_id,
                monto_pagado    = float(payment.amount),
                payment_id      = payment_id,
                db              = db,
            )
            logger.info(
                f"[ConsultaOpenPay] Imputación: "
                f"{resultado['deudas_cerradas']} deudas cerradas, "
                f"S/{resultado['monto_imputado']:.2f} imputado, "
                f"sobrante S/{resultado['monto_sobrante']:.2f}"
            )

            # ── Recalcular habilidad ──────────────────────────────
            try:
                from app.services.evaluar_habilidad import evaluar_habilidad
                from app.services.deuda_cuotas_service import calcular_deuda_total
                from app.models import Colegiado, Organization

                col_obj = db.query(Colegiado).filter(
                    Colegiado.id == payment.colegiado_id
                ).first()
                org_obj = db.query(Organization).filter(
                    Organization.id == payment.organization_id
                ).first()

                if col_obj and org_obj:
                    deuda_info = calcular_deuda_total(col_obj.id, org_obj.id, db)
                    eval_hab   = evaluar_habilidad(deuda_info, dict(org_obj.__dict__), col_obj)
                    if not eval_hab.debe_inhabilitar:
                        db.execute(text("""
                            UPDATE colegiados SET condicion = 'habil'
                            WHERE id = :cid AND condicion = 'inhabil'
                        """), {"cid": payment.colegiado_id})
                        # SQL directo: sincronizar la marca de aportes (aditivo, nunca lanza).
                        from app.services.aportes_marca_service import sincronizar_marca_aportes
                        sincronizar_marca_aportes(db, [payment.colegiado_id])
                        db.commit()
                        logger.info(f"[ConsultaOpenPay] Colegiado {payment.colegiado_id} → HÁBIL")
            except Exception as e:
                logger.error(f"[ConsultaOpenPay] Error recalculando habilidad: {e}")

            return JSONResponse({"status": "pagado", "fuente": "consulta_directa"})

        return JSONResponse({"status": payment.status, "openpay_estado": estado_op})

    except Exception as e:
        logger.error(f"[ConsultaOpenPay] Error: {e}")
        return JSONResponse({"status": payment.status})


# CAMBIAR TEMPORALMENTE en app/routers/openpay.py:

@router.get("/pagos/openpay/webhook")
async def webhook_verificar(
    request: Request,
    verification_code: str = None,
):
    # LOG TEMPORAL — ver qué envía OpenPay
    logger.info(f"Webhook GET params: {dict(request.query_params)}")
    
    if verification_code:
        return PlainTextResponse(verification_code)
    # Si viene con otro nombre, devolver el primer valor que haya
    params = dict(request.query_params)
    if params:
        primer_valor = list(params.values())[0]
        return PlainTextResponse(primer_valor)
    return PlainTextResponse("ok")


@router.get("/debug/openpay-base")
def debug_openpay_base():
    from app.services.openpay_service import get_openpay_base_url
    return {"base_url": get_openpay_base_url()}