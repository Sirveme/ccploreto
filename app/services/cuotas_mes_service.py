"""
app/services/cuotas_mes_service.py — Tanda 52 (E3 «Pagar lo que sea»): Caja cobra CUALQUIER mes y año de cuota ordinaria.

Qué hace
  · situacion_anio(): para un colegiado y un año, el estado de los 12 meses (para la pantalla de Caja):
      pagada · pendiente · parcial · por_crear · gracia · en_plan · en_pago · pronto_pago · no_exigible · anulada
    y si el año se puede cobrar (no a vitalicios, retirados, fallecidos, suspendidos ni de baja; no si el año está
    registrado como cuota ANUAL; no antes de 2020 ni más de 10 años adelante). Aviso (no bloqueo) si el año es lejano.
  · resolver_item(): dentro del MISMO cobro de Caja (/api/caja/cobrar), convierte «año + mes» en una deuda concreta:
      si la cuota existe y se puede cobrar, la devuelve; si no existe, la CREA (sin commit). caja.py hace un único
      commit al final: si el cobro falla, la cuota creada tampoco queda (operación atómica).
  · Precio: catálogo vigente (CUOT-ORD, hoy S/ 20). Un mes nuevo se cobra completo (no se crea para pagar a cuenta).
  · Auditoría (audit_log_finanzas): «cuota_creada_caja» por cada mes creado, con el precio y quién cobró.
  · «Hábil hasta» y revisión de habilidad: los hace caja.py con la función única de la tanda 51 (habilidad_hasta).

Conflictos (nunca se rechaza en silencio; el mensaje va a la pantalla de Caja)
  · Pago en curso (OpenPay < 72 h o voucher en revisión) sobre ese mes → no se cobra: evitaría cobrar dos veces.
  · Pago parcial → se cobra el SALDO de esa cuota (puede ser a cuenta, como cualquier deuda).
  · Paquete de Pronto Pago preparado (cuotas al precio con descuento, aún sin pagar) → decisión de Duilio (10-dic-2026):
    al cobrar un mes suelto, el paquete se LIBERA en el acto (mismo cobro) y el mes se cobra a precio normal; queda en
    Auditoría («pronto_pago_liberado»). Si alguna cuota del paquete tiene un pago en línea en curso, NO se libera.
  · Cuota en un plan de fraccionamiento → se paga con las cuotas del plan.
  · Pronto Pago vigente para ese año → aviso con el precio del paquete (no bloquea: el colegiado decide).
"""
from __future__ import annotations

import logging
from calendar import monthrange
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import text
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

TZ_LIMA = timezone(timedelta(hours=-5))
MESES = ['', 'Enero', 'Febrero', 'Marzo', 'Abril', 'Mayo', 'Junio',
         'Julio', 'Agosto', 'Septiembre', 'Octubre', 'Noviembre', 'Diciembre']
ORIGEN = "caja_pagar_meses"
LOTE = "CAJA-MES-%d"
ACC_CREADA = "cuota_creada_caja"
ANIO_MIN = 2020                 # hasta 2019: Acuerdo 007-2026 (condonación) — no se crean cuotas de esos años
ANIOS_MAX_ADELANTE = 10         # tope duro (evita un año mal escrito)
ANIOS_LEJANO = 1                # más allá del año siguiente → aviso
NO_COBRAR = {"vitalicio", "retirado", "fallecido", "suspendido", "baja"}
PAGADA = ("paid", "pagado")
ANULADA = ("annulled", "cancelled", "anulado", "anulada")
NO_EXIGIBLE = ("condonada", "exonerada", "justificada", "compensada")
SELECCIONABLES = ("pendiente", "parcial", "por_crear", "pronto_pago")

TEXTO_ESTADO = {
    "pagada": "Pagada",
    "pendiente": "Pendiente",
    "parcial": "Pago parcial: se cobra el saldo",
    "por_crear": "Se crea al cobrar",
    "gracia": "En período de gracia (no paga)",
    "en_plan": "En plan de fraccionamiento: se paga con las cuotas del plan",
    "en_pago": "Hay un pago en línea en curso o en revisión: espere a que se confirme o venza",
    "pronto_pago": "Está en un paquete de Pronto Pago preparado: al cobrarlo suelto se libera el paquete y se cobra a precio normal",
    "no_exigible": "No se cobra (condonada, exonerada o compensada)",
    "anulada": "Cuota anulada: regularícela en Secretaría",
}


def hoy_lima() -> date:
    return datetime.now(TZ_LIMA).date()


def precio_cuota(db: Session, org_id: int):
    """(concepto CUOT-ORD activo, precio). Sin concepto → (None, 0)."""
    from app.models import ConceptoCobro
    c = db.query(ConceptoCobro).filter(ConceptoCobro.organization_id == org_id, ConceptoCobro.codigo == "CUOT-ORD",
                                       ConceptoCobro.activo == True).first()  # noqa: E712
    return c, (float(c.monto_base or 0) if c else 0.0)


def aviso_anio(anio: int, hoy: date = None):
    hoy = hoy or hoy_lima()
    if anio > hoy.year + ANIOS_LEJANO:
        return ("%d está a %d años: revise que el año sea el correcto antes de cobrar." % (anio, anio - hoy.year))
    return None


def _primer_mes(colegiado, anio: int):
    """Primer mes que paga en `anio` (gracia: 3 meses calendario contando el de inscripción). None = ninguno."""
    fc = getattr(colegiado, "fecha_colegiatura", None)
    if not fc:
        return 1
    if hasattr(fc, "date"):
        fc = fc.date()
    m = fc.month + 3
    y = fc.year + (m - 1) // 12
    m = (m - 1) % 12 + 1
    if y < anio:
        return 1
    if y > anio:
        return None
    return m


def _pago_en_curso(db: Session, debt_id: int):
    """Pago en línea en curso (< 72 h) o voucher en revisión sobre la deuda. Devuelve la fecha o None."""
    try:
        from app.services.pronto_pago_service import PAGOS_EN_CURSO, HORAS_OPENPAY
    except Exception:
        PAGOS_EN_CURSO, HORAS_OPENPAY = ("esperando_pago", "pendiente_openpay"), 72
    ahora = datetime.now(timezone.utc)
    for p in db.execute(text("""
            SELECT p.status, p.created_at FROM payment_debts pd JOIN payments p ON p.id = pd.payment_id
            WHERE pd.debt_id = :d"""), {"d": debt_id}).fetchall():
        st = (p.status or "").lower()
        c = p.created_at
        if c is not None and c.tzinfo is None:
            c = c.replace(tzinfo=timezone.utc)
        if st in ("review", "pending"):
            return c
        if st in PAGOS_EN_CURSO and c is not None and ahora - c < timedelta(hours=HORAS_OPENPAY):
            return c
    return None


def _anual(db: Session, colegiado_id: int, anio: int):
    """Registro de cuota ANUAL del año (periodo 'AAAA', importado del Excel) que no esté anulado y tenga monto."""
    return db.execute(text("""
        SELECT id, status, estado_gestion, amount FROM debts
        WHERE colegiado_id = :c AND debt_type = 'cuota_ordinaria' AND periodo = :p
          AND COALESCE(status, '') NOT IN ('annulled', 'cancelled') AND COALESCE(estado_gestion, '') <> 'anulada'
          AND COALESCE(amount, 0) > 0
        ORDER BY id LIMIT 1"""), {"c": colegiado_id, "p": str(anio)}).first()


def _deudas_mes(db: Session, colegiado_id: int, periodo: str, concepto_id):
    from app.models_debt_management import Debt
    q = db.query(Debt).filter(Debt.colegiado_id == colegiado_id, Debt.periodo == periodo)
    q = q.filter((Debt.debt_type == "cuota_ordinaria") | (Debt.concepto_cobro_id == concepto_id)) if concepto_id \
        else q.filter(Debt.debt_type == "cuota_ordinaria")
    return q.order_by(Debt.id).all()


def estado_mes(db: Session, colegiado, anio: int, mes: int, concepto_id=None, primer=-1) -> dict:
    """Estado de UN mes. deuda = la deuda viva que se cobraría (si existe)."""
    try:
        from app.services.pronto_pago_service import leer_marca, ESTADO_PREPARADA
    except Exception:
        leer_marca, ESTADO_PREPARADA = (lambda n: None), "pronto_pago"
    per = "%d-%02d" % (anio, mes)
    r = {"mes": mes, "periodo": per, "etiqueta": "%s %d" % (MESES[mes], anio), "estado": None, "deuda_id": None,
         "saldo": None, "deuda": None}
    if primer == -1:
        primer = _primer_mes(colegiado, anio)
    ds = _deudas_mes(db, colegiado.id, per, concepto_id)
    vivas = [d for d in ds if (d.status or "") not in ANULADA and (d.estado_gestion or "") != "anulada"
             and not getattr(d, "anulada_at", None)]
    if any((d.status or "") in PAGADA for d in vivas):
        r["estado"] = "pagada"
    elif vivas:
        d = vivas[0]
        r["deuda_id"], r["deuda"] = d.id, d
        r["saldo"] = float(d.balance if d.status == "partial" else d.amount or 0)
        eg = (d.estado_gestion or "vigente")
        if getattr(d, "fraccionamiento_id", None) or eg == "fraccionada" or (d.status or "") == "fraccionada":
            r["estado"] = "en_plan"
        elif eg in NO_EXIGIBLE:
            r["estado"] = "no_exigible"
        elif _pago_en_curso(db, d.id) is not None:          # primero: un pago en línea en curso SIEMPRE bloquea
            r["estado"] = "en_pago"
        elif leer_marca(d.notes) is not None or eg == ESTADO_PREPARADA:
            r["estado"] = "pronto_pago"
        elif d.status == "partial":
            r["estado"] = "parcial"
        elif eg in ("vigente", "en_cobranza", "") and (d.status or "") == "pending":
            r["estado"] = "pendiente"
        else:
            r["estado"] = "no_exigible"
    elif ds:
        r["estado"] = "anulada"
    elif primer is None or mes < primer:
        r["estado"] = "gracia"
    else:
        r["estado"] = "por_crear"
    r["texto"] = TEXTO_ESTADO.get(r["estado"], r["estado"])
    r["seleccionable"] = r["estado"] in SELECCIONABLES
    return r


def motivo_no_cobrable(db: Session, colegiado, anio: int, hoy: date = None):
    """None si el año se puede cobrar a este colegiado; si no, el mensaje para Caja."""
    hoy = hoy or hoy_lima()
    if colegiado is None:
        return "Busque primero al colegiado."
    cond = (colegiado.condicion or "").lower()
    if cond in NO_COBRAR:
        return ("Los vitalicios no pagan cuotas ordinarias." if cond == "vitalicio"
                else "A un colegiado en condición «%s» no se le cobran cuotas ordinarias." % colegiado.condicion)
    if anio < ANIO_MIN:
        return "Las cuotas hasta 2019 no se crean en Caja (Acuerdo 007-2026). Si figura una deuda, cóbrela de la lista."
    if anio > hoy.year + ANIOS_MAX_ADELANTE:
        return "Se puede adelantar hasta %d." % (hoy.year + ANIOS_MAX_ADELANTE)
    an = _anual(db, colegiado.id, anio)
    if an is not None:
        return ("El año %d está registrado como cuota anual (%s). Revíselo en Secretaría antes de cobrar meses sueltos; "
                "si está pendiente, cóbrelo desde la lista de deudas." % (anio, "pagada" if (an.status or "") in PAGADA
                                                                            else "pendiente"))
    return None


def situacion_anio(db: Session, colegiado, anio: int, hoy: date = None) -> dict:
    """Lo que ve Caja en «Pagar meses»."""
    hoy = hoy or hoy_lima()
    org_id = getattr(colegiado, "organization_id", None) or 1
    concepto, precio = precio_cuota(db, org_id)
    out = {"colegiado_id": colegiado.id, "anio": anio, "precio": precio, "disponible": False, "motivo": None,
           "aviso": aviso_anio(anio, hoy), "meses": [], "pronto_pago": None, "anio_actual": hoy.year}
    if not concepto or precio <= 0:
        out["motivo"] = "No se encontró la cuota ordinaria (CUOT-ORD) activa en el catálogo."
        return out
    m = motivo_no_cobrable(db, colegiado, anio, hoy)
    if m:
        out["motivo"] = m
        return out
    primer = _primer_mes(colegiado, anio)
    for mes in range(1, 13):
        e = estado_mes(db, colegiado, anio, mes, concepto.id, primer)
        e.pop("deuda", None)
        if e["estado"] in ("por_crear", "pronto_pago"):
            e["saldo"] = precio
        out["meses"].append(e)
    out["disponible"] = any(x["seleccionable"] for x in out["meses"])
    if not out["disponible"]:
        out["motivo"] = "No quedan meses de %d por cobrar a este colegiado." % anio
    # Pronto Pago vigente para ese año: aviso con el precio del paquete (no bloquea).
    try:
        from app.services import pronto_pago_service as PP
        e = PP.estado(db, colegiado, org_id)
        if e.get("disponible") and e.get("anio") == anio:
            q = e.get("paquete") or {}
            out["pronto_pago"] = {
                "pct": e.get("pct"), "neto": e.get("neto"), "total": q.get("total"), "cuotas": q.get("cuotas"),
                "aviso": ("Pronto Pago %d vigente: %s%% de descuento%s. Si paga meses sueltos aquí, se cobran a precio "
                          "normal (S/ %.2f) y el paquete de Pronto Pago cubrirá solo los meses que falten.") % (
                    anio, PP._fmt_pct(e.get("pct") or 0),
                    (" pagando todo lo que falta del año: %d cuota(s) por S/ %.2f" % (q.get("cuotas"), q.get("total"))
                     if q else ""), precio)}
    except Exception as ex:      # el aviso nunca impide cobrar
        logger.warning("[pagar meses] no se pudo leer el pronto pago: %s", ex)
    return out


def resolver_item(db: Session, colegiado, anio, mes, monto, *, actor_user_id=None, actor_rol=None, hoy: date = None):
    """Dentro del cobro de Caja: devuelve (deuda, creada). No hace commit. Lanza ValueError con el mensaje para Caja."""
    from app.models_debt_management import Debt
    hoy = hoy or hoy_lima()
    try:
        anio, mes = int(anio), int(mes)
    except (TypeError, ValueError):
        raise ValueError("Indique el año y el mes de la cuota.")
    if not (1 <= mes <= 12):
        raise ValueError("Mes no válido.")
    etiqueta = "%s %d" % (MESES[mes], anio)
    m = motivo_no_cobrable(db, colegiado, anio, hoy)
    if m:
        raise ValueError(m)
    org_id = getattr(colegiado, "organization_id", None) or 1
    concepto, precio = precio_cuota(db, org_id)
    if not concepto or precio <= 0:
        raise ValueError("No se encontró la cuota ordinaria (CUOT-ORD) activa en el catálogo.")
    # Bloqueo por colegiado: dos cobros simultáneos del mismo colegiado no crean la misma cuota dos veces
    # (la base no tiene la restricción única de deudas).
    db.execute(text("SELECT id FROM colegiados WHERE id = :c FOR UPDATE"), {"c": colegiado.id})
    e = estado_mes(db, colegiado, anio, mes, concepto.id)
    if e["estado"] == "pronto_pago":
        liberar_paquete(db, colegiado, anio, e["etiqueta"], actor_user_id=actor_user_id, actor_rol=actor_rol)
        e = estado_mes(db, colegiado, anio, mes, concepto.id)
        if e["estado"] == "pronto_pago":
            raise ValueError("%s: no se pudo liberar el paquete de Pronto Pago (tiene un pago en curso)." % etiqueta)
    if e["estado"] in ("pendiente", "parcial"):
        return e["deuda"], False
    if e["estado"] != "por_crear":
        raise ValueError("%s: %s." % (etiqueta, e["texto"]))
    try:
        monto = float(monto or 0)
    except (TypeError, ValueError):
        monto = 0.0
    if monto and abs(monto - precio) > 0.01:
        raise ValueError("%s es un mes nuevo: se cobra completo (S/ %.2f). Para pagar a cuenta, use una cuota que ya "
                         "figure en la lista de deudas." % (etiqueta, precio))
    ultimo = monthrange(anio, mes)[1]
    d = Debt(organization_id=org_id, colegiado_id=colegiado.id, member_id=colegiado.member_id,
             concepto_cobro_id=concepto.id, concept="Cuota Ordinaria %s" % etiqueta, periodo=e["periodo"],
             period_label=etiqueta, debt_type="cuota_ordinaria", amount=precio, balance=precio, status="pending",
             estado_gestion="vigente", fecha_generacion=hoy,
             due_date=datetime(anio, mes, min(28, ultimo), 23, 59, 59, tzinfo=timezone.utc),
             origen=ORIGEN, lote_migracion=LOTE % anio, created_by=actor_user_id)
    db.add(d)
    db.flush()
    try:
        from app.services.pronto_pago_service import auditar
        auditar(db, accion=ACC_CREADA, colegiado=colegiado, monto=precio, actor_id=actor_user_id, actor_rol=actor_rol,
                detalle={"deuda_id": d.id, "periodo": e["periodo"], "precio": precio, "canal": "caja",
                         "aviso_anio": aviso_anio(anio, hoy),
                         "leyenda": "Caja creó la cuota %s para cobrarla en el mismo cobro" % etiqueta})
    except Exception as ex:
        logger.error("[pagar meses] auditoría de la cuota creada %s: %s", d.id, ex)
    return d, True


def liberar_paquete(db: Session, colegiado, anio: int, etiqueta: str, *, actor_user_id=None, actor_rol=None) -> list:
    """Libera (sin commit) TODAS las cuotas de Pronto Pago preparadas y sin pagar del colegiado en ese año: el paquete
    es «todo el año de una vez», así que al cobrar un mes suelto el paquete deja de valer. Usa la misma liberación del
    barrido (borra las que creó el Pronto Pago, devuelve el precio a las que rebajó; nunca toca una con pago vivo)."""
    from app.services import pronto_pago_service as PP
    ids = [r[0] for r in db.execute(text("""
        SELECT id FROM debts WHERE colegiado_id = :c AND periodo LIKE :p AND status = 'pending' AND notes LIKE :m
        ORDER BY id"""), {"c": colegiado.id, "p": "%d-%%" % anio, "m": "%" + PP.MARCA + "%"}).fetchall()]
    hechos = [r for r in (PP._liberar(db, i, motivo="Caja cobró %s suelto a precio normal" % etiqueta) for i in ids) if r]
    db.flush()
    if hechos:
        PP.auditar(db, accion=PP.ACC_LIBERADO, colegiado=colegiado, actor_id=actor_user_id, actor_rol=actor_rol,
                   detalle={"canal": "caja", "liberadas": hechos,
                            "leyenda": "Paquete de Pronto Pago %d liberado: Caja cobró %s suelto a precio normal" % (
                                anio, etiqueta)})
    return hechos


# Consulta para detectar cuotas creadas por adelanto cuyo cobro se anuló (quedan pendientes; decisión ya tomada).
SQL_ADELANTOS_ANULADOS = """
SELECT d.id AS deuda_id, d.colegiado_id, d.periodo, d.status, d.balance, p.id AS pago_anulado, p.created_at AS fecha_pago
FROM debts d
JOIN payment_debts pd ON pd.debt_id = d.id
JOIN payments p ON p.id = pd.payment_id AND p.status = 'anulado'
WHERE d.origen = 'caja_pagar_meses' AND d.status IN ('pending', 'partial')
ORDER BY d.colegiado_id, d.periodo
"""
