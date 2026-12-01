"""
app/services/fraccionamiento_propuesta.py — Tanda 34: el plan nace como PROPUESTA y solo se activa al pagarse la inicial.

Decisiones de Duilio (30-nov-2026):
  · Al «Otorgar» se guarda una PROPUESTA sin número FRACC: no toca las deudas originales, ni la habilidad, ni la marca
    de fraccionamiento. Solo existe la deuda de la cuota inicial (cobrable en Caja, Secretaría, portal y OpenPay).
    La deuda total NO la suma (ya está en las originales): gestión 'propuesta', que el cálculo único no cuenta.
  · Si la inicial no se paga el MISMO día (hora de Lima), la propuesta se descarta sola al cierre del día: se anula
    solo la deuda de la inicial. Sin parámetro de días.
  · Al confirmarse el pago de la inicial, en UN paso idempotente: número FRACC, deudas originales a 'fraccionada',
    cuotas 1..N, plan 'activo', habilidad con la regla actual de la inicial (hábil hasta fin del mes del pago, sin
    acortar), Acuerdo 007 (servicio de la tanda 27) y registro en Auditoría.
  · Detección: barrido (programador, cada 5 minutos) y botón «Activar plan». Funciona para Caja, portal y OpenPay sin
    tocar aprobar_pago.py ni caja.py: se mira si la deuda de la inicial quedó pagada ('paid' o 'pagado').
  · Auditoría (audit_log_finanzas): creación, activación, descarte y fallos de activación.

Relación propuesta → deudas originales: una fila por deuda en debt_actions (tipo 'propuesta_fraccionamiento'),
sin modificar las deudas. Sin tablas ni columnas nuevas.
"""
import logging
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

from dateutil.relativedelta import relativedelta
from sqlalchemy import text
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

TZ_LIMA = timezone(timedelta(hours=-5))
ESTADO_PROPUESTA = "propuesta"
ESTADO_DESCARTADA = "descartada"
GESTION_INICIAL = "propuesta"                      # la deuda total (gestión vigente/en_cobranza) no la cuenta
TIPO_RELACION = "propuesta_fraccionamiento"        # debt_actions: deuda original incluida en la propuesta
TIPO_FALLO = "activacion_fallida"
CONCEPTO_INICIAL = "Cuota inicial de fraccionamiento"     # la boleta lo imprime: «CUOTA INICIAL DE FRACCIONAMIENTO»
PAGADA = ("paid", "pagado")


def hoy_lima() -> date:
    return datetime.now(TZ_LIMA).date()


def _fecha_lima(dt):
    if dt is None:
        return None
    if isinstance(dt, datetime):
        return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).astimezone(TZ_LIMA).date()
    return dt


# ── Auditoría (misma forma que log_audit_finanzas, pero síncrona) ────────────────────────────────────────────────────
def auditar(db: Session, *, accion: str, entidad_tipo: str, entidad_id: int, colegiado_id: int, motivo: str = "",
            cambios: dict = None, monto=None, actor_id=None, actor_nombre=None, actor_rol=None, org_id: int = 1,
            actor_respaldo=None, plan: str = None):
    """Registro en audit_log_finanzas (lo lee la pestaña Auditoría). No hace commit. Nunca lanza.
    actor_id es obligatorio en la tabla: en las acciones automáticas (barrido) se registra como actor a quien creó el
    plan (`actor_respaldo`), con el nombre «Sistema (barrido automático)»."""
    try:
        from app.models_audit_finanzas import AuditLogFinanzas
        if actor_id is None:
            actor_id, actor_nombre, actor_rol = actor_respaldo, "Sistema (barrido automático)", "sistema"
        if actor_id is not None and not actor_nombre:
            actor_nombre = db.execute(text("SELECT name FROM users WHERE id = :u"), {"u": actor_id}).scalar()
        db.add(AuditLogFinanzas(
            organization_id=org_id, accion=accion, actor_id=actor_id,
            actor_nombre=actor_nombre, actor_rol=actor_rol,
            entidad_tipo=entidad_tipo, entidad_id=entidad_id, monto=monto,
            detalle={"cambios": cambios or {}, "motivo": motivo or "", "colegiado_id": colegiado_id, "plan": plan},
            created_at=datetime.now(TZ_LIMA)))
    except Exception as e:
        logger.error("[propuesta] no se pudo registrar la auditoría %s %s/%s: %s", accion, entidad_tipo, entidad_id, e)


# ── Crear la propuesta ──────────────────────────────────────────────────────────────────────────────────────────────
def crear_propuesta(db: Session, *, colegiado, deudas_qs, total: float, monto_inicial: float, n_cuotas: int,
                    monto_mensual: float, saldo: float, fecha_fin, created_by_user_id, nota_audit: str = None,
                    advertencia_inicial: str = None, commit: bool = True) -> dict:
    """Guarda la propuesta (sin número) y la deuda de la cuota inicial. No toca las deudas originales."""
    from app.models_debt_management import DebtAction, Fraccionamiento, FraccionamientoCuota
    hoy = hoy_lima()
    fracc = Fraccionamiento(
        organization_id=colegiado.organization_id, colegiado_id=colegiado.id, numero_solicitud=None,
        fecha_solicitud=hoy, deuda_total_original=total, cuota_inicial=monto_inicial, cuota_inicial_pagada=False,
        saldo_a_fraccionar=saldo, num_cuotas=n_cuotas, monto_cuota=monto_mensual, cuotas_pagadas=0,
        cuotas_atrasadas=0, saldo_pendiente=total, fecha_inicio=hoy, fecha_fin_estimada=fecha_fin,
        proxima_cuota_fecha=hoy, proxima_cuota_numero=0, estado=ESTADO_PROPUESTA,
        created_by=created_by_user_id, approved_by=None)
    db.add(fracc)
    db.flush()
    c0 = FraccionamientoCuota(fraccionamiento_id=fracc.id, numero_cuota=0, monto=monto_inicial,
                              fecha_vencimiento=hoy, habilidad_hasta=None)
    db.add(c0)
    db.flush()
    ahora = datetime.now(TZ_LIMA)
    notas = ("fracc_id:%d cuota_id:%d num:0\n[PROPUESTA-FRACC:user%s] %s — cuota inicial de la PROPUESTA de "
             "fraccionamiento; si no se paga hoy, se descarta sola" % (fracc.id, c0.id, created_by_user_id,
                                                                        ahora.strftime("%d/%m/%Y %H:%M")))
    debt_id = db.execute(text("""
        INSERT INTO debts (organization_id, colegiado_id, member_id, periodo, debt_type, concept, amount, balance,
                           status, due_date, estado_gestion, fraccionamiento_id, notes, created_at, updated_at, created_by)
        VALUES (:org, :col, NULL, NULL, 'fraccionamiento', :con, :m, :m, 'pending', :hoy, :ges, :f, :notas, NOW(), NOW(), :u)
        RETURNING id"""), {"org": colegiado.organization_id, "col": colegiado.id, "con": CONCEPTO_INICIAL,
                           "m": monto_inicial, "hoy": hoy, "ges": GESTION_INICIAL, "f": fracc.id, "notas": notas,
                           "u": created_by_user_id}).scalar()
    db.execute(text("UPDATE fraccionamiento_cuotas SET debt_id = :d WHERE id = :c"), {"d": debt_id, "c": c0.id})
    for d in deudas_qs:
        db.add(DebtAction(organization_id=colegiado.organization_id, debt_id=d.id, fraccionamiento_id=fracc.id,
                          tipo=TIPO_RELACION, descripcion=(nota_audit or "Incluida en la propuesta de fraccionamiento")[:500],
                          monto_afectado=float(d.balance or d.amount or 0), created_by=created_by_user_id))
    if advertencia_inicial:
        db.add(DebtAction(organization_id=colegiado.organization_id, debt_id=debt_id, fraccionamiento_id=fracc.id,
                          tipo="nota", descripcion=("[INICIAL-BAJO-20%] " + advertencia_inicial)[:500],
                          created_by=created_by_user_id))
    auditar(db, accion="fracc_propuesta_creada", entidad_tipo="fraccionamientos", entidad_id=fracc.id,
            colegiado_id=colegiado.id, monto=total, actor_id=created_by_user_id, org_id=colegiado.organization_id,
            motivo=nota_audit or "",
            cambios={"estado": {"antes": "—", "despues": "propuesta (sin número)"},
                     "cuota_inicial": {"antes": "—", "despues": "S/ %.2f, vence hoy" % monto_inicial},
                     "deudas_incluidas": {"antes": "—", "despues": len(deudas_qs)}})
    db.flush()
    if commit:
        db.commit()
        db.refresh(fracc)
    return {"fraccionamiento": fracc, "cuota_inicial_debt_id": debt_id, "cronograma": cronograma_dicts(db, fracc)}


# ── Cronograma (también para la propuesta, que solo tiene la cuota 0 guardada) ──────────────────────────────────────
def cuotas_cronograma(db: Session, fracc) -> list:
    """Cuotas del plan: las guardadas y, si es propuesta, las mensuales calculadas como se crearán al activarse."""
    from app.models_debt_management import FraccionamientoCuota
    guardadas = (db.query(FraccionamientoCuota).filter(FraccionamientoCuota.fraccionamiento_id == fracc.id)
                 .order_by(FraccionamientoCuota.numero_cuota.asc()).all())
    if (fracc.estado or "") != ESTADO_PROPUESTA:
        return guardadas
    from app.services.fraccionamiento_service import dia_vencimiento_plan, primer_vencimiento
    from app.utils.cuotas_enteras import repartir
    montos = repartir(float(fracc.saldo_a_fraccionar or 0), int(fracc.num_cuotas or 0))
    primer = primer_vencimiento(fracc.fecha_solicitud, dia_vencimiento_plan(db, fracc.organization_id))
    virtuales = [SimpleNamespace(numero_cuota=i, monto=montos[i - 1], fecha_vencimiento=primer + relativedelta(months=i - 1),
                                 pagada=False, fecha_pago=None, habilidad_hasta=None)
                 for i in range(1, int(fracc.num_cuotas or 0) + 1)]
    return [c for c in guardadas if c.numero_cuota == 0] + virtuales


def cronograma_dicts(db: Session, fracc) -> list:
    return [{"n_cuota": c.numero_cuota, "monto": float(c.monto), "tipo": "inicial" if c.numero_cuota == 0 else "mensual",
             "fecha_vencimiento": c.fecha_vencimiento.isoformat() if c.fecha_vencimiento else None}
            for c in cuotas_cronograma(db, fracc)]


# ── Lecturas ────────────────────────────────────────────────────────────────────────────────────────────────────────
def _inicial(db: Session, fracc_id: int):
    return db.execute(text("""
        SELECT d.id, d.status, d.balance, d.amount, d.updated_at, q.id AS cuota_id
        FROM fraccionamiento_cuotas q JOIN debts d ON d.id = q.debt_id
        WHERE q.fraccionamiento_id = :f AND q.numero_cuota = 0"""), {"f": fracc_id}).fetchone()


def _pagada(ini) -> bool:
    return ini is not None and (ini.status or "") in PAGADA


def _ultimo_fallo(db: Session, fracc_id: int):
    return db.execute(text("""SELECT descripcion, created_at FROM debt_actions
                              WHERE fraccionamiento_id = :f AND tipo = :t ORDER BY created_at DESC LIMIT 1"""),
                      {"f": fracc_id, "t": TIPO_FALLO}).fetchone()


def info_colegiado(db: Session, colegiado_id: int) -> dict:
    """Propuesta vigente del colegiado (para el aviso de la ficha) o None."""
    p = db.execute(text("""SELECT id, cuota_inicial, num_cuotas, monto_cuota, deuda_total_original, created_at
                           FROM fraccionamientos WHERE colegiado_id = :c AND estado = :e ORDER BY id DESC LIMIT 1"""),
                   {"c": colegiado_id, "e": ESTADO_PROPUESTA}).fetchone()
    if not p:
        return None
    ini = _inicial(db, p.id)
    f = _ultimo_fallo(db, p.id)
    pagada = _pagada(ini)
    creada = _fecha_lima(p.created_at)
    return {
        "id": p.id, "cuota_inicial": float(p.cuota_inicial or 0), "num_cuotas": p.num_cuotas,
        "monto_cuota": float(p.monto_cuota or 0), "deuda_total": float(p.deuda_total_original or 0),
        "creada": p.created_at.astimezone(TZ_LIMA).strftime("%d/%m/%Y %H:%M") if p.created_at else None,
        "inicial_debt_id": ini.id if ini else None, "inicial_pagada": pagada,
        "vence": "hoy a las 23:59" if creada == hoy_lima() else "vencida (se descarta en el próximo barrido)",
        "ultimo_fallo": {"motivo": f.descripcion, "fecha": f.created_at.astimezone(TZ_LIMA).strftime("%d/%m/%Y %H:%M")} if f else None,
        "refinanciamiento": _t37_info(db, p.id),
        "aviso": ("Propuesta de fraccionamiento pagada: se activa en minutos (o con «Activar plan»)." if pagada else
                  "Propuesta de fraccionamiento pendiente de pago de la cuota inicial (S/ %.2f). La deuda total no suma "
                  "la inicial: ya está en las deudas originales. Si no se paga hoy, la propuesta se descarta sola."
                  % float(p.cuota_inicial or 0)),
    }


def _t37_info(db: Session, fracc_id: int):
    """Tanda 37: si la propuesta es un refinanciamiento, su cadena y su aprobación (None si no lo es)."""
    try:
        from types import SimpleNamespace as _NS
        from app.services.fraccionamiento_refinanciar_service import info_plan
        return info_plan(db, _NS(id=fracc_id, estado=ESTADO_PROPUESTA))
    except Exception as e:
        logger.error("[propuesta] no se pudo leer el refinanciamiento de %s: %s", fracc_id, e)
        return None


def listar(db: Session, org_id: int = 1) -> list:
    rows = db.execute(text("""
        SELECT f.id, f.colegiado_id, c.codigo_matricula, c.apellidos_nombres, f.cuota_inicial, f.created_at
        FROM fraccionamientos f JOIN colegiados c ON c.id = f.colegiado_id
        WHERE f.organization_id = :o AND f.estado = :e ORDER BY f.created_at"""), {"o": org_id, "e": ESTADO_PROPUESTA}).fetchall()
    out = []
    for r in rows:
        i = info_colegiado(db, r.colegiado_id) or {}
        out.append({"id": r.id, "colegiado_id": r.colegiado_id, "matricula": r.codigo_matricula, "nombre": r.apellidos_nombres,
                    "cuota_inicial": float(r.cuota_inicial or 0), "creada": i.get("creada"), "inicial_pagada": i.get("inicial_pagada"),
                    "vence": i.get("vence"), "ultimo_fallo": i.get("ultimo_fallo")})
    return out


# ── Activación (un solo paso, idempotente) ──────────────────────────────────────────────────────────────────────────
class _NoSeActiva(Exception):
    pass


def _activar_core(db: Session, fracc, *, usuario_id=None, origen: str = "barrido", payment_obj=None) -> dict:
    """Activa la propuesta cuya inicial YA está pagada. SIN commit. Lanza _NoSeActiva si algo no cuadra."""
    from app.models import Colegiado
    from app.models_debt_management import Debt, FraccionamientoCuota
    from app.services.fraccionamiento_cuotas_service import generar_cuotas_fracc_en_debts
    from app.services.fraccionamiento_service import (_generar_numero_solicitud, dia_vencimiento_plan,
                                                      pagar_cuota_fraccionamiento, primer_vencimiento)
    from app.utils.cuotas_enteras import repartir
    from app.utils.habilidad_fecha import fecha_habilidad, fin_de_mes, vence_hasta

    ini = _inicial(db, fracc.id)
    if not _pagada(ini):
        raise _NoSeActiva("La cuota inicial aún no está pagada.")
    rel = db.execute(text("""SELECT debt_id, descripcion FROM debt_actions
                             WHERE fraccionamiento_id = :f AND tipo = :t ORDER BY id"""),
                     {"f": fracc.id, "t": TIPO_RELACION}).fetchall()
    # Tanda 37: propuesta de REFINANCIAMIENTO → puente / saldo por pérdida, cierre del plan anterior y recálculo.
    viene_de = db.execute(text("SELECT refinanciado_por_id FROM fraccionamientos WHERE id = :f"), {"f": fracc.id}).scalar()
    refi = None
    if viene_de:
        from app.services.fraccionamiento_refinanciar_service import preparar_activacion
        refi = preparar_activacion(db, fracc, viene_de, rel)
        originales = refi["originales"]
        nota_audit = refi["nota"]
    else:
        if not rel:
            raise _NoSeActiva("La propuesta no tiene deudas originales registradas.")
        nota_audit = rel[0].descripcion or ""
        originales = db.query(Debt).filter(Debt.id.in_([r.debt_id for r in rel])).with_for_update().all()
        malas = [d for d in originales if (d.status or "") not in ("pending", "partial")
                 or (d.estado_gestion or "vigente") not in ("vigente", "en_cobranza") or d.fraccionamiento_id is not None]
        if malas or len(originales) != len(rel):
            raise _NoSeActiva("Cambiaron deudas de la propuesta desde que se creó (%s): hay que revisarlas a mano."
                              % ", ".join("%s %s" % (d.concept or d.id, d.status) for d in malas[:4]) or "faltan deudas")
        suma = round(sum(float(d.balance or 0) for d in originales), 2)
        if abs(suma - float(fracc.deuda_total_original or 0)) > 0.01:
            raise _NoSeActiva("La deuda incluida cambió: era S/ %.2f y ahora es S/ %.2f. Hay que revisarla a mano."
                              % (float(fracc.deuda_total_original or 0), suma))

    hoy = hoy_lima()
    numero = _generar_numero_solicitud(db, fracc.organization_id, (fracc.fecha_solicitud or hoy).year)
    fracc.numero_solicitud = numero
    fracc.estado = "activo"
    # Cuotas 1..N (mismo cálculo y fechas que al crear: congelados en la propuesta)
    montos = repartir(float(fracc.saldo_a_fraccionar or 0), int(fracc.num_cuotas or 0))
    primer = primer_vencimiento(fracc.fecha_solicitud or hoy, dia_vencimiento_plan(db, fracc.organization_id))
    for i in range(1, int(fracc.num_cuotas or 0) + 1):
        venc = primer + relativedelta(months=i - 1)
        fin_mes_c = (venc.replace(day=1) + relativedelta(months=1)) - timedelta(days=1)
        db.add(FraccionamientoCuota(fraccionamiento_id=fracc.id, numero_cuota=i, monto=montos[i - 1],
                                    fecha_vencimiento=venc, habilidad_hasta=fin_mes_c))
    # Deudas originales → fraccionadas
    for d in originales:
        d.estado_gestion = "fraccionada"
        d.fraccionamiento_id = fracc.id
        d.notes = ((d.notes or "") + "\n" + nota_audit + " · plan %s activado al pagarse la inicial" % numero).strip()
    # La deuda de la inicial pasa a ser la cuota 0 del plan (mismo nombre que en los demás planes)
    db.execute(text("""UPDATE debts SET concept = :c, estado_gestion = 'fraccionada', periodo = :p, updated_at = NOW(),
                              notes = coalesce(notes, '') || :n WHERE id = :d"""),
               {"c": "Cuota 0 Fraccionamiento %s" % numero, "p": (fracc.fecha_solicitud or hoy).strftime("%Y-%m"),
                "n": "\n[ACTIVACION-PROPUESTA] %s — plan %s activado (%s)" % (datetime.now(TZ_LIMA).strftime("%d/%m/%Y %H:%M"),
                                                                             numero, origen), "d": ini.id})
    db.flush()
    gen = generar_cuotas_fracc_en_debts(db, fracc.id, user_id=fracc.created_by, marcador_origen="ACTIVACION-PROPUESTA")
    if gen["errores"]:
        raise RuntimeError("No se pudieron crear las cuotas del plan: %s" % gen["errores"])
    if payment_obj is None:
        pid = db.execute(text("SELECT payment_id FROM payment_debts WHERE debt_id = :d ORDER BY payment_id DESC LIMIT 1"),
                         {"d": ini.id}).scalar()
        payment_obj = SimpleNamespace(id=pid) if pid else None
    info_cuota = pagar_cuota_fraccionamiento(db, fracc.id, 0, float(fracc.cuota_inicial or 0), "propuesta",
                                             "[ACTIVACION-PROPUESTA] inicial pagada (%s)" % origen, payment_obj=payment_obj)
    # Habilidad: regla actual de la inicial (hábil hasta fin del mes del pago, en hora de Lima), sin acortar.
    col = db.query(Colegiado).filter(Colegiado.id == fracc.colegiado_id).first()
    hab = None
    if col is not None and (col.condicion or "") not in ("vitalicio", "fallecido", "retirado"):
        fecha_pago = _fecha_lima(ini.updated_at) or hoy
        fin = fin_de_mes(datetime.combine(fecha_pago, datetime.min.time(), tzinfo=TZ_LIMA))
        actual = fecha_habilidad(col.habilidad_vence)
        col.condicion = "habil"
        if actual is None or fin > actual:
            col.habilidad_vence = vence_hasta(fin)
        col.fecha_actualizacion_condicion = datetime.now(TZ_LIMA)
        hab = fecha_habilidad(col.habilidad_vence)
    auditar(db, accion="fracc_activado", entidad_tipo="fraccionamientos", entidad_id=fracc.id,
            colegiado_id=fracc.colegiado_id, monto=float(fracc.deuda_total_original or 0), actor_id=usuario_id,
            actor_respaldo=fracc.created_by, org_id=fracc.organization_id,
            motivo="Cuota inicial pagada (S/ %.2f) — activado por %s" % (float(fracc.cuota_inicial or 0), origen),
            cambios={"estado": {"antes": "propuesta", "despues": "activo"}, "numero": {"antes": "—", "despues": numero},
                     "deudas_fraccionadas": {"antes": 0, "despues": len(originales)},
                     "habil_hasta": {"antes": "—", "despues": hab.isoformat() if hab else "sin cambio"}})
    if refi is not None:
        from app.services.fraccionamiento_refinanciar_service import cerrar_activacion
        cerrar_activacion(db, fracc, refi, numero, usuario_id=usuario_id, origen=origen)
    db.flush()
    return {"numero": numero, "info_cuota": info_cuota, "habil_hasta": hab.isoformat() if hab else None,
            "refinanciamiento": bool(refi), "recalculo": refi["recalculo"] if refi else None}


def _registrar_fallo(fracc_id: int, colegiado_id: int, usuario_id, motivo: str, abrir_sesion=None):
    """Fallo visible (debt_actions + Auditoría) en una sesión aparte. Nunca lanza."""
    logger.error("[propuesta] no se activó la propuesta %s (colegiado %s): %s", fracc_id, colegiado_id, motivo)
    from app.database import SessionLocal
    s = (abrir_sesion or SessionLocal)()
    try:
        ini = _inicial(s, fracc_id)
        autor = usuario_id or s.execute(text("SELECT created_by FROM fraccionamientos WHERE id = :f"), {"f": fracc_id}).scalar()
        if ini is not None and autor is not None:
            s.execute(text("""INSERT INTO debt_actions (organization_id, debt_id, fraccionamiento_id, tipo, descripcion,
                                                         monto_afectado, created_by, created_at)
                              VALUES (1, :d, :f, :t, :desc, 0, :u, NOW())"""),
                      {"d": ini.id, "f": fracc_id, "t": TIPO_FALLO, "desc": ("Activación: " + motivo)[:1000], "u": autor})
        auditar(s, accion="fracc_activacion_fallida", entidad_tipo="fraccionamientos", entidad_id=fracc_id,
                colegiado_id=colegiado_id, actor_id=usuario_id, actor_respaldo=autor, motivo=motivo[:500])
        s.commit()
    except Exception as e:
        s.rollback()
        logger.error("[propuesta] no se pudo registrar el fallo de la propuesta %s: %s", fracc_id, e)
    finally:
        s.close()


def activar(db: Session, fracc_id: int, usuario_id=None, origen: str = "barrido", abrir_sesion=None,
            aplicar_007: bool = True) -> dict:
    """Activa la propuesta si su inicial está pagada. Transacción propia. Idempotente. Nunca falla en silencio."""
    from app.models_debt_management import Fraccionamiento
    col_id = None
    try:
        fracc = (db.query(Fraccionamiento).filter(Fraccionamiento.id == fracc_id)
                 .with_for_update(skip_locked=True).first())
        if fracc is None:
            db.rollback()
            return {"ok": False, "estado": "ocupado_o_inexistente", "mensaje": "La propuesta no existe o se está procesando."}
        col_id = fracc.colegiado_id
        if (fracc.estado or "") != ESTADO_PROPUESTA:
            db.rollback()
            return {"ok": fracc.estado == "activo", "estado": "ya_" + (fracc.estado or ""),
                    "mensaje": "El plan ya está %s." % fracc.estado, "numero": fracc.numero_solicitud}
        r = _activar_core(db, fracc, usuario_id=usuario_id, origen=origen)
        db.commit()
    except _NoSeActiva as e:
        db.rollback()
        if "aún no está pagada" in str(e):
            return {"ok": False, "estado": "sin_inicial", "mensaje": str(e)}
        if str(e).startswith("Falta la aprobación"):     # tanda 37: espera la firma; no es un fallo
            return {"ok": False, "estado": "sin_aprobacion", "mensaje": str(e)}
        _registrar_fallo(fracc_id, col_id, usuario_id, str(e), abrir_sesion=abrir_sesion)
        return {"ok": False, "estado": "fallido", "mensaje": str(e)}
    except Exception as e:
        try:
            db.rollback()
        except Exception:
            pass
        _registrar_fallo(fracc_id, col_id, usuario_id, "%s: %s" % (type(e).__name__, str(e).splitlines()[0][:300]),
                         abrir_sesion=abrir_sesion)
        return {"ok": False, "estado": "fallido", "mensaje": "No se pudo activar el plan: %s" % str(e).splitlines()[0][:300]}
    out = {"ok": True, "estado": "activado", "numero": r["numero"], "habil_hasta": r["habil_hasta"],
           "mensaje": "Plan %s activado: la cuota inicial está pagada." % r["numero"]}
    if r.get("refinanciamiento"):
        out["mensaje"] = "Refinanciamiento activado: plan %s. El plan anterior quedó cerrado%s." % (
            r["numero"], " y las cuotas se recalcularon porque el saldo bajó" if r.get("recalculo") else "")
        out["recalculo"] = r.get("recalculo")
    if aplicar_007 and not r.get("refinanciamiento"):   # tanda 37: como antes, el refinanciamiento no aplica el 007
        from app.services.condona_007_tras_inicial import aplicar_plan
        autor = usuario_id or db.execute(text("SELECT created_by FROM fraccionamientos WHERE id = :f"), {"f": fracc_id}).scalar()
        out["acuerdo_007"] = aplicar_plan(db, fracc_id, autor, origen="activacion", abrir_sesion=abrir_sesion)
    return out


# ── Descarte al cierre del día ──────────────────────────────────────────────────────────────────────────────────────
def descartar_vencidas(db: Session, hoy: date = None) -> list:
    """Descarta las propuestas de días anteriores cuya inicial NO se pagó: anula solo la deuda de la inicial."""
    hoy = hoy or hoy_lima()
    props = db.execute(text("""SELECT id, colegiado_id, organization_id, cuota_inicial, created_at, created_by FROM fraccionamientos
                               WHERE estado = :e AND (created_at AT TIME ZONE 'America/Lima')::date < :hoy
                               ORDER BY id"""), {"e": ESTADO_PROPUESTA, "hoy": hoy}).fetchall()
    out = []
    for p in props:
        try:
            ini = _inicial(db, p.id)
            if _pagada(ini):
                out.append({"id": p.id, "estado": "pagada_pendiente_de_activar"})
                continue
            if ini is not None and (ini.status or "") == "partial":
                out.append({"id": p.id, "estado": "con_abono_parcial_revisar"})   # hubo dinero: no se descarta sola
                continue
            motivo = "Propuesta de fraccionamiento descartada: la cuota inicial no se pagó el %s." % \
                     _fecha_lima(p.created_at).strftime("%d/%m/%Y")
            if ini is not None:
                db.execute(text("""UPDATE debts SET status = 'annulled', estado_gestion = 'anulada', balance = 0,
                                          motivo_anulacion = :m, anulada_at = NOW(), updated_at = NOW(),
                                          notes = coalesce(notes, '') || :n
                                   WHERE id = :d AND status IN ('pending')"""),
                           {"m": motivo, "d": ini.id, "n": "\n[DESCARTE-PROPUESTA] " + motivo})
            db.execute(text("UPDATE fraccionamientos SET estado = :e, updated_at = NOW() WHERE id = :f AND estado = :p"),
                       {"e": ESTADO_DESCARTADA, "f": p.id, "p": ESTADO_PROPUESTA})
            auditar(db, accion="fracc_propuesta_descartada", entidad_tipo="fraccionamientos", entidad_id=p.id,
                    colegiado_id=p.colegiado_id, monto=float(p.cuota_inicial or 0), org_id=p.organization_id,
                    actor_respaldo=p.created_by,
                    motivo=motivo, cambios={"estado": {"antes": "propuesta", "despues": "descartada"},
                                            "cuota_inicial": {"antes": "pendiente", "despues": "anulada"}})
            db.commit()
            out.append({"id": p.id, "estado": "descartada"})
        except Exception as e:
            db.rollback()
            logger.error("[propuesta] no se pudo descartar la propuesta %s: %s", p.id, e)
            out.append({"id": p.id, "estado": "error", "mensaje": str(e)[:200]})
    return out


def descartar_si_vencida(db: Session, colegiado_id: int) -> None:
    """Antes de crear otra propuesta: si queda una de un día anterior sin pagar, se descarta ahora (sin commit aparte)."""
    vieja = db.execute(text("""SELECT 1 FROM fraccionamientos WHERE colegiado_id = :c AND estado = :e
                               AND (created_at AT TIME ZONE 'America/Lima')::date < :hoy LIMIT 1"""),
                       {"c": colegiado_id, "e": ESTADO_PROPUESTA, "hoy": hoy_lima()}).fetchone()
    if vieja:
        descartar_vencidas(db)


# ── Barrido (programador de tareas, cada 5 minutos) ─────────────────────────────────────────────────────────────────
def barrido(abrir_sesion=None, limite: int = 200) -> dict:
    """Activa las propuestas con la inicial pagada y descarta las de días anteriores sin pagar."""
    from app.database import SessionLocal
    abrir = abrir_sesion or SessionLocal
    db = abrir()
    try:
        ids = [r[0] for r in db.execute(text("""
            SELECT f.id FROM fraccionamientos f
            JOIN fraccionamiento_cuotas q ON q.fraccionamiento_id = f.id AND q.numero_cuota = 0
            JOIN debts d ON d.id = q.debt_id
            WHERE f.estado = :e AND d.status IN ('paid', 'pagado')
              AND NOT EXISTS (SELECT 1 FROM debt_actions a WHERE a.fraccionamiento_id = f.id AND a.tipo = :tf
                              AND a.created_at > now() - interval '1 hour')
            ORDER BY f.id LIMIT :l"""), {"e": ESTADO_PROPUESTA, "tf": TIPO_FALLO, "l": limite}).fetchall()]
        db.rollback()
        activadas = [{"id": fid, **activar(db, fid, None, origen="barrido", abrir_sesion=abrir)} for fid in ids]
        descartadas = descartar_vencidas(db)
        return {"activadas": activadas, "descartes": descartadas}
    except Exception as e:
        logger.error("[propuesta] el barrido falló: %s", e)
        return {"error": str(e)}
    finally:
        db.close()
