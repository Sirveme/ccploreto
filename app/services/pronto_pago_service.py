"""
app/services/pronto_pago_service.py — Tanda 45: campaña de PRONTO PAGO de cuotas ordinarias (decisión de Duilio, 1-dic-2026).

Qué hace
  · Parámetros (sección «pronto_pago» de Parámetros del sistema, editables por el Administrador):
      activa (Sí/No, por defecto No) · anio_cuotas (año de las cuotas que entran: el año siguiente) ·
      fecha_inicio / fecha_fin (AAAA-MM-DD, hora de Lima) · porcentajes («AAAA-MM:%» por MES DE PAGO, separados por comas).
    Sin el SQL de la tanda 45 la sección no existe → la campaña queda APAGADA y nada cambia.
  · La campaña NO exige nada (ni estar al día ni no tener plan): quien quiere pagar, paga con el beneficio.
  · preparar(): justo antes de cobrar, crea las cuotas ordinarias del año de la campaña que falten (solo de ese colegiado)
    o rebaja las que ya existen sin pagos, al precio NETO del mes, con la leyenda del descuento en el concepto (la boleta
    sale con precio neto y la leyenda). Se cobran como deudas concretas: Caja (/caja/cobrar) y Portal (OpenPay, flujo de
    deudas seleccionadas). No toca caja.py, openpay.py, aprobar_pago.py, deuda_cuotas_service.py ni evaluar_habilidad.py.
  · barrido() (programador de tareas, cada 5 min):
      1) libera lo preparado en días anteriores y no pagado: borra las cuotas que creó (o, si el Generador ya creó ese mes
         para el padrón, las deja como cuota normal) y devuelve su precio a las que rebajó. Nunca toca una cuota con un pago
         vivo (Caja, OpenPay en curso < 72 h, voucher en revisión) ni una con pago parcial.
      2) habilidad: a quien pagó cuotas de pronto pago (por CUALQUIER canal) le da «hábil hasta» el fin del último mes del
         año cubierto sin huecos; si cubre diciembre y no tiene multas pendientes, el 31/03 del año siguiente (regla de
         Caja). Solo si está hábil y el motor no encuentra deuda exigible. Nunca acorta la fecha.
  · Pago parcial de una cuota rebajada: conserva el precio rebajado (no se libera). En Caja el monto de esas cuotas no se
    puede editar, pero esa traba es SOLO de pantalla (caja.py no se toca).
  · Auditoría (audit_log_finanzas): pronto_pago_preparado, pronto_pago_liberado, pronto_pago_pagado (con la habilidad).

Marca en la deuda: una línea «[PRONTO_PAGO]{json}» en debts.notes (pct, bruto, neto, preparado, canal, por, creada, …).
"""
from __future__ import annotations

import json
import logging
import re
from calendar import monthrange
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import text
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

TZ_LIMA = timezone(timedelta(hours=-5))
SECCION = "pronto_pago"
MARCA = "[PRONTO_PAGO]"
ORIGEN = "pronto_pago"
MESES = ['', 'Enero', 'Febrero', 'Marzo', 'Abril', 'Mayo', 'Junio',
         'Julio', 'Agosto', 'Septiembre', 'Octubre', 'Noviembre', 'Diciembre']
PAGADA = ("paid", "pagado")
# Pagos que mantienen «apartada» una cuota preparada (no se libera). OpenPay en curso: hasta 72 h (el cargo vence a las 48).
PAGOS_VIVOS = ("approved", "pagado", "completado", "review", "pending")
PAGOS_EN_CURSO = ("esperando_pago", "pendiente_openpay")
HORAS_OPENPAY = 72
ROLES_CAJA = ("cajero", "admin", "sote")
ROLES_CONSULTA = ("cajero", "admin", "sote", "tesorero", "decano", "secretaria")
ACC_PREPARADO = "pronto_pago_preparado"
ACC_LIBERADO = "pronto_pago_liberado"
ACC_PAGADO = "pronto_pago_pagado"


def hoy_lima() -> date:
    return datetime.now(TZ_LIMA).date()


def _fecha_lima(dt):
    if dt is None:
        return None
    if isinstance(dt, datetime):
        return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).astimezone(TZ_LIMA).date()
    return dt


def _fmt_pct(p) -> str:
    p = float(p)
    return str(int(p)) if p == int(p) else ("%.2f" % p).rstrip("0").rstrip(".")


# ── Parámetros ──────────────────────────────────────────────────────────────────────────────────────────────────────
def _parse_porcentajes(txt: str):
    """«2026-12:30, 2027-01:30» → ({'2026-12': 30.0, ...}, errores)."""
    out, errores = {}, []
    for trozo in [t.strip() for t in str(txt or "").replace(";", ",").split(",") if t.strip()]:
        m = re.match(r"^(\d{4})-(\d{1,2})\s*:\s*(\d+(?:[.,]\d+)?)\s*%?$", trozo)
        if not m or not (1 <= int(m.group(2)) <= 12):
            errores.append("«%s» no tiene la forma AAAA-MM:%%" % trozo)
            continue
        pct = float(m.group(3).replace(",", "."))
        if not (0 <= pct < 100):
            errores.append("«%s»: el porcentaje debe estar entre 0 y 99" % trozo)
            continue
        out["%s-%02d" % (m.group(1), int(m.group(2)))] = pct
    return out, errores


def _fecha(v):
    try:
        return date.fromisoformat(str(v).strip()[:10]) if v not in (None, "") else None
    except Exception:
        return None


def configuracion(db: Session, org_id: int = 1, hoy: date = None) -> dict:
    """Parámetros vigentes + porcentaje de HOY. Sin la sección (falta el SQL) → apagada."""
    from app.services import parametros_service as PS
    hoy = hoy or hoy_lima()
    try:
        sec = PS.get_seccion(db, SECCION, org_id=org_id) or {}
    except Exception as e:
        logger.warning("[pronto pago] no se pudo leer la sección: %s", e)
        db.rollback()
        sec = {}
    errores = []
    tramos, err = _parse_porcentajes(sec.get("porcentajes"))
    errores += err
    desde, hasta = _fecha(sec.get("fecha_inicio")), _fecha(sec.get("fecha_fin"))
    if sec and (sec.get("fecha_inicio") and not desde or sec.get("fecha_fin") and not hasta):
        errores.append("Las fechas deben escribirse AAAA-MM-DD")
    anio = sec.get("anio_cuotas")
    try:
        anio = int(anio) if anio not in (None, "") else None
    except (TypeError, ValueError):
        anio = None
        errores.append("El año de las cuotas debe ser un número")
    cfg = {"sql_listo": bool(sec), "activa": bool(sec.get("activa")), "anio": anio, "desde": desde, "hasta": hasta,
           "tramos": tramos, "errores": errores, "pct": 0.0, "motivo": None, "hoy": hoy}
    if not sec:
        cfg["motivo"] = "La campaña de pronto pago no está configurada (falta el SQL de la tanda 45)."
    elif not cfg["activa"]:
        cfg["motivo"] = "La campaña de pronto pago está apagada (Parámetros → Pronto pago)."
    elif errores:
        cfg["motivo"] = "Parámetros de pronto pago mal escritos: " + "; ".join(errores) + "."
    elif not anio or not desde or not hasta:
        cfg["motivo"] = "Faltan el año de las cuotas o las fechas de la campaña."
    elif hoy < desde or hoy > hasta:
        cfg["motivo"] = "Hoy no está dentro de la campaña (%s a %s)." % (desde.strftime("%d/%m/%Y"), hasta.strftime("%d/%m/%Y"))
    else:
        cfg["pct"] = float(tramos.get(hoy.strftime("%Y-%m"), 0) or 0)
        if cfg["pct"] <= 0:
            cfg["motivo"] = "La campaña no tiene descuento para el mes de hoy."
    return cfg


# ── Marca en la deuda ───────────────────────────────────────────────────────────────────────────────────────────────
def leer_marca(notes):
    for linea in str(notes or "").splitlines():
        if linea.startswith(MARCA):
            try:
                return json.loads(linea[len(MARCA):])
            except Exception:
                return {}
    return None


def poner_marca(notes, marca) -> str:
    lineas = [l for l in str(notes or "").splitlines() if not l.startswith(MARCA)]
    if marca is not None:
        lineas.append(MARCA + json.dumps(marca, ensure_ascii=False, default=str, separators=(",", ":")))
    return "\n".join(lineas) or None


def concepto_con_leyenda(mes: int, anio: int, pct: float, bruto: float) -> str:
    # La boleta quita mes y año del concepto y agrupa: «CUOTA ORDINARIA — PRONTO PAGO 30 % (NORMAL S/ 20.00) ENERO… 2027».
    return "Cuota Ordinaria %s %d — Pronto pago %s %% (normal S/ %.2f)" % (MESES[mes], anio, _fmt_pct(pct), bruto)


def _neto(bruto: float, pct: float) -> float:
    return round(float(bruto) * (100.0 - float(pct)) / 100.0, 2)


# ── Auditoría ───────────────────────────────────────────────────────────────────────────────────────────────────────
def auditar(db: Session, *, accion: str, colegiado, monto=None, detalle: dict = None, actor_id=None,
            actor_nombre=None, actor_rol=None, org_id: int = 1):
    """audit_log_finanzas (pestaña Auditoría). No hace commit. Nunca lanza. actor_id es obligatorio en la tabla: en el
    barrido se registra a quien preparó, con el nombre «Sistema (barrido automático)»."""
    try:
        from app.models_audit_finanzas import AuditLogFinanzas
        if actor_id is not None and not actor_nombre:
            actor_nombre = db.execute(text("SELECT name FROM users WHERE id = :u"), {"u": actor_id}).scalar()
        det = {"colegiado_id": colegiado.id, "matricula": colegiado.codigo_matricula, **(detalle or {})}
        db.add(AuditLogFinanzas(
            organization_id=getattr(colegiado, "organization_id", None) or org_id, accion=accion, actor_id=actor_id,
            actor_nombre=actor_nombre, actor_rol=actor_rol, entidad_tipo="colegiado", entidad_id=colegiado.id,
            monto=monto, detalle=json.loads(json.dumps(det, default=str)), created_at=datetime.now(TZ_LIMA)))
    except Exception as e:
        logger.error("[pronto pago] no se pudo registrar la auditoría %s del colegiado %s: %s", accion,
                     getattr(colegiado, "id", None), e)


# ── Situación de las cuotas del año de la campaña ───────────────────────────────────────────────────────────────────
def _concepto_cuota(db: Session, org_id: int):
    from app.models import ConceptoCobro
    return db.query(ConceptoCobro).filter(ConceptoCobro.organization_id == org_id, ConceptoCobro.codigo == "CUOT-ORD",
                                          ConceptoCobro.activo == True).first()  # noqa: E712


def _excluidas(db: Session, org_id: int) -> set:
    try:
        from app.services.generador_deudas import _condiciones_excluir
        return {c.lower() for c in _condiciones_excluir(db, org_id)}
    except Exception:
        return {"fallecido", "retirado", "vitalicio", "baja", "suspendido"}


def _primer_mes(colegiado, anio: int):
    """Primer mes que paga en `anio` según la gracia (3 meses calendario contando el de inscripción). None = ninguno."""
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


def _pagos_vinculados(db: Session, debt_id: int):
    return db.execute(text("""
        SELECT p.id, p.status, p.created_at FROM payment_debts pd JOIN payments p ON p.id = pd.payment_id
        WHERE pd.debt_id = :d"""), {"d": debt_id}).fetchall()


def _pago_vivo(p, ahora=None) -> bool:
    st = (p.status or "").lower()
    if st in PAGOS_VIVOS:
        return True
    if st in PAGOS_EN_CURSO:
        ahora = ahora or datetime.now(timezone.utc)
        c = p.created_at if p.created_at.tzinfo else p.created_at.replace(tzinfo=timezone.utc)
        return ahora - c < timedelta(hours=HORAS_OPENPAY)
    return False


def situacion(db: Session, colegiado, anio: int, concepto) -> list:
    """Un registro por mes del año: estado pagada | parcial | en_plan | preparada | pendiente | por_crear | gracia."""
    from app.models_debt_management import Debt
    primer = _primer_mes(colegiado, anio)
    deudas = db.query(Debt).filter(
        Debt.colegiado_id == colegiado.id, Debt.periodo.like("%d-%%" % anio),
        (Debt.debt_type == "cuota_ordinaria") | (Debt.concepto_cobro_id == concepto.id)).order_by(Debt.id).all()
    por_mes = {}
    for d in deudas:
        if (d.status or "") in ("cancelled", "annulled") or getattr(d, "anulada_at", None):
            continue
        por_mes.setdefault(str(d.periodo), []).append(d)
    out = []
    for mes in range(1, 13):
        per = "%d-%02d" % (anio, mes)
        ds = por_mes.get(per, [])
        r = {"mes": mes, "periodo": per, "etiqueta": "%s %d" % (MESES[mes], anio), "deuda_id": None, "estado": None}
        if primer is None or mes < primer:
            r["estado"] = "gracia"
        elif any((d.status or "") in PAGADA for d in ds):
            r["estado"] = "pagada"
        elif not ds:
            r["estado"] = "por_crear"
        else:
            d = ds[0]
            r["deuda_id"], r["saldo"] = d.id, float(d.balance if d.status == "partial" else d.amount or 0)
            marca = leer_marca(d.notes)
            if getattr(d, "fraccionamiento_id", None) or (d.estado_gestion or "vigente") not in ("vigente", ""):
                r["estado"] = "en_plan"
            elif d.status == "partial":
                r["estado"] = "parcial"
            elif any(_pago_vivo(p) for p in _pagos_vinculados(db, d.id)):
                r["estado"] = "en_pago"     # ya hay un pago en curso o en revisión sobre esta cuota
            elif marca is not None:
                r["estado"], r["pct"] = "preparada", marca.get("pct")
            else:
                r["estado"] = "pendiente"
        out.append(r)
    return out


ELEGIBLES = ("por_crear", "pendiente", "preparada")


def estado(db: Session, colegiado, org_id: int = None) -> dict:
    """Lo que ven Caja y el Portal: si hay pronto pago para este colegiado, a qué precio y qué meses."""
    org_id = org_id or getattr(colegiado, "organization_id", None) or 1
    cfg = configuracion(db, org_id)
    base = {"disponible": False, "motivo": cfg["motivo"], "pct": cfg["pct"], "anio": cfg["anio"],
            "hasta": cfg["hasta"].isoformat() if cfg["hasta"] else None, "activa": cfg["activa"],
            "sql_listo": cfg["sql_listo"], "meses": [], "elegibles": 0, "preparadas_ids": []}
    if cfg["pct"] <= 0:
        return base
    cond = (colegiado.condicion or "").lower()
    if cond in _excluidas(db, org_id):
        base["motivo"] = ("Los vitalicios no pagan cuotas ordinarias." if cond == "vitalicio"
                          else "La condición «%s» no paga cuotas ordinarias." % colegiado.condicion)
        return base
    concepto = _concepto_cuota(db, org_id)
    if not concepto or float(concepto.monto_base or 0) <= 0:
        base["motivo"] = "No se encontró la cuota ordinaria (CUOT-ORD) activa."
        return base
    bruto = float(concepto.monto_base)
    meses = situacion(db, colegiado, cfg["anio"], concepto)
    eleg = [m for m in meses if m["estado"] in ELEGIBLES]
    base.update({"bruto": bruto, "neto": _neto(bruto, cfg["pct"]), "meses": meses, "elegibles": len(eleg),
                 "preparadas_ids": [m["deuda_id"] for m in meses if m["estado"] == "preparada"],
                 "leyenda": "Pronto pago %d: %s %% de descuento — cuota S/ %.2f en vez de S/ %.2f (hasta el %s)" % (
                     cfg["anio"], _fmt_pct(cfg["pct"]), _neto(bruto, cfg["pct"]), bruto, cfg["hasta"].strftime("%d/%m/%Y"))})
    if not eleg:
        base["motivo"] = "No quedan cuotas %d por pagar con pronto pago." % cfg["anio"]
        return base
    base["disponible"], base["motivo"] = True, None
    return base


# ── Preparar (justo antes de cobrar) ────────────────────────────────────────────────────────────────────────────────
def preparar(db: Session, colegiado, meses: int, *, actor_user_id, actor_rol: str, canal: str, org_id: int = None) -> dict:
    """Deja listas (al precio neto de hoy) las `meses` primeras cuotas elegibles del año de la campaña. Libera las
    preparadas que no entren en la selección. No hace commit. Lanza ValueError con un mensaje para la pantalla."""
    from app.models_debt_management import Debt
    org_id = org_id or getattr(colegiado, "organization_id", None) or 1
    est = estado(db, colegiado, org_id)
    if not est["disponible"]:
        raise ValueError(est["motivo"] or "No hay pronto pago disponible.")
    try:
        meses = int(meses)
    except (TypeError, ValueError):
        raise ValueError("Indica cuántas cuotas quiere pagar.")
    if meses < 1:
        raise ValueError("Indica cuántas cuotas quiere pagar (al menos 1).")
    eleg = [m for m in est["meses"] if m["estado"] in ELEGIBLES]
    if meses > len(eleg):
        raise ValueError("Solo quedan %d cuota(s) %d por pagar con pronto pago." % (len(eleg), est["anio"]))
    cfg = configuracion(db, org_id)
    pct, anio, bruto = cfg["pct"], cfg["anio"], est["bruto"]
    neto = _neto(bruto, pct)
    concepto = _concepto_cuota(db, org_id)
    ahora = datetime.now(TZ_LIMA)
    elegidas, sobrantes = eleg[:meses], eleg[meses:]
    ids, detalle = [], []
    for m in elegidas:
        mes = m["mes"]
        leyenda = concepto_con_leyenda(mes, anio, pct, bruto)
        if m["estado"] == "por_crear":
            ultimo = monthrange(anio, mes)[1]
            d = Debt(organization_id=colegiado.organization_id or org_id, colegiado_id=colegiado.id,
                     member_id=colegiado.member_id, concepto_cobro_id=concepto.id, concept=leyenda,
                     periodo=m["periodo"], period_label="%s %d" % (MESES[mes], anio), debt_type="cuota_ordinaria",
                     amount=neto, balance=neto, status="pending", estado_gestion="vigente", fecha_generacion=ahora.date(),
                     due_date=datetime(anio, mes, min(28, ultimo), 23, 59, 59, tzinfo=timezone.utc), origen=ORIGEN,
                     lote_migracion="PRONTO-PAGO-%d" % anio, created_by=actor_user_id)
            d.notes = poner_marca(None, {"pct": pct, "bruto": bruto, "neto": neto, "creada": True,
                                         "preparado": ahora.isoformat(), "canal": canal, "por": actor_user_id})
            db.add(d)
            db.flush()
            accion = "creada"
        else:
            d = db.query(Debt).filter(Debt.id == m["deuda_id"]).with_for_update().first()
            marca = leer_marca(d.notes)
            if marca is None:   # cuota normal (del Generador) sin pagos → se rebaja; se guarda lo de antes para devolverlo
                marca = {"creada": False, "concepto_antes": d.concept, "monto_antes": float(d.amount or 0),
                         "balance_antes": float(d.balance or 0)}
                accion = "rebajada"
            else:
                accion = "reutilizada" if float(marca.get("pct") or 0) == pct else "re-precio"
            marca.update({"pct": pct, "bruto": bruto, "neto": neto, "preparado": ahora.isoformat(), "canal": canal,
                          "por": actor_user_id})
            d.concept, d.amount, d.balance = leyenda, neto, neto
            d.notes = poner_marca(d.notes, marca)
            d.updated_by = actor_user_id
        ids.append(d.id)
        detalle.append({"deuda_id": d.id, "periodo": m["periodo"], "accion": accion, "bruto": bruto, "neto": neto})
    liberadas = []
    for m in sobrantes:
        if m["estado"] == "preparada":
            r = _liberar(db, m["deuda_id"], motivo="no entró en la nueva selección")
            if r:
                liberadas.append(r)
    total = round(neto * len(ids), 2)
    auditar(db, accion=ACC_PREPARADO, colegiado=colegiado, monto=total, actor_id=actor_user_id, actor_rol=actor_rol,
            detalle={"canal": canal, "anio": anio, "pct": pct, "cuota_normal": bruto, "cuota_neta": neto,
                     "descuento_total": round((bruto - neto) * len(ids), 2), "deudas": detalle, "liberadas": liberadas,
                     "leyenda": "Pronto pago %d — %s %% de descuento" % (anio, _fmt_pct(pct))})
    return {"ok": True, "deuda_ids": ids, "total": total, "pct": pct, "cuota_normal": bruto, "cuota_neta": neto,
            "anio": anio, "meses": [x["periodo"] for x in detalle], "liberadas": liberadas,
            "mensaje": "%d cuota(s) %d a S/ %.2f (pronto pago %s %%). Total S/ %.2f." % (
                len(ids), anio, neto, _fmt_pct(pct), total)}


# ── Liberar lo no pagado ────────────────────────────────────────────────────────────────────────────────────────────
def _hay_lote_generador(db: Session, periodo: str) -> bool:
    """¿El Generador masivo ya creó ese mes para el padrón? Se reconoce por su lote «GEN-ORD-AAAAMM-…» (no basta una
    cuota suelta con origen generacion_auto: en producción hay adelantos con lote «ADELANTO-…»)."""
    lote = "GEN-ORD-%s%s-%%" % (str(periodo)[:4], str(periodo)[5:7])
    return db.execute(text("""SELECT 1 FROM debts WHERE periodo = :p AND debt_type = 'cuota_ordinaria'
                              AND lote_migracion LIKE :l LIMIT 1"""), {"p": periodo, "l": lote}).first() is not None


def _liberar(db: Session, debt_id: int, motivo: str):
    """Deshace una preparación no pagada. Devuelve un resumen, o None si no corresponde (pagada, parcial, pago vivo)."""
    from app.models_debt_management import Debt
    d = db.query(Debt).filter(Debt.id == debt_id).with_for_update().first()
    if not d or d.status != "pending":
        return None
    marca = leer_marca(d.notes)
    if marca is None:
        return None
    pagos = _pagos_vinculados(db, d.id)
    if any(_pago_vivo(p) for p in pagos):
        return None
    caidos = [p.id for p in pagos if (p.status or "").lower() in PAGOS_EN_CURSO]   # OpenPay que nunca se completó
    otros = [p.id for p in pagos if p.id not in caidos]                              # p. ej. un cobro anulado
    res = {"deuda_id": d.id, "periodo": d.periodo, "motivo": motivo, "pagos_openpay_vencidos": caidos,
           "pagos_anulados": otros}
    if caidos:   # se quita el vínculo del intento de OpenPay vencido (el pago queda igual); los demás se conservan
        db.execute(text("DELETE FROM payment_debts WHERE debt_id = :d AND payment_id = ANY(:p)"), {"d": d.id, "p": caidos})
    if marca.get("creada") and not otros and not _hay_lote_generador(db, str(d.periodo)):
        db.delete(d)
        res["accion"] = "borrada"
    elif marca.get("creada"):
        # El Generador ya creó ese mes para el padrón (y la saltó porque existía), o tiene un cobro anulado que se
        # conserva como rastro: queda como cuota normal, a precio normal.
        mes, anio = int(str(d.periodo)[5:7]), int(str(d.periodo)[:4])
        d.concept, d.amount, d.balance = "Cuota Ordinaria %s %d" % (MESES[mes], anio), marca.get("bruto"), marca.get("bruto")
        d.notes = poner_marca(d.notes, None)
        res["accion"] = "convertida_en_cuota_normal"
    else:
        d.concept = marca.get("concepto_antes") or d.concept
        d.amount, d.balance = marca.get("monto_antes"), marca.get("balance_antes")
        d.notes = poner_marca(d.notes, None)
        res["accion"] = "precio_devuelto"
    res["actor"] = marca.get("por")
    res["colegiado_id"] = d.colegiado_id
    return res


def limpiar(db: Session, hoy: date = None) -> list:
    """Libera lo preparado en días anteriores (hora de Lima) que no se pagó. Hace commit por colegiado."""
    from app.models import Colegiado
    hoy = hoy or hoy_lima()
    filas = db.execute(text("""SELECT id, colegiado_id, notes FROM debts
                               WHERE status = 'pending' AND notes LIKE :m ORDER BY colegiado_id, id"""),
                       {"m": "%" + MARCA + "%"}).fetchall()
    por_col = {}
    for f in filas:
        marca = leer_marca(f.notes) or {}
        prep = _fecha_lima(datetime.fromisoformat(marca["preparado"])) if marca.get("preparado") else None
        if prep is None or prep < hoy:
            por_col.setdefault(f.colegiado_id, []).append(f.id)
    salida = []
    for cid, ids in por_col.items():
        try:
            hechos = [r for r in (_liberar(db, i, motivo="preparada en un día anterior y no pagada") for i in ids) if r]
            if hechos:
                col = db.query(Colegiado).filter(Colegiado.id == cid).first()
                actor = next((h["actor"] for h in hechos if h.get("actor")), None)
                if col and actor:
                    auditar(db, accion=ACC_LIBERADO, colegiado=col, actor_id=actor,
                            actor_nombre="Sistema (barrido automático)", actor_rol="sistema",
                            detalle={"deudas": hechos, "motivo": "Pronto pago preparado y no pagado"})
            db.commit()
            salida += hechos
        except Exception as e:
            db.rollback()
            logger.error("[pronto pago] no se pudo liberar lo del colegiado %s: %s", cid, e)
    return salida


# ── Habilidad tras el pago (cualquier canal) ────────────────────────────────────────────────────────────────────────
def _multas_pendientes(db: Session, colegiado_id: int) -> int:
    return db.execute(text("""SELECT count(*) FROM debts WHERE colegiado_id = :c AND debt_type = 'multa'
        AND status IN ('pending', 'partial')
        AND COALESCE(estado_gestion, '') NOT IN ('condonada', 'justificada', 'compensada', 'exonerada')"""),
                      {"c": colegiado_id}).scalar() or 0


def fecha_objetivo(db: Session, colegiado, anio: int, concepto=None):
    """(fecha, regla): fin del último mes de `anio` pagado sin huecos; diciembre sin multas → 31/03 del año siguiente."""
    concepto = concepto or _concepto_cuota(db, colegiado.organization_id or 1)
    meses = situacion(db, colegiado, anio, concepto)
    ultimo = 0
    for m in meses:
        if m["estado"] == "gracia":
            continue
        if m["estado"] != "pagada":
            break
        ultimo = m["mes"]
    if not ultimo:
        return None, "no cubre ningún mes de %d sin huecos" % anio
    if ultimo == 12 and _multas_pendientes(db, colegiado.id) == 0:
        return date(anio + 1, 3, 31), "cubre diciembre de %d sin multas pendientes → 31/03/%d (regla de Caja)" % (anio, anio + 1)
    return date(anio, ultimo, monthrange(anio, ultimo)[1]), "fin del último mes cubierto (%s %d)" % (MESES[ultimo], anio)


def aplicar_habilidad(db: Session, colegiado, anio: int) -> dict:
    """Extiende «hábil hasta» (nunca la acorta). Solo si está hábil y el motor no encuentra deuda exigible."""
    from app.utils.habilidad_fecha import fecha_habilidad, vence_hasta
    antes = fecha_habilidad(colegiado.habilidad_vence)
    objetivo, regla = fecha_objetivo(db, colegiado, anio)
    r = {"habilidad_antes": antes.isoformat() if antes else None, "objetivo": objetivo.isoformat() if objetivo else None,
         "regla": regla, "aplicada": False}
    if objetivo is None:
        r["motivo"] = regla
        return r
    if (colegiado.condicion or "").lower() != "habil":
        r["motivo"] = "no está hábil (condición «%s»): la fecha no se extiende" % colegiado.condicion
        return r
    try:
        from app.routers.pagos_publicos import calcular_deuda_total
        from app.services.evaluar_habilidad import evaluar_habilidad
        ev = evaluar_habilidad(calcular_deuda_total(db, colegiado.id), {"id": colegiado.organization_id, "config": {}},
                               colegiado, db=db)
        if ev.debe_inhabilitar:
            r["motivo"] = "tiene deuda exigible (%s): la fecha no se extiende" % (getattr(ev, "motivo", "") or "motor")
            return r
    except Exception as e:
        r["motivo"] = "no se pudo evaluar la deuda (%s): la fecha no se extiende" % e
        return r
    if antes and antes >= objetivo:
        r["motivo"] = "ya era igual o mayor: no se acorta"
        return r
    colegiado.habilidad_vence = vence_hasta(objetivo)
    r.update({"aplicada": True, "habilidad_despues": objetivo.isoformat()})
    return r


def procesar_pagados(db: Session) -> list:
    """Cuotas de pronto pago ya pagadas (Caja u OpenPay) aún no procesadas: Auditoría + habilidad. Commit por colegiado."""
    from app.models import Colegiado
    from app.models_debt_management import Debt
    filas = db.execute(text("""SELECT id, colegiado_id FROM debts WHERE status IN ('paid', 'pagado') AND notes LIKE :m
                               ORDER BY colegiado_id, id"""), {"m": "%" + MARCA + "%"}).fetchall()
    por_col = {}
    for f in filas:
        por_col.setdefault(f.colegiado_id, []).append(f.id)
    salida = []
    for cid, ids in por_col.items():
        try:
            deudas = [d for d in db.query(Debt).filter(Debt.id.in_(ids)).with_for_update().all()
                      if "hab" not in (leer_marca(d.notes) or {})]
            if not deudas:
                db.rollback()
                continue
            col = db.query(Colegiado).filter(Colegiado.id == cid).with_for_update().first()
            anios = sorted({int(str(d.periodo)[:4]) for d in deudas})
            hab = aplicar_habilidad(db, col, anios[-1]) if col else {"motivo": "colegiado no encontrado"}
            pagos = sorted({r[0] for r in db.execute(text(
                "SELECT DISTINCT payment_id FROM payment_debts WHERE debt_id = ANY(:i)"), {"i": [d.id for d in deudas]})})
            marcas = [leer_marca(d.notes) for d in deudas]
            ahora = datetime.now(TZ_LIMA).isoformat()
            for d, mk in zip(deudas, marcas):
                mk["hab"], mk["procesada"] = ("aplicada" if hab.get("aplicada") else "sin_cambio"), ahora
                d.notes = poner_marca(d.notes, mk)
            if col:
                actor = next((mk.get("por") for mk in marcas if mk.get("por")), None)
                auditar(db, accion=ACC_PAGADO, colegiado=col, actor_id=actor, actor_nombre="Sistema (barrido automático)",
                        actor_rol="sistema", monto=round(sum(float(mk.get("neto") or 0) for mk in marcas), 2),
                        detalle={"deudas": [{"deuda_id": d.id, "periodo": d.periodo, "pct": mk.get("pct"),
                                             "bruto": mk.get("bruto"), "neto": mk.get("neto"), "canal": mk.get("canal")}
                                            for d, mk in zip(deudas, marcas)],
                                 "descuento_total": round(sum(float(mk.get("bruto") or 0) - float(mk.get("neto") or 0)
                                                              for mk in marcas), 2),
                                 "pagos": pagos, "habilidad": hab,
                                 "leyenda": "Pronto pago cobrado — habilidad " + (
                                     "hasta %s" % hab.get("habilidad_despues") if hab.get("aplicada")
                                     else "sin cambio: %s" % hab.get("motivo"))})
            db.commit()
            salida.append({"colegiado_id": cid, "deudas": [d.id for d in deudas], **hab})
        except Exception as e:
            db.rollback()
            logger.error("[pronto pago] no se pudo procesar el pago del colegiado %s: %s", cid, e)
    return salida


def barrido(abrir_sesion=None) -> dict:
    """Programador de tareas (cada 5 min): libera lo no pagado de días anteriores y procesa lo pagado."""
    from app.database import SessionLocal
    abrir = abrir_sesion or SessionLocal
    db = abrir()
    try:
        return {"liberadas": limpiar(db), "pagadas": procesar_pagados(db)}
    except Exception as e:
        db.rollback()
        logger.error("[pronto pago] el barrido falló: %s", e)
        return {"error": str(e)}
    finally:
        db.close()
