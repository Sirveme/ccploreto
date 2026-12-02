"""
app/services/conciliacion_deuda_service.py
Conciliación de deuda por ACTA con firmas.

Un acta FIJA la deuda total de un colegiado en un monto sustentado. Nunca toca
pagos ni comprobantes: solo deudas. Todo queda escrito en el acta (quién, cuándo,
por qué, qué deudas se tocaron y cómo quedó la habilidad).

Requisito previo:
  ⚠️ sql/zClaude-conciliacion.sql (tablas actas_conciliacion y acta_firmas, y la
     sección 'conciliacion' de parametros_sistema).

═══ DEUDA TOTAL ÚNICA: por qué esta y no otra ═══════════════════════════════
En el sistema hay unas 25 consultas que calculan "la deuda" de un colegiado, en
7 familias, y pueden dar montos distintos para la misma persona (unas suman
`amount` y otras `balance`; unas incluyen lo fraccionado y otras no; unas suman
el saldo del plan y otras las cuotas espejo).

`deuda_total_colegiado` usa `deuda_cuotas_service.calcular_deuda_total` porque:
  1. Es la que alimenta al MOTOR DE HABILIDAD (evaluar_habilidad.sincronizar_condicion
     la lee a través de pagos_publicos.calcular_deuda_total). El criterio del Colegio
     es "cuánto debe y si está hábil": acta, pantalla y motor deben ver el mismo número.
  2. Usa `balance` (lo que falta pagar), no `amount` (el monto original).
  3. No cuenta doble: excluye las deudas 'fraccionada' y suma el saldo del plan
     activo una sola vez.
  4. Es la que ve el colegiado en el pago público y en el portal.
Por ahora SOLO la usa la conciliación; las demás consultas no se reemplazan.

Estilo: SQL con text() (igual que parametros_service) — las tablas nuevas no se
mapean en el ORM a propósito, para que un deploy sin el SQL no rompa otras pantallas.
"""
import json
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import text
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

TZ_PERU = timezone(timedelta(hours=-5))
ROLES_POSIBLES = ("decano", "admin", "tesorero")      # sote NUNCA firma dinero
ROLES_POR_DEFECTO = "decano,admin,tesorero"
FIRMAS_POR_DEFECTO = 2
TOLERANCIA = 0.005
MIN_FIRMAS_PERDIDA = 2        # tanda 31: valor POR DEFECTO de conciliacion.firmas_minimas_perdida (editable en Parámetros)
# Tanda 44 — conciliación CONFIRMATORIA: el acta confirma la deuda exigible tal como está (rebaja S/ 0), con al menos
# 2 firmas de personas y roles distintos aunque el parámetro general diga 1. No toca ninguna deuda ni la habilidad.
SENTIDO_CONFIRMA = "confirma"                 # actas_conciliacion.sentido (requiere el SQL de la tanda 44)
LEYENDA_CONFIRMA = "Deuda confirmada sin cambios"
MIN_FIRMAS_CONFIRMA = 2
SQL_T44 = "zClaude-t44-acta-confirmatoria.sql"

# Tanda 36 — conciliación por líneas. Base = deuda EXIGIBLE (la de la franja); las cuotas por vencer nunca se tocan.
# Regla automática (decisión de Duilio, opción B «antigüedad pura»): de la deuda más antigua a la más reciente;
# un periodo de solo año cuenta como diciembre de ese año. Lo que se firma y se ejecuta es la LISTA DE LÍNEAS.
REGLA_AUTOMATICA = ("Regla: la rebaja se aplica de la deuda más antigua a la más reciente (un periodo de solo año "
                    "cuenta como diciembre de ese año). Las cuotas por vencer (mes en curso y siguientes) no se tocan "
                    "ni entran en la diferencia.")
REGLA_ELEGIDA = ("Líneas elegidas por quien propuso el acta. Las cuotas por vencer (mes en curso y siguientes) no se "
                 "tocan.")


class ErrorConciliacion(Exception):
    """Error de negocio con código HTTP sugerido."""
    def __init__(self, mensaje, codigo=400):
        super().__init__(mensaje)
        self.mensaje, self.codigo = mensaje, codigo


def _r2(x):
    return round(float(x or 0) + 0.0, 2)


# ════════════════════════════════════════════════════════════════════════════
# B1. Deuda total única
# ════════════════════════════════════════════════════════════════════════════
def _detalle_deuda_completo(db: Session, colegiado_id: int, organization_id: int = 1) -> dict:
    """Deuda total COMPLETA (incluye las cuotas generadas de meses que aún no vencen) y las deudas que la componen:
    el mismo cálculo que el motor de habilidad. La usa la consistencia (la conciliación usa la exigible desde la t36)."""
    from app.services.deuda_cuotas_service import calcular_deuda_total
    r = calcular_deuda_total(colegiado_id, organization_id, db)
    ids = [p["debt_id"] for p in (r.get("cuotas") or {}).get("periodos_pendientes", []) if p.get("debt_id")]
    ids += [o["id"] for o in r.get("obligaciones") or []]
    return {
        "total": _r2(r["resumen"]["deuda_total"]),
        "deuda_ids": ids,
        "plan_activo": r.get("fraccionamiento"),
        "_crudo": r,
    }


def resumen_deuda(db: Session, colegiado_id: int, organization_id: int = 1, hoy=None) -> dict:
    """Tanda 35 — franja de deuda: Deuda del año + Deuda anterior + Saldo de fraccionamiento = TOTAL (exigible).
    «Por vencer» va aparte y NO suma: cuotas ordinarias del MES EN CURSO y de meses siguientes (mismo criterio de
    mes que las reglas de fraccionamiento: mes anterior = vencida; mes en curso y siguientes = aún no vencidas).
    Ojo: el motor de habilidad NO mira fechas (cuenta toda cuota generada); no se modifica."""
    import re as _re
    from datetime import datetime as _dt
    hoy = hoy or _dt.now(TZ_PERU).date()
    mes = hoy.strftime("%Y-%m")
    anio = hoy.strftime("%Y")
    det = _detalle_deuda_completo(db, colegiado_id, organization_id)
    r = det.pop("_crudo")
    del_anio = anterior = por_vencer = 0.0
    por_vencer_items, vencidas_ids = [], []

    def _anio_de(per, venc):
        m = _re.match(r"^(\d{4})", str(per or ""))
        if m:
            return m.group(1)
        return str(venc or "")[:4] or None

    for p in (r.get("cuotas") or {}).get("periodos_pendientes", []) or []:
        per = str(p.get("periodo") or "")
        monto = float(p.get("monto") or 0)
        m = _re.match(r"^(\d{4}-\d{2})", per)
        if m and m.group(1) >= mes:
            por_vencer += monto
            por_vencer_items.append({"debt_id": p.get("debt_id"), "periodo": per, "monto": _r2(monto)})
            continue
        vencidas_ids.append(p.get("debt_id"))
        if _anio_de(per, p.get("vencimiento")) == anio:
            del_anio += monto
        else:
            anterior += monto
    for o in r.get("obligaciones") or []:
        monto = float(o.get("balance") or 0)
        vencidas_ids.append(o.get("id"))
        if _anio_de(o.get("periodo"), o.get("vencimiento")) == anio:
            del_anio += monto
        else:
            anterior += monto
    plan = r.get("fraccionamiento") or {}
    saldo_fracc = float(plan.get("saldo") or 0) if plan else 0.0
    total = _r2(del_anio + anterior + saldo_fracc)
    return {
        "anio": anio, "mes_en_curso": mes,
        "deuda_del_anio": _r2(del_anio), "deuda_anterior": _r2(anterior), "saldo_fraccionamiento": _r2(saldo_fracc),
        "total": total, "por_vencer": _r2(por_vencer), "por_vencer_detalle": por_vencer_items,
        "total_con_por_vencer": det["total"],
        "plan": {"id": plan.get("id"), "numero": None} if plan else None,
        "criterio": "Por vencer = cuotas ordinarias del mes en curso (%s) y siguientes; no suman al total." % mes,
        "deuda_ids_exigibles": [i for i in vencidas_ids if i],
        "plan_activo": det["plan_activo"],
    }


def _detalle_deuda(db: Session, colegiado_id: int, organization_id: int = 1) -> dict:
    """Deuda total EXIGIBLE (tanda 35): la de los buscadores (Caja y Secretaría) y las fichas. Lo que aún no vence va
    aparte en «por_vencer». Tanda 36: también es la base de la conciliación por acta."""
    rs = resumen_deuda(db, colegiado_id, organization_id)
    return {"total": rs["total"], "deuda_ids": rs["deuda_ids_exigibles"], "plan_activo": rs["plan_activo"],
            "por_vencer": rs["por_vencer"], "total_con_por_vencer": rs["total_con_por_vencer"],
            "por_vencer_detalle": rs["por_vencer_detalle"]}   # tanda 36: la conciliación también usa esta base


def deuda_total_colegiado(db: Session, colegiado_id: int, organization_id: int = 1) -> float:
    """Deuda total COMPLETA de un colegiado: la misma cifra que usa el motor de habilidad (consistencia)."""
    return _detalle_deuda_completo(db, colegiado_id, organization_id)["total"]


def _auditar_acta(db: Session, accion: str, acta, *, actor_user_id=None, motivo: str = "", monto=None, cambios=None):
    """Tanda 35: la conciliación por acta queda en Auditoría (quién, cuándo, motivo, plan, monto). Nunca lanza."""
    try:
        from app.services.fraccionamiento_propuesta import auditar
        plan = None
        fid = getattr(acta, "fraccionamiento_id", None)
        if fid:
            plan = db.execute(text("SELECT numero_solicitud FROM fraccionamientos WHERE id = :f"), {"f": fid}).scalar()
        auditar(db, accion=accion, entidad_tipo="actas_conciliacion", entidad_id=acta.id, colegiado_id=acta.colegiado_id,
                motivo=("%s — %s" % (acta.numero, motivo or acta.motivo or ""))[:500], monto=monto, cambios=cambios or {},
                actor_id=actor_user_id, actor_respaldo=None, org_id=acta.organization_id, plan=plan)
    except Exception as e:
        logger.error("[conciliacion] no se pudo registrar la auditoría del acta %s: %s", getattr(acta, "numero", "?"), e)


def deuda_total_padron(db: Session, organization_id: int = 1) -> dict:
    """Suma de `deuda_total_colegiado` sobre TODO el padrón, en una sola consulta.

    Aplica las mismas reglas que `deuda_cuotas_service.calcular_deuda_total`:
      - deudas 'pending'/'partial' con gestión 'vigente'/'en_cobranza', por su saldo;
      - las cuotas ordinarias solo cuentan si tienen periodo válido y si la condición
        del colegiado no es exenta (preset activo; por defecto fallecido/retirado/vitalicio);
      - más el saldo de UN plan activo por colegiado.
    Llamar a la función individual 2 500 veces tardaría decenas de segundos; esta
    consulta da el mismo total (la equivalencia se prueba en tests/escenarios).
    """
    from app.services.deuda_cuotas_service import _condiciones_sin_deuda_computable
    exentas = sorted(_condiciones_sin_deuda_computable(db, organization_id))
    r = db.execute(text("""
        WITH d AS (
            SELECT d.colegiado_id, sum(d.balance) AS s
            FROM debts d JOIN colegiados c ON c.id = d.colegiado_id
            WHERE d.organization_id = :org AND c.organization_id = :org
              AND d.status IN ('pending', 'partial') AND d.estado_gestion IN ('vigente', 'en_cobranza')
              AND (coalesce(d.debt_type, '') <> 'cuota_ordinaria'
                   OR (d.periodo ~ '^[0-9]{4}' AND NOT (coalesce(c.condicion, 'habil') = ANY(:exentas))))
            GROUP BY d.colegiado_id),
        f AS (
            SELECT DISTINCT ON (colegiado_id) colegiado_id, saldo_pendiente AS s
            FROM fraccionamientos WHERE organization_id = :org AND estado = 'activo'
            ORDER BY colegiado_id, id),
        t AS (
            SELECT c.id, coalesce(d.s, 0) + coalesce(f.s, 0) AS deuda
            FROM colegiados c LEFT JOIN d ON d.colegiado_id = c.id LEFT JOIN f ON f.colegiado_id = c.id
            WHERE c.organization_id = :org)
        SELECT coalesce(sum(deuda), 0) AS total, count(*) FILTER (WHERE deuda > 0.005) AS con_deuda FROM t
    """), {"org": organization_id, "exentas": exentas}).fetchone()
    return {"total": _r2(r.total), "colegiados_con_deuda": int(r.con_deuda or 0)}


# ════════════════════════════════════════════════════════════════════════════
# B2. Parámetros
# ════════════════════════════════════════════════════════════════════════════
def normalizar_roles(valor) -> list:
    """'decano, admin' -> ['decano','admin'] (solo roles permitidos, sin repetir, sin sote)."""
    out = []
    for r in str(valor or "").replace(";", ",").split(","):
        r = r.strip().lower()
        if r in ROLES_POSIBLES and r not in out:
            out.append(r)
    return out


def get_config(db: Session, org_id: int = 1) -> dict:
    from app.services import parametros_service as PS
    try:
        firmas = int(PS.get_param(db, "conciliacion", "firmas_requeridas", org_id=org_id, default=FIRMAS_POR_DEFECTO))
        roles = normalizar_roles(PS.get_param(db, "conciliacion", "roles_firmantes", org_id=org_id, default=ROLES_POR_DEFECTO))
    except Exception:
        firmas, roles = FIRMAS_POR_DEFECTO, normalizar_roles(ROLES_POR_DEFECTO)
    firmas = min(3, max(1, firmas))
    if not roles:
        roles = normalizar_roles(ROLES_POR_DEFECTO)
    # Tanda 31: mínimo de firmas de un acta que declara la pérdida de un plan (parámetro; por defecto 2).
    try:
        min_perdida = int(float(PS.get_param(db, "conciliacion", "firmas_minimas_perdida", org_id=org_id,
                                             default=MIN_FIRMAS_PERDIDA)))
    except Exception:
        min_perdida = MIN_FIRMAS_PERDIDA
    min_perdida = min(3, max(1, min_perdida))
    return {"firmas_requeridas": firmas, "roles_firmantes": roles, "firmas_minimas_perdida": min_perdida}


def firmas_para_perdida(cfg: dict) -> int:
    """Firmas que exige un acta que declara la pérdida: el mayor entre el general y el mínimo para pérdida."""
    return max(int(cfg["firmas_requeridas"]), int(cfg.get("firmas_minimas_perdida") or MIN_FIRMAS_PERDIDA))


def registro_firmas_perdida(db: Session, org_id: int = 1) -> dict:
    """Quién y cuándo fijó el mínimo de firmas para pérdida (None si sigue el valor por defecto, sin fila)."""
    try:
        from app.services import parametros_service as PS
        for d in PS.get_seccion_detalle(db, "conciliacion", org_id=org_id) or []:
            if d.get("clave") == "firmas_minimas_perdida":
                return {"cambiado_por": d.get("cambiado_por"), "cambiado_en": d.get("cambiado_en")}
    except Exception:
        pass
    return None


def validar_parametro(db: Session, clave: str, valor, org_id: int = 1):
    """Valida un cambio de la sección 'conciliacion' ANTES de guardarlo. Devuelve el valor limpio."""
    cfg = get_config(db, org_id)
    if clave == "firmas_requeridas":
        try:
            n = float(valor)
        except (TypeError, ValueError):
            raise ValueError("Las firmas requeridas deben ser 1, 2 o 3.")
        if n not in (1, 2, 3):
            raise ValueError("Las firmas requeridas deben ser 1, 2 o 3.")
        if int(n) > len(cfg["roles_firmantes"]):
            raise ValueError("No se pueden pedir %d firmas con solo %d rol(es) firmante(s): cada firma es de un rol distinto."
                             % (int(n), len(cfg["roles_firmantes"])))
        return int(n)
    if clave == "roles_firmantes":
        if "sote" in str(valor or "").lower():
            raise ValueError("El rol sote nunca firma movimientos de dinero.")
        roles = normalizar_roles(valor)
        if not roles:
            raise ValueError("Debe quedar al menos un rol firmante (decano, admin o tesorero).")
        necesarias = max(cfg["firmas_requeridas"], cfg["firmas_minimas_perdida"])
        if len(roles) < necesarias:
            raise ValueError("Hay %d firmas requeridas: se necesitan al menos %d roles firmantes."
                             % (necesarias, necesarias))
        return ",".join(roles)
    if clave == "firmas_minimas_perdida":
        try:
            n = float(valor)
        except (TypeError, ValueError):
            raise ValueError("El mínimo de firmas para declarar la pérdida debe ser 1, 2 o 3.")
        if n not in (1, 2, 3):
            raise ValueError("El mínimo de firmas para declarar la pérdida debe ser 1, 2 o 3.")
        if int(n) > len(cfg["roles_firmantes"]):
            raise ValueError("No se pueden pedir %d firmas con solo %d rol(es) firmante(s): cada firma es de un rol distinto."
                             % (int(n), len(cfg["roles_firmantes"])))
        return int(n)
    raise ValueError("Parámetro de conciliación desconocido: %s" % clave)


# ════════════════════════════════════════════════════════════════════════════
# Núcleo: aplicar el ajuste sobre las deudas (sin commit)
# ════════════════════════════════════════════════════════════════════════════
def _clave_sql():
    """Clave de antigüedad (opción B): año-mes del periodo; periodo de solo año = diciembre de ese año; sin periodo, el
    mes de vencimiento; sin nada, al final."""
    return """CASE WHEN periodo ~ '^[0-9]{4}-[0-9]{2}' THEN substring(periodo from 1 for 7)
                   WHEN periodo ~ '^[0-9]{4}' THEN substring(periodo from 1 for 4) || '-12'
                   WHEN due_date IS NOT NULL THEN to_char(due_date, 'YYYY-MM')
                   ELSE '9999-12' END"""


def _deudas_ordenadas(db: Session, ids: list, bloquear: bool = True) -> list:
    """Deudas en el orden de la regla (tanda 36, opción B «antigüedad pura»). Antes se ordenaba por el TEXTO del
    periodo y '2026' quedaba antes que '2026-07': la extraordinaria del año iba primero."""
    if not ids:
        return []
    return db.execute(text("""
        SELECT id, concept, periodo, debt_type, amount, balance, status, estado_gestion, due_date,
               (%s) AS clave
        FROM debts WHERE id = ANY(:ids)
        ORDER BY 10 ASC, due_date ASC NULLS LAST, id ASC
        %s
    """ % (_clave_sql(), "FOR UPDATE" if bloquear else "")), {"ids": ids}).fetchall()


def _por_que_auto(f) -> str:
    per = str(f.periodo or "")
    if per[:4].isdigit() and not (len(per) >= 7 and per[4] == "-" and per[5:7].isdigit()):
        return "La más antigua que queda: periodo %s (solo año: cuenta como %s)" % (per, f.clave)
    return "La más antigua que queda: %s" % (f.clave if f.clave != "9999-12" else "sin periodo ni vencimiento")


def _linea(f, queda: float, modo: str, por_que: str, orden: int) -> dict:
    saldo = _r2(f.balance)
    queda = _r2(queda)
    anula = queda <= TOLERANCIA
    return {"deuda_id": f.id, "concepto": f.concept, "periodo": f.periodo, "tipo": f.debt_type,
            "saldo_antes": saldo, "estado_antes": f.status,
            "saldo_despues": 0.0 if anula else queda, "estado_despues": "annulled" if anula else "partial",
            "accion": "anulada" if anula else "saldo_reducido",
            "por_que": por_que, "modo": modo, "orden_regla": orden}


def lineas_exigibles(db: Session, det: dict) -> list:
    """Deudas exigibles con saldo, en el orden de la regla (para «Elegir líneas»). Solo lectura."""
    filas = _deudas_ordenadas(db, det["deuda_ids"], bloquear=False)
    filas = [f for f in filas if _r2(f.balance) > TOLERANCIA]
    return [{"deuda_id": f.id, "concepto": f.concept, "periodo": f.periodo, "tipo": f.debt_type, "saldo": _r2(f.balance),
             "clave": f.clave, "orden_regla": i + 1} for i, f in enumerate(filas)]


def por_vencer_detalle(db: Session, det: dict) -> list:
    """Cuotas por vencer (no se tocan), con su concepto."""
    items = det.get("por_vencer_detalle") or []
    ids = [i["debt_id"] for i in items if i.get("debt_id")]
    nombres = {}
    if ids:
        nombres = {r.id: r.concept for r in db.execute(text("SELECT id, concept FROM debts WHERE id = ANY(:i)"), {"i": ids})}
    return [{"deuda_id": i.get("debt_id"), "concepto": nombres.get(i.get("debt_id")) or "Cuota ordinaria",
             "periodo": i.get("periodo"), "saldo": _r2(i.get("monto"))} for i in items]


def _proponer_lineas(db: Session, det: dict, monto_fijado=None, elegidas=None, permitir_vacio: bool = False):
    """Arma la lista de líneas (sin escribir). Devuelve (lineas, modo, monto_resultante).
    · Automática: el monto objetivo solo sirve para calcular; la regla decide qué líneas cambian.
    · Elegida: las líneas y lo que queda en cada una las decide quien propone; el monto resulta de ellas."""
    total = _r2(det["total"])
    filas = [f for f in _deudas_ordenadas(db, det["deuda_ids"], bloquear=False) if _r2(f.balance) > TOLERANCIA]
    orden = {f.id: i + 1 for i, f in enumerate(filas)}
    if elegidas is not None:
        mapa = {f.id: f for f in filas}
        vistos, lineas = set(), []
        for e in elegidas:
            did = int(e.get("deuda_id"))
            if did in vistos:
                raise ErrorConciliacion("La deuda %s está repetida en las líneas elegidas." % did)
            vistos.add(did)
            f = mapa.get(did)
            if f is None:
                raise ErrorConciliacion("La deuda %s no está entre las deudas exigibles del colegiado (las cuotas por "
                                        "vencer no se tocan). Vuelva a abrir «Elegir líneas»." % did, 409)
            saldo = _r2(f.balance)
            queda = _r2(e.get("queda") or 0)
            if queda < 0 or queda > saldo + TOLERANCIA:
                raise ErrorConciliacion("En «%s» lo que queda debe estar entre S/ 0.00 y S/ %.2f." % (f.concept, saldo))
            if abs(queda - saldo) <= TOLERANCIA:
                continue
            lineas.append(_linea(f, queda, "elegida", "Elegida por quien propone el acta", orden[f.id]))
        if not lineas:
            raise ErrorConciliacion("Ninguna de las líneas elegidas cambia: no hay nada que conciliar.")
        lineas.sort(key=lambda x: x["orden_regla"])
        rebaja = sum(l["saldo_antes"] - l["saldo_despues"] for l in lineas)
        return lineas, "elegida", _r2(total - rebaja)

    monto = _r2(monto_fijado)
    dif = _r2(monto - total)
    lineas = []
    if dif < -TOLERANCIA:
        restante = _r2(-dif)
        for f in filas:
            if restante <= TOLERANCIA:
                break
            saldo = _r2(f.balance)
            queda = 0.0 if restante >= saldo - TOLERANCIA else _r2(saldo - restante)
            lineas.append(_linea(f, queda, "automatica", _por_que_auto(f), orden[f.id]))
            restante = _r2(restante - (saldo - queda))
        if restante > TOLERANCIA:
            raise ErrorConciliacion("No hay deudas exigibles suficientes para bajar S/ %.2f (faltó S/ %.2f). Las cuotas por "
                                    "vencer no se tocan." % (-dif, restante), 409)
    elif dif > TOLERANCIA:
        per = datetime.now(TZ_PERU).strftime("%Y-%m")
        lineas.append({"deuda_id": None, "concepto": "Ajuste por conciliación", "periodo": per, "tipo": "ajuste_conciliacion",
                       "saldo_antes": 0.0, "estado_antes": None, "saldo_despues": dif, "estado_despues": "pending",
                       "accion": "creada", "por_que": "El monto fijado es mayor que la deuda exigible",
                       "modo": "automatica", "orden_regla": None})
    elif not permitir_vacio:
        raise ErrorConciliacion("El monto fijado es igual a la deuda exigible (S/ %.2f): no hay nada que conciliar." % total)
    return lineas, "automatica", monto


def _motor(db: Session, col) -> dict:
    """Qué dice HOY el motor de habilidad (mismo camino que sincronizar_condicion) y por qué. Solo lectura; nunca lanza.
    Avisa además de dos límites conocidos del motor: no ve extraordinarias/multas al sincronizar y cuenta como vencidas
    las cuotas por vencer."""
    try:
        from app.routers.pagos_publicos import calcular_deuda_total as _cdt
        from app.services.evaluar_habilidad import evaluar_habilidad
        info = _cdt(db, col.id)
        r = evaluar_habilidad(info, {"id": col.organization_id, "config": {}}, col, db=db)
        mes = datetime.now(TZ_PERU).strftime("%Y-%m")
        det = info.get("detalle") or []
        sin_ver = [d for d in det if (d.get("tipo") in ("cuota_extraordinaria", "multa")) and float(d.get("saldo") or 0) > 0]
        n_por_vencer = sum(1 for d in det if d.get("tipo") == "cuota_ordinaria" and str(d.get("periodo") or "")[:7] >= mes)
        avisos = []
        if sin_ver and not r.tiene_extraordinaria and not r.tiene_multa:
            avisos.append("Queda %s impaga (%s): por la regla del Colegio inhabilita, pero el motor no la evalúa al "
                          "sincronizar (defecto conocido, sin corregir)."
                          % ("1 cuota extraordinaria o multa" if len(sin_ver) == 1
                             else "%d cuotas extraordinarias o multas" % len(sin_ver),
                             ", ".join(str(d.get("concepto") or "") for d in sin_ver[:3])))
        if n_por_vencer:
            avisos.append("El motor cuenta también %d cuota%s por vencer como vencida%s." % (
                n_por_vencer, "" if n_por_vencer == 1 else "s", "" if n_por_vencer == 1 else "s"))
        inhabilita = bool(r.debe_inhabilitar) and not r.tiene_fracc
        motivo = r.motivo or "Sin motivos de inhabilidad"
        if r.debe_inhabilitar and r.tiene_fracc:
            motivo = "Tiene plan de fraccionamiento: el motor no inhabilita (%s)" % r.motivo
        return {"inhabilita": inhabilita, "condicion": "inhabil" if inhabilita else "habil", "motivo": motivo,
                "cuotas_contadas": r.cuotas_vencidas, "umbral_cuotas": r.umbral_cuotas, "avisos": avisos}
    except Exception as e:
        logger.warning("[conciliacion] no se pudo leer el motor para %s: %s", getattr(col, "id", "?"), e)
        return None


def _aplicar_lineas(db: Session, colegiado, lineas: list, etiqueta: str, user_id=None, deuda_perdida_id=None) -> dict:
    """Aplica EXACTAMENTE las líneas (sin commit). Cada línea se comprueba contra la deuda viva: si su saldo o su estado
    cambió desde que se propuso, lanza _Desactualizada (el llamador deshace). Al alza crea UNA deuda de ajuste.
    Nunca toca pagos ni comprobantes. Después re-evalúa la habilidad con el motor oficial."""
    base_antes = _detalle_deuda(db, colegiado.id, colegiado.organization_id)["total"]
    ahora = datetime.now(TZ_PERU)
    aplicadas, ajuste_id, rebaja, alza = [], None, 0.0, 0.0
    for ln0 in lineas or []:
        ln = dict(ln0)
        if ln.get("accion") == "creada":
            monto = _r2(ln.get("saldo_despues"))
            concepto = "Ajuste por conciliación — %s" % etiqueta
            ajuste_id = db.execute(text("""
                INSERT INTO debts (organization_id, colegiado_id, concept, periodo, period_label, debt_type,
                                   amount, balance, status, estado_gestion, fecha_generacion, due_date,
                                   estado_notificacion, acuse_recibo, origen, notes, created_at, created_by)
                VALUES (:org, :col, :concepto, :periodo, :label, 'ajuste_conciliacion',
                        :monto, :monto, 'pending', 'vigente', :hoy, :ahora,
                        'no_notificada', FALSE, 'conciliacion', :nota, :ahora, :por)
                RETURNING id
            """), {"org": colegiado.organization_id, "col": colegiado.id, "concepto": concepto,
                   "periodo": ahora.strftime("%Y-%m"), "label": "Ajuste %s" % etiqueta, "monto": monto,
                   "hoy": ahora.date(), "ahora": ahora, "por": user_id,
                   "nota": "[%s] Deuda creada por conciliación al alza" % etiqueta}).scalar()
            ln.update(deuda_id=ajuste_id, concepto=concepto, periodo=ahora.strftime("%Y-%m"))
            alza += monto
            aplicadas.append(ln)
            continue
        did = ln.get("deuda_id")
        if ln.get("tipo") == "saldo_perdida_fraccionamiento" and deuda_perdida_id:
            did = deuda_perdida_id          # la deuda de la pérdida nace al ejecutar: en la vista previa tenía otro id
            ln["deuda_id"] = did
        d = db.execute(text("""SELECT id, concept, balance, status, estado_gestion FROM debts
                               WHERE id = :id AND colegiado_id = :c FOR UPDATE"""), {"id": did, "c": colegiado.id}).fetchone()
        antes = _r2(ln.get("saldo_antes"))
        viva = (d is not None and d.status in ("pending", "partial")
                and (d.estado_gestion or "vigente") in ("vigente", "en_cobranza"))
        if not viva or abs(_r2(d.balance) - antes) > TOLERANCIA:
            ahora_txt = "ya no está pendiente" if not viva else "ahora es S/ %.2f" % _r2(d.balance)
            raise _Desactualizada("La línea «%s» cambió desde que se propuso el acta: su saldo era S/ %.2f y %s."
                                  % (ln.get("concepto") or did, antes, ahora_txt))
        queda = _r2(ln.get("saldo_despues"))
        if queda <= TOLERANCIA:
            db.execute(text("""
                UPDATE debts SET balance = 0, status = 'annulled', estado_gestion = 'anulada',
                       motivo_anulacion = :mot, anulada_at = :ahora, updated_at = :ahora,
                       notes = coalesce(notes || E'\\n', '') || :nota
                WHERE id = :id
            """), {"id": did, "ahora": ahora, "mot": "Conciliación de deuda — %s" % etiqueta,
                   "nota": "[%s] Anulada por conciliación (saldo %.2f)" % (etiqueta, antes)})
            ln.update(saldo_despues=0.0, estado_despues="annulled", accion="anulada")
        else:
            db.execute(text("""
                UPDATE debts SET balance = :nuevo, status = 'partial', updated_at = :ahora,
                       notes = coalesce(notes || E'\\n', '') || :nota
                WHERE id = :id
            """), {"id": did, "nuevo": queda, "ahora": ahora,
                   "nota": "[%s] Saldo ajustado por conciliación: %.2f → %.2f" % (etiqueta, antes, queda)})
            ln.update(saldo_despues=queda, estado_despues="partial", accion="saldo_reducido")
        rebaja += antes - queda
        aplicadas.append(ln)

    db.flush()
    db.expire_all()

    # Re-evaluar la habilidad con el motor oficial (puede subir o bajar).
    from app.services.evaluar_habilidad import sincronizar_condicion
    condicion_antes = colegiado.condicion
    sincronizar_condicion(db, colegiado, {"id": colegiado.organization_id, "config": {}})
    db.flush()
    condicion_despues = colegiado.condicion

    despues = _detalle_deuda(db, colegiado.id, colegiado.organization_id)["total"]
    esperado = _r2(base_antes - rebaja + alza)
    if abs(despues - esperado) > 0.011:
        raise ErrorConciliacion("El ajuste no dejó la deuda exigible en lo previsto (S/ %.2f; quedó S/ %.2f). "
                                "No se aplicó nada." % (esperado, despues), 409)
    return {"deudas": aplicadas, "debt_ajuste_id": ajuste_id, "deuda_antes": base_antes, "deuda_despues": despues,
            "condicion_antes": condicion_antes, "condicion_despues": condicion_despues,
            "motor_despues": _motor(db, colegiado)}


def _cambios_lineas(lineas: list) -> dict:
    """Detalle por línea para Auditoría: «concepto (periodo)»: saldo antes → después."""
    ACC = {"anulada": "anulada", "saldo_reducido": "saldo reducido", "creada": "creada", "confirmada": "sin cambios"}
    out = {}
    for i, l in enumerate(lineas or []):
        k = "%s%s" % (l.get("concepto") or "Deuda", (" (%s)" % l["periodo"]) if l.get("periodo") else "")
        if k in out:
            k = "%s #%d" % (k, i + 1)
        out[k] = {"antes": "S/ %.2f" % float(l.get("saldo_antes") or 0),
                  "despues": "S/ %.2f (%s)" % (float(l.get("saldo_despues") or 0), ACC.get(l.get("accion"), l.get("accion") or ""))}
    return out


def _regla_de(lineas) -> str:
    return REGLA_ELEGIDA if any((l or {}).get("modo") == "elegida" for l in (lineas or [])) else REGLA_AUTOMATICA


def _colegiado(db: Session, colegiado_id: int):
    from app.models import Colegiado
    col = db.query(Colegiado).filter(Colegiado.id == colegiado_id).first()
    if not col:
        raise ErrorConciliacion("Colegiado no encontrado.", 404)
    return col


def _validar_conciliable(det: dict, monto_fijado: float, plan: dict = None, declarar_perdida: bool = False,
                         por_lineas: bool = False):
    if det["plan_activo"]:
        if not declarar_perdida:
            numero = (plan or {}).get("numero") or "del colegiado"
            raise ErrorConciliacion(
                "Este colegiado tiene un plan de fraccionamiento activo. Para conciliar hay que marcar "
                "«Declarar perdido el plan %s como parte de esta conciliación»: la pérdida y el ajuste se aplican "
                "juntos cuando se completan las firmas." % numero, 409)
        if not plan or not plan.get("puede_declarar"):
            raise ErrorConciliacion("No se puede declarar la pérdida del plan en esta acta: %s"
                                    % "; ".join((plan or {}).get("motivos") or ["plan no disponible"]), 409)
    elif declarar_perdida:
        raise ErrorConciliacion("El colegiado ya no tiene un plan activo: desmarque «Declarar perdido el plan».", 409)
    if por_lineas:
        if declarar_perdida:
            raise ErrorConciliacion("Con la pérdida del plan en la misma acta, las líneas se aplican con la regla "
                                    "automática: cierre «Elegir líneas».")
        return                        # tanda 36: el monto resulta de las líneas elegidas
    if monto_fijado is None or float(monto_fijado) < 0:
        raise ErrorConciliacion("El monto fijado no puede ser negativo.")
    if not declarar_perdida and abs(_r2(monto_fijado) - det["total"]) <= TOLERANCIA:
        raise ErrorConciliacion("El monto fijado es igual a la deuda exigible (S/ %.2f): no hay nada que conciliar." % det["total"])


# ════════════════════════════════════════════════════════════════════════════
# Tanda 31 — Conciliación con plan activo: declarar la pérdida en la MISMA acta
#   · casilla explícita; firmas: el mayor entre el parámetro general y conciliacion.firmas_minimas_perdida
#     (editable por admin y sote; por defecto 2); con 2 o más, personas y roles distintos;
#   · UNA transacción: pérdida (núcleo de pérdida con commit=False) + ajuste + habilidad (el motor decide);
#   · el monto fijado se aplica sobre la deuda TRAS la pérdida; lo pagado no se toca;
#   · respeta fraccionamiento.perdida_habilitada; planes del lote migrado: solo por acta, caso por caso.
# ════════════════════════════════════════════════════════════════════════════
class _Desactualizada(Exception):
    """La situación cambió entre la propuesta y la firma: el acta se cierra como 'desactualizada'."""


def perdida_habilitada(db: Session, org_id: int = 1) -> bool:
    try:
        from app.services import parametros_service as PS
        return bool(PS.get_param(db, "fraccionamiento", "perdida_habilitada", org_id=org_id, default=False))
    except Exception:
        return False


def sql_t31_listo(db: Session) -> bool:
    """Columnas de la tanda 31 en actas_conciliacion (sql/zClaude-t31-actas-perdida.sql)."""
    try:
        return db.execute(text("""SELECT 1 FROM information_schema.columns
                                  WHERE table_name = 'actas_conciliacion' AND column_name = 'deuda_perdida_id'""")).first() is not None
    except Exception:
        return False


def _planes_activos(db: Session, colegiado_id: int) -> list:
    return db.execute(text("""SELECT id, numero_solicitud FROM fraccionamientos
                              WHERE colegiado_id = :c AND estado = 'activo' ORDER BY id"""), {"c": colegiado_id}).fetchall()


def foto_plan(db: Session, fracc_id: int) -> dict:
    """Resumen del plan (mismo cálculo que el núcleo de pérdida): lo que se muestra antes de firmar."""
    from app.services.fraccionamiento_perdida_service import _datos_perdida
    fr, originales, impagas, pagado, saldo = _datos_perdida(db, fracc_id)
    cu = db.execute(text("""SELECT count(*) AS n,
                                   count(*) FILTER (WHERE coalesce(pagada, FALSE)) AS p,
                                   coalesce(sum(monto) FILTER (WHERE coalesce(pagada, FALSE)), 0) AS mp
                            FROM fraccionamiento_cuotas WHERE fraccionamiento_id = :f"""), {"f": fracc_id}).fetchone()
    pend = [x for x in impagas if x["pendiente"] > TOLERANCIA]
    return {
        "fraccionamiento_id": fr.id, "numero": fr.numero_solicitud, "estado": fr.estado,
        "total_plan": _r2(fr.deuda_total_original), "saldo_plan": _r2(fr.saldo_pendiente),
        "cuotas_total": int(cu.n or 0), "cuotas_pagadas": int(cu.p or 0), "monto_cuotas_pagadas": _r2(cu.mp),
        "cuotas_pendientes": len(pend), "monto_pendiente": _r2(saldo),
        "cuotas_vencidas": sum(1 for x in pend if x["vencida"]),
        "ya_pagado": _r2(pagado), "deuda_nueva": _r2(saldo),
        "originales_enlazadas": len(originales),
        "lote_migrado": (fr.distinct_venc or 0) <= 1,
    }


def plan_para_acta(db: Session, col, det: dict):
    """Si el colegiado tiene plan activo: resumen del plan y si la casilla se puede marcar (con los motivos)."""
    if not det.get("plan_activo"):
        return None
    cfg = get_config(db, col.organization_id or 1)
    info = {"fraccionamiento_id": None, "numero": None, "puede_declarar": False, "motivos": [],
            "advertencias": [], "resumen": None,
            "firmas_requeridas": firmas_para_perdida(cfg),
            "firmas_registro": registro_firmas_perdida(db, col.organization_id or 1)}
    planes = _planes_activos(db, col.id)
    if len(planes) != 1:
        info["motivos"].append("Tiene %d planes activos (%s): la casilla admite un solo plan; se resuelve aparte."
                               % (len(planes), ", ".join(p.numero_solicitud or str(p.id) for p in planes)))
        return info
    fid = planes[0].id
    from app.services.fraccionamiento_perdida_service import previsualizar_perdida
    pv = previsualizar_perdida(db, fid, desde_acta=True)
    info.update(fraccionamiento_id=fid, numero=pv["numero_solicitud"], resumen=foto_plan(db, fid))
    if pv["puede_declarar"]:
        info["advertencias"] += pv["advertencias"]
    else:
        info["motivos"] += pv["advertencias"]
    r = info["resumen"]
    if r["lote_migrado"] or not r["originales_enlazadas"]:
        info["advertencias"].append(
            "Plan del lote migrado o sin sus deudas originales enlazadas: su pérdida solo se declara por acta, caso por "
            "caso; la deuda final queda fijada por las firmas.")
    if not perdida_habilitada(db, col.organization_id or 1):
        info["motivos"].append("La pérdida de fraccionamiento está deshabilitada por decisión del Colegio "
                               "(Parámetros › Fraccionamiento).")
    if not sql_t31_listo(db):
        info["motivos"].append("Falta ejecutar el SQL de la tanda 31 (zClaude-t31-actas-perdida.sql).")
    info["puede_declarar"] = not info["motivos"]
    return info


def _perdida_y_ajuste(db: Session, col, det: dict, monto_fijado, fracc_id, etiqueta: str,
                      motivo: str, user_id=None, elegidas=None, lineas_firmadas=None) -> dict:
    """Pérdida del plan (si fracc_id) + ajuste del acta, SIN commit. La habilidad la decide el motor al final.
    Tanda 36: base EXIGIBLE. Sin `lineas_firmadas` arma las líneas (regla automática o las elegidas); con ellas (al
    ejecutar un acta firmada) aplica exactamente esas: si alguna cambió, _Desactualizada (el llamador deshace)."""
    motor_antes = _motor(db, col)
    perdida = None
    dp_id = None
    det2 = det
    if fracc_id:
        from app.services.fraccionamiento_perdida_service import FraccPerdidoError, marcar_fracc_perdido_core
        try:
            perdida = marcar_fracc_perdido_core(db, fracc_id, motivo, user_id, reevaluar_habilidad=False,
                                                commit=False, desde_acta=True)
        except FraccPerdidoError as e:
            raise ErrorConciliacion(e.detail, e.status_code)
        db.expire_all()
        col = _colegiado(db, col.id)
        det2 = _detalle_deuda(db, col.id, col.organization_id)
        if det2["plan_activo"]:
            raise ErrorConciliacion("Después de declarar la pérdida el colegiado sigue con un plan activo. No se aplicó nada.", 409)
        dp_id = (perdida or {}).get("deuda_perdida_id")
    if lineas_firmadas is None:
        lineas, modo, monto = _proponer_lineas(db, det2, monto_fijado, elegidas, permitir_vacio=bool(fracc_id))
    else:
        lineas, monto = list(lineas_firmadas), None
        modo = "elegida" if any((l or {}).get("modo") == "elegida" for l in lineas) else "automatica"
    r = _aplicar_lineas(db, col, lineas, etiqueta, user_id=user_id, deuda_perdida_id=dp_id)
    r.update(deuda_con_plan=det["total"], deuda_tras_perdida=det2["total"], perdida=perdida, modo=modo,
             monto_resultante=monto if monto is not None else r["deuda_despues"], motor_antes=motor_antes)
    return r


def _explicar_condicion(guardada: str, motor_antes, condicion_despues: str, motor_despues) -> dict:
    """Tanda 36: por qué cambia (o no) la condición. Separa lo que CAUSA el acta de lo que ya correspondía."""
    C = {"habil": "Hábil", "inhabil": "Inhábil", "vitalicio": "Vitalicio"}
    texto = []
    desfasada = bool(motor_antes and guardada in ("habil", "inhabil") and guardada != motor_antes["condicion"])
    if motor_antes:
        texto.append("Hoy, sin conciliar, el motor da %s: %s." % (C.get(motor_antes["condicion"], motor_antes["condicion"]),
                                                                   motor_antes["motivo"]))
        if desfasada:
            texto.append("La ficha dice %s pero no estaba recalculada: pasar a %s ya correspondía; no lo causa esta acta."
                         % (C.get(guardada), C.get(motor_antes["condicion"])))
    if motor_despues:
        texto.append("Tras el acta: %s — %s." % (C.get(condicion_despues, condicion_despues), motor_despues["motivo"]))
    return {"texto": texto, "avisos": list((motor_despues or {}).get("avisos") or []), "desfasada": desfasada}


# ════════════════════════════════════════════════════════════════════════════
# B4. Vista previa (solo lectura: aplica dentro de un savepoint y lo deshace)
# ════════════════════════════════════════════════════════════════════════════
def _clave_lineas(lineas: list) -> list:
    """Huella de una lista de líneas para comparar la vista previa con lo que se va a firmar."""
    return [(l.get("accion"),
             None if l.get("accion") == "creada" or l.get("tipo") == "saldo_perdida_fraccionamiento" else l.get("deuda_id"),
             _r2(l.get("saldo_antes")), _r2(l.get("saldo_despues"))) for l in lineas or []]


# ════════════════════════════════════════════════════════════════════════════
# Tanda 44 — conciliación confirmatoria
# ════════════════════════════════════════════════════════════════════════════
def sql_t44_listo(db: Session) -> bool:
    """¿La base admite un acta con diferencia 0 (sentido «confirma»)? Sin el SQL de la tanda 44 las restricciones
    chk_acta_sentido / chk_acta_montos lo impiden: la casilla sale desactivada. Nunca lanza."""
    try:
        defs = dict(db.execute(text("""SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint
                                       WHERE conrelid = 'actas_conciliacion'::regclass
                                         AND conname IN ('chk_acta_sentido', 'chk_acta_montos')""")).fetchall())
        return all(SENTIDO_CONFIRMA in defs.get(k, SENTIDO_CONFIRMA) for k in ("chk_acta_sentido", "chk_acta_montos"))
    except Exception:
        return False


def firmas_para_confirmatoria(cfg: dict) -> int:
    """Al menos 2 (personas y roles distintos), o el parámetro general si es mayor; tope 3 (restricción de la tabla)."""
    return min(3, max(MIN_FIRMAS_CONFIRMA, int(cfg.get("firmas_requeridas") or 1)))


def config_confirmatoria(db: Session, cfg: dict) -> dict:
    listo = sql_t44_listo(db)
    firmas = firmas_para_confirmatoria(cfg)
    motivo = None
    if not listo:
        motivo = "Falta ejecutar el SQL de la tanda 44 (%s)." % SQL_T44
    elif len(cfg.get("roles_firmantes") or []) < firmas:
        motivo = "Exige %d firmas de roles distintos y hoy solo firman: %s." % (firmas, ", ".join(cfg.get("roles_firmantes") or []))
    return {"confirmatoria_disponible": motivo is None, "confirmatoria_motivo": motivo,
            "firmas_confirmatoria": firmas, "leyenda_confirmatoria": LEYENDA_CONFIRMA}


def _foto_confirmatoria(db: Session, det: dict) -> list:
    """Líneas que el acta confirma: cada deuda exigible con su saldo y, si hay plan activo, el saldo del plan.
    saldo_antes = saldo_despues (no cambia nada)."""
    lineas = [{"deuda_id": l["deuda_id"], "concepto": l["concepto"], "periodo": l["periodo"], "tipo": l["tipo"],
               "saldo_antes": l["saldo"], "saldo_despues": l["saldo"], "accion": "confirmada",
               "por_que": LEYENDA_CONFIRMA, "modo": "confirmatoria"} for l in lineas_exigibles(db, det)]
    plan = det.get("plan_activo") or None
    if plan and plan.get("id"):
        num = db.execute(text("SELECT numero_solicitud FROM fraccionamientos WHERE id = :f"), {"f": plan["id"]}).scalar()
        saldo = _r2(plan.get("saldo"))
        lineas.append({"deuda_id": None, "fraccionamiento_id": plan["id"], "tipo": "plan_fraccionamiento",
                       "concepto": "Saldo del plan de fraccionamiento %s" % (num or plan["id"]), "periodo": None,
                       "saldo_antes": saldo, "saldo_despues": saldo, "accion": "confirmada",
                       "por_que": LEYENDA_CONFIRMA, "modo": "confirmatoria"})
    return lineas


def _foto_cambio(db: Session, colegiado_id: int, lineas: list):
    """Primera línea confirmada que cambió desde que se propuso el acta (texto) o None. Las deudas NUEVAS (p. ej. la
    cuota de un mes que recién vence) no la invalidan: el acta confirma la deuda que había al proponerla."""
    for ln in lineas or []:
        antes = _r2(ln.get("saldo_antes"))
        if ln.get("tipo") == "plan_fraccionamiento":
            f = db.execute(text("SELECT estado, saldo_pendiente FROM fraccionamientos WHERE id = :f"),
                           {"f": ln.get("fraccionamiento_id")}).fetchone()
            if f is None or f.estado != "activo" or abs(_r2(f.saldo_pendiente) - antes) > TOLERANCIA:
                return ("«%s» cambió desde que se propuso el acta: era S/ %.2f y ahora %s."
                        % (ln.get("concepto"), antes, "el plan ya no está activo" if f is None or f.estado != "activo"
                           else "es S/ %.2f" % _r2(f.saldo_pendiente)))
            continue
        d = db.execute(text("""SELECT balance, status, estado_gestion FROM debts WHERE id = :id AND colegiado_id = :c"""),
                       {"id": ln.get("deuda_id"), "c": colegiado_id}).fetchone()
        viva = (d is not None and d.status in ("pending", "partial")
                and (d.estado_gestion or "vigente") in ("vigente", "en_cobranza"))
        if not viva or abs(_r2(d.balance) - antes) > TOLERANCIA:
            return ("La línea «%s» cambió desde que se propuso el acta: su saldo era S/ %.2f y %s."
                    % (ln.get("concepto") or ln.get("deuda_id"), antes,
                       "ya no está pendiente" if not viva else "ahora es S/ %.2f" % _r2(d.balance)))
    return None


def previsualizar_confirmatoria(db: Session, colegiado_id: int) -> dict:
    """Vista previa de la confirmatoria: no cambia nada (ni deudas ni condición). Admite plan activo (no declara pérdida)."""
    col = _colegiado(db, colegiado_id)
    det = _detalle_deuda(db, col.id, col.organization_id)
    cfg = get_config(db, col.organization_id or 1)
    cc = config_confirmatoria(db, cfg)
    lineas = _foto_confirmatoria(db, det)
    return {"colegiado_id": col.id, "nombre": col.apellidos_nombres, "matricula": col.codigo_matricula,
            "confirmatoria": True, "leyenda": LEYENDA_CONFIRMA, **cc,
            "deuda_actual": det["total"], "por_vencer": det["por_vencer"], "por_vencer_detalle": por_vencer_detalle(db, det),
            "deuda_completa": det["total_con_por_vencer"], "condicion_actual": col.condicion,
            "tiene_plan_activo": bool(det["plan_activo"]), "plan": None, "declara_perdida": False,
            "deuda_tras_perdida": det["total"], "modo": "confirmatoria", "regla": LEYENDA_CONFIRMA + ": el acta no toca "
            "ninguna deuda; deja constancia firmada de que la deuda exigible es la correcta.",
            "monto_fijado": det["total"], "diferencia": 0.0, "sentido": SENTIDO_CONFIRMA,
            "deudas": lineas, "deuda_despues": det["total"],
            "condicion_antes": col.condicion, "condicion_despues": col.condicion, "cambia_condicion": False,
            "motor_antes": None, "motor_despues": None,
            "explicacion_condicion": {"texto": ["La condición no cambia: el acta no toca ninguna deuda."], "avisos": [],
                                      "desfasada": False},
            "firmas_requeridas": cc["firmas_confirmatoria"], "huella": _clave_lineas(lineas)}


def _crear_confirmatoria(db: Session, member, cfg: dict, rol: str, colegiado_id: int, monto_fijado, motivo: str,
                         documento_url=None, huella_previa=None) -> dict:
    """Crea el acta confirmatoria (cuenta como primera firma; nunca se ejecuta sola: exige al menos 2 firmas)."""
    cc = config_confirmatoria(db, cfg)
    if not cc["confirmatoria_disponible"]:
        raise ErrorConciliacion(cc["confirmatoria_motivo"], 409)
    firmas = cc["firmas_confirmatoria"]
    try:
        col = _colegiado(db, colegiado_id)
        det = _detalle_deuda(db, col.id, col.organization_id)
        if monto_fijado is not None and abs(_r2(monto_fijado) - det["total"]) > TOLERANCIA:
            raise ErrorConciliacion("Con «Confirmar la deuda sin cambios» la deuda que queda es la exigible actual "
                                    "(S/ %.2f), no S/ %.2f." % (det["total"], _r2(monto_fijado)), 409)
        if db.execute(text("SELECT 1 FROM actas_conciliacion WHERE colegiado_id=:c AND estado='pendiente'"),
                      {"c": col.id}).fetchone():
            raise ErrorConciliacion("Este colegiado ya tiene un acta pendiente de firma.", 409)
        lineas = _foto_confirmatoria(db, det)
        if huella_previa is not None and [list(x) for x in _clave_lineas(lineas)] != [list(x) for x in huella_previa]:
            raise ErrorConciliacion("La deuda cambió desde la vista previa. Vuelva a ver la vista previa antes de crear "
                                    "el acta.", 409)
        numero = _siguiente_numero(db, col.organization_id)
        acta_id = db.execute(text("""
            INSERT INTO actas_conciliacion
              (organization_id, colegiado_id, numero, deuda_anterior, monto_fijado, diferencia, sentido,
               motivo, documento_url, firmas_requeridas, roles_firmantes, detalle_previsto,
               condicion_antes, condicion_prevista, estado, creado_por)
            VALUES (:org, :col, :num, :ant, :ant, 0, :sen, :mot, :doc, :fr, :rf, CAST(:det AS jsonb),
                    :ca, :ca, 'pendiente', :por)
            RETURNING id"""), {"org": col.organization_id, "col": col.id, "num": numero, "ant": det["total"],
                               "sen": SENTIDO_CONFIRMA, "mot": motivo, "doc": documento_url, "fr": firmas,
                               "rf": ",".join(cfg["roles_firmantes"]),
                               "det": json.dumps(lineas, ensure_ascii=False, default=str),
                               "ca": col.condicion, "por": member.id}).scalar()
        db.execute(text("""INSERT INTO acta_firmas (acta_id, member_id, rol, decision, comentario)
                           VALUES (:a, :m, :r, 'aprobar', 'Crea el acta')"""), {"a": acta_id, "m": member.id, "r": rol})
        acta = db.execute(text("SELECT * FROM actas_conciliacion WHERE id=:i"), {"i": acta_id}).fetchone()
        _auditar_acta(db, "conciliacion_acta_creada", acta, actor_user_id=getattr(member, "user_id", None),
                      motivo=motivo, monto=det["total"],
                      cambios={"tipo": {"antes": "—", "despues": LEYENDA_CONFIRMA},
                               "deuda exigible": {"antes": det["total"], "despues": det["total"]},
                               "firmas_requeridas": {"antes": "—", "despues": firmas}})
        db.commit()
        logger.info("[conciliacion] %s (confirmatoria) creada por member %s (%s)", numero, member.id, rol)
        return {"ok": True, "acta_id": acta_id, "numero": numero, "estado": "pendiente", "confirmatoria": True,
                "mensaje": "Acta %s creada: %s (S/ %.2f). Firmas: 1 de %d." % (numero, LEYENDA_CONFIRMA, det["total"], firmas)}
    except Exception:
        db.rollback()
        raise


def _ejecutar_confirmatoria(db: Session, acta, user_id) -> dict:
    """Ejecuta un acta confirmatoria firmada (sin commit): no toca ninguna deuda ni la condición. Si alguna línea
    confirmada cambió desde que se propuso, el acta queda «desactualizada»."""
    col = _colegiado(db, acta.colegiado_id)
    det = _detalle_deuda(db, col.id, col.organization_id)
    lineas = acta.detalle_previsto or []
    if isinstance(lineas, str):
        lineas = json.loads(lineas)
    ahora = datetime.now(TZ_PERU)
    cambio = _foto_cambio(db, col.id, lineas)
    if cambio:
        db.execute(text("""UPDATE actas_conciliacion SET estado='desactualizada', motivo_cierre=:m,
                           deuda_al_ejecutar=:d, cerrada_at=:a WHERE id=:id"""),
                   {"m": cambio, "d": det["total"], "a": ahora, "id": acta.id})
        return {"estado": "desactualizada", "mensaje": cambio + " El acta no se ejecutó; hay que crear una nueva."}
    db.execute(text("""
        UPDATE actas_conciliacion SET estado='ejecutada', detalle_ejecutado=CAST(:det AS jsonb), condicion_despues=:cd,
               deuda_al_ejecutar=:dae, deuda_despues=:dd, cerrada_at=:a
        WHERE id=:id"""), {"det": json.dumps(lineas, ensure_ascii=False, default=str), "cd": col.condicion,
                           "dae": det["total"], "dd": float(acta.monto_fijado or 0), "a": ahora, "id": acta.id})
    _auditar_acta(db, "conciliacion_ejecutada", acta, actor_user_id=user_id, monto=float(acta.monto_fijado or 0),
                  cambios={"resultado": {"antes": "—", "despues": LEYENDA_CONFIRMA},
                           "deuda exigible confirmada": {"antes": float(acta.monto_fijado or 0),
                                                         "despues": float(acta.monto_fijado or 0)},
                           "condicion": {"antes": col.condicion, "despues": col.condicion}})
    return {"estado": "ejecutada", "deuda_despues": float(acta.monto_fijado or 0), "condicion_despues": col.condicion,
            "confirmatoria": True,
            "mensaje": "Acta %s ejecutada: %s (S/ %.2f)." % (acta.numero, LEYENDA_CONFIRMA, float(acta.monto_fijado or 0))}


def previsualizar(db: Session, colegiado_id: int, monto_fijado=None, declarar_perdida: bool = False, user_id=None,
                  elegidas=None) -> dict:
    """Tanda 36: base EXIGIBLE (la de la franja, «por vencer» aparte), líneas con su «por qué» y explicación de la
    condición (motor hoy, ficha guardada y tras el acta). Aplica dentro de un savepoint y lo deshace."""
    col = _colegiado(db, colegiado_id)
    det = _detalle_deuda(db, col.id, col.organization_id)
    plan = plan_para_acta(db, col, det)
    base = {"colegiado_id": col.id, "nombre": col.apellidos_nombres, "matricula": col.codigo_matricula,
            "deuda_actual": det["total"], "por_vencer": det["por_vencer"],
            "por_vencer_detalle": por_vencer_detalle(db, det), "deuda_completa": det["total_con_por_vencer"],
            "condicion_actual": col.condicion,
            "tiene_plan_activo": bool(det["plan_activo"]), "plan": plan, "declara_perdida": bool(declarar_perdida)}
    _validar_conciliable(det, monto_fijado, plan, declarar_perdida, por_lineas=elegidas is not None)
    fid = plan["fraccionamiento_id"] if (declarar_perdida and plan) else None
    guardada = col.condicion
    sp = db.begin_nested()
    try:
        r = _perdida_y_ajuste(db, col, det, monto_fijado, fid, "vista previa", "vista previa", user_id=user_id,
                              elegidas=elegidas)
    finally:
        sp.rollback()
        db.expire_all()
    base_deuda = r["deuda_tras_perdida"]
    fijado = _r2(r["monto_resultante"])
    if declarar_perdida:
        cfg = get_config(db, col.organization_id or 1)
        base["firmas_requeridas"] = firmas_para_perdida(cfg)
    base.update({
        "deuda_tras_perdida": base_deuda, "modo": r["modo"], "regla": _regla_de(r["deudas"]),
        "monto_fijado": fijado, "diferencia": _r2(fijado - base_deuda),
        "sentido": "baja" if fijado < base_deuda else "alza",
        "deudas": r["deudas"], "deuda_despues": r["deuda_despues"],
        "condicion_antes": r["condicion_antes"], "condicion_despues": r["condicion_despues"],
        "cambia_condicion": r["condicion_antes"] != r["condicion_despues"],
        "motor_antes": r["motor_antes"], "motor_despues": r["motor_despues"],
        "explicacion_condicion": _explicar_condicion(guardada, r["motor_antes"], r["condicion_despues"], r["motor_despues"]),
        "huella": _clave_lineas(r["deudas"]),
    })
    return base


# ════════════════════════════════════════════════════════════════════════════
# Actas
# ════════════════════════════════════════════════════════════════════════════
def _siguiente_numero(db: Session, org_id: int) -> str:
    anio = datetime.now(TZ_PERU).year
    n = db.execute(text("""
        SELECT coalesce(max(substring(numero from '([0-9]+)$')::int), 0) + 1
        FROM actas_conciliacion WHERE organization_id = :o AND numero LIKE :p
    """), {"o": org_id, "p": "ACTA-%d-%%" % anio}).scalar()
    return "ACTA-%d-%04d" % (anio, n)


def _exigir_firmante(member, roles: list):
    rol = (member.role or "").lower()
    if rol == "sote":
        raise ErrorConciliacion("El rol sote no firma movimientos de dinero.", 403)
    if rol not in roles:
        raise ErrorConciliacion("Tu rol (%s) no está entre los firmantes de conciliación (%s)." % (rol, ", ".join(roles)), 403)
    return rol


def _ejecutar(db: Session, acta, user_id) -> dict:
    """Ejecuta un acta ya firmada. Sin commit. Tanda 36: aplica EXACTAMENTE las líneas firmadas (detalle_previsto); el
    acta se desactualiza solo si cambió alguna de esas líneas (o el plan, si declara la pérdida), no por el total: el
    total exigible también cambia solo con el paso del mes."""
    if (getattr(acta, "sentido", None) or "") == SENTIDO_CONFIRMA:       # tanda 44
        return _ejecutar_confirmatoria(db, acta, user_id)
    col = _colegiado(db, acta.colegiado_id)
    det = _detalle_deuda(db, col.id, col.organization_id)
    lineas = acta.detalle_previsto or []
    if isinstance(lineas, str):
        lineas = json.loads(lineas)
    ahora = datetime.now(TZ_PERU)
    motivo_no = None
    declara = bool(getattr(acta, "declara_perdida", False))
    if declara:
        # Tanda 31: revalidar todo antes de tocar nada.
        fid = acta.fraccionamiento_id
        foto = (acta.perdida_resumen or {}).get("plan") or {}
        planes = [p.id for p in _planes_activos(db, col.id)]
        if not perdida_habilitada(db, col.organization_id or 1):
            motivo_no = "La pérdida de fraccionamiento quedó deshabilitada (Parámetros › Fraccionamiento)."
        elif planes != [fid]:
            motivo_no = "El plan %s ya no es el único plan activo del colegiado." % (foto.get("numero") or fid)
        else:
            ahora_foto = foto_plan(db, fid)
            if any(abs(float(ahora_foto[k]) - float(foto.get(k, -1))) > TOLERANCIA
                   for k in ("cuotas_pagadas", "cuotas_pendientes", "monto_pendiente", "ya_pagado")):
                motivo_no = ("El plan %s cambió desde que se propuso el acta (pagos o cuotas): pagadas %s → %s, "
                             "pendiente S/ %.2f → S/ %.2f." % (foto.get("numero"), foto.get("cuotas_pagadas"),
                             ahora_foto["cuotas_pagadas"], float(foto.get("monto_pendiente") or 0), ahora_foto["monto_pendiente"]))
    elif det["plan_activo"]:
        motivo_no = "El colegiado tiene ahora un plan de fraccionamiento activo."
    if not motivo_no:
        sp = db.begin_nested()
        try:
            r = _perdida_y_ajuste(db, col, det, None, acta.fraccionamiento_id if declara else None, acta.numero,
                                  "Acta %s: %s" % (acta.numero, acta.motivo), user_id=user_id, lineas_firmadas=lineas)
            sp.commit()
        except _Desactualizada as e:
            sp.rollback()
            db.expire_all()
            motivo_no = str(e)
    if motivo_no:
        db.execute(text("""UPDATE actas_conciliacion SET estado='desactualizada', motivo_cierre=:m,
                           deuda_al_ejecutar=:d, cerrada_at=:a WHERE id=:id"""),
                   {"m": motivo_no, "d": det["total"], "a": ahora, "id": acta.id})
        return {"estado": "desactualizada", "mensaje": motivo_no + " El acta no se ejecutó; hay que crear una nueva."}

    if declara:
        p = r["perdida"] or {}
        resumen = dict(acta.perdida_resumen or {})
        resumen["ejecucion"] = {"deuda_perdida_id": p.get("deuda_perdida_id"), "monto_deuda_perdida": p.get("monto_deuda_perdida"),
                                "ya_pagado": p.get("ya_pagado"), "originales_cerradas": len(p.get("originales_cerradas") or []),
                                "cuotas_cerradas": len(p.get("cuotas_cerradas") or []),
                                "deuda_tras_perdida": r["deuda_tras_perdida"]}
        db.execute(text("""UPDATE actas_conciliacion SET deuda_perdida_id=:dp, perdida_resumen=CAST(:pr AS jsonb) WHERE id=:id"""),
                   {"dp": p.get("deuda_perdida_id"), "pr": json.dumps(resumen, ensure_ascii=False, default=str), "id": acta.id})
    db.execute(text("""
        UPDATE actas_conciliacion SET estado='ejecutada', detalle_ejecutado=CAST(:det AS jsonb),
               condicion_despues=:cd, deuda_al_ejecutar=:dae, deuda_despues=:dd, debt_ajuste_id=:aj, cerrada_at=:a
        WHERE id=:id
    """), {"det": json.dumps(r["deudas"], ensure_ascii=False, default=str), "cd": r["condicion_despues"],
           "dae": r["deuda_antes"], "dd": r["deuda_despues"], "aj": r["debt_ajuste_id"], "a": ahora, "id": acta.id})
    _auditar_acta(db, "conciliacion_ejecutada", acta, actor_user_id=user_id, monto=float(acta.monto_fijado or 0),
                  cambios={"deuda exigible": {"antes": r["deuda_antes"], "despues": r["deuda_despues"]},
                           "condicion": {"antes": r["condicion_antes"], "despues": r["condicion_despues"]},
                           **_cambios_lineas(r["deudas"])})
    return {"estado": "ejecutada", "deuda_despues": r["deuda_despues"], "condicion_despues": r["condicion_despues"],
            "mensaje": "Acta %s ejecutada: la deuda quedó en S/ %.2f." % (acta.numero, r["deuda_despues"])}


def crear_acta(db: Session, member, colegiado_id: int, monto_fijado, motivo: str, documento_url=None,
               declarar_perdida: bool = False, fraccionamiento_id=None, elegidas=None, huella_previa=None,
               confirmatoria: bool = False) -> dict:
    """Crea el acta (cuenta como primera firma). Si basta una firma, se ejecuta de inmediato.
    Tanda 31: con declarar_perdida, el acta declara además la pérdida del plan activo (mínimo 2 firmas).
    Tanda 36: una sola glosa (motivo) por acta; el detalle por línea lo guarda el sistema. Con `elegidas` las líneas
    las decide quien propone. Con `huella_previa`, si las líneas ya no son las de la vista previa, no se crea (409)."""
    cfg = get_config(db, member.organization_id or 1)
    rol = _exigir_firmante(member, cfg["roles_firmantes"])
    motivo = (motivo or "").strip()
    if len(motivo) < 10:
        raise ErrorConciliacion("El motivo es obligatorio (mínimo 10 caracteres).")
    if confirmatoria:                                                      # tanda 44
        if declarar_perdida or elegidas is not None:
            raise ErrorConciliacion("«Confirmar la deuda sin cambios» no se combina con «Elegir líneas» ni con declarar "
                                    "la pérdida del plan.")
        return _crear_confirmatoria(db, member, cfg, rol, colegiado_id, monto_fijado, motivo, documento_url, huella_previa)
    declarar_perdida = bool(declarar_perdida)
    firmas = cfg["firmas_requeridas"]
    if declarar_perdida:
        firmas = firmas_para_perdida(cfg)
        if len(cfg["roles_firmantes"]) < firmas:
            raise ErrorConciliacion("Declarar la pérdida exige %d firmas de roles distintos y hoy solo firman: %s."
                                    % (firmas, ", ".join(cfg["roles_firmantes"])), 409)
    try:
        col = _colegiado(db, colegiado_id)
        det = _detalle_deuda(db, col.id, col.organization_id)
        plan = plan_para_acta(db, col, det)
        _validar_conciliable(det, monto_fijado, plan, declarar_perdida, por_lineas=elegidas is not None)
        fid = None
        if declarar_perdida:
            fid = plan["fraccionamiento_id"]
            if fraccionamiento_id is None or int(fraccionamiento_id) != int(fid):
                raise ErrorConciliacion("El plan activo del colegiado es %s y no coincide con el de la vista previa. "
                                        "Vuelva a ver la vista previa." % plan["numero"], 409)
        if db.execute(text("SELECT 1 FROM actas_conciliacion WHERE colegiado_id=:c AND estado='pendiente'"),
                      {"c": col.id}).fetchone():
            raise ErrorConciliacion("Este colegiado ya tiene un acta pendiente de firma.", 409)

        # Vista previa guardada en el acta (se calcula y se deshace): sus líneas son lo que se firma.
        numero = _siguiente_numero(db, col.organization_id)
        sp = db.begin_nested()
        try:
            prev = _perdida_y_ajuste(db, col, det, monto_fijado, fid, numero, "vista previa",
                                     user_id=getattr(member, "user_id", None), elegidas=elegidas)
        finally:
            sp.rollback()
            db.expire_all()
        col = _colegiado(db, colegiado_id)
        if huella_previa is not None and [list(x) for x in _clave_lineas(prev["deudas"])] != [list(x) for x in huella_previa]:
            raise ErrorConciliacion("La deuda cambió desde la vista previa: las líneas ya no son las mismas. Vuelva a ver "
                                    "la vista previa antes de crear el acta.", 409)

        fijado = _r2(prev["monto_resultante"])
        base_deuda = prev["deuda_tras_perdida"]
        params = {"org": col.organization_id, "col": col.id, "num": numero, "ant": det["total"], "fij": fijado,
                  "dif": _r2(fijado - base_deuda), "sen": "baja" if fijado < base_deuda else "alza",
                  "mot": motivo, "doc": documento_url, "fr": firmas,
                  "rf": ",".join(cfg["roles_firmantes"]),
                  "det": json.dumps(prev["deudas"], ensure_ascii=False, default=str),
                  "ca": prev["condicion_antes"], "cp": prev["condicion_despues"], "por": member.id}
        extra_cols, extra_vals = "", ""
        if declarar_perdida:
            extra_cols = ", declara_perdida, fraccionamiento_id, perdida_resumen, deuda_tras_perdida"
            extra_vals = ", TRUE, :fid, CAST(:pres AS jsonb), :dtp"
            params.update(fid=fid, dtp=base_deuda, pres=json.dumps(
                {"plan": plan["resumen"], "advertencias": plan["advertencias"], "deuda_con_plan": det["total"]},
                ensure_ascii=False, default=str))
        acta_id = db.execute(text("""
            INSERT INTO actas_conciliacion
              (organization_id, colegiado_id, numero, deuda_anterior, monto_fijado, diferencia, sentido,
               motivo, documento_url, firmas_requeridas, roles_firmantes, detalle_previsto,
               condicion_antes, condicion_prevista, estado, creado_por""" + extra_cols + """)
            VALUES (:org, :col, :num, :ant, :fij, :dif, :sen, :mot, :doc, :fr, :rf, CAST(:det AS jsonb),
                    :ca, :cp, 'pendiente', :por""" + extra_vals + """)
            RETURNING id
        """), params).scalar()
        db.execute(text("""INSERT INTO acta_firmas (acta_id, member_id, rol, decision, comentario)
                           VALUES (:a, :m, :r, 'aprobar', 'Crea el acta')"""), {"a": acta_id, "m": member.id, "r": rol})

        res = {"estado": "pendiente", "mensaje": "Acta %s creada. Firmas: 1 de %d." % (numero, firmas)
               + (" Al completarse se declara perdido el plan %s y se fija la deuda." % plan["numero"] if declarar_perdida else "")}
        _acta_t35 = db.execute(text("SELECT * FROM actas_conciliacion WHERE id=:i"), {"i": acta_id}).fetchone()
        _auditar_acta(db, "conciliacion_acta_creada", _acta_t35, actor_user_id=getattr(member, "user_id", None),
                      motivo=motivo, monto=fijado,
                      cambios={"deuda exigible": {"antes": det["total"], "despues": fijado},
                               "declara_perdida": {"antes": "—", "despues": "sí" if declarar_perdida else "no"},
                               "regla": {"antes": "—", "despues": "elegida" if prev["modo"] == "elegida" else "automática (más antigua primero)"},
                               **_cambios_lineas(prev["deudas"])})
        if firmas <= 1:
            acta = db.execute(text("SELECT * FROM actas_conciliacion WHERE id=:i FOR UPDATE"), {"i": acta_id}).fetchone()
            res = _ejecutar(db, acta, getattr(member, "user_id", None))
        db.commit()
        logger.info("[conciliacion] %s creada por member %s (%s) → %s", numero, member.id, rol, res["estado"])
        return {"ok": True, "acta_id": acta_id, "numero": numero, **res}
    except Exception:
        db.rollback()
        raise


def firmar_acta(db: Session, member, acta_id: int, decision: str, comentario: str = None) -> dict:
    """Firma (aprobar/rechazar). Persona y rol distintos de las firmas previas."""
    decision = (decision or "").strip().lower()
    if decision not in ("aprobar", "rechazar"):
        raise ErrorConciliacion("La decisión debe ser 'aprobar' o 'rechazar'.")
    comentario = (comentario or "").strip() or None
    if decision == "rechazar" and not comentario:
        raise ErrorConciliacion("Para rechazar hay que escribir el motivo.")
    try:
        acta = db.execute(text("SELECT * FROM actas_conciliacion WHERE id=:i FOR UPDATE"), {"i": acta_id}).fetchone()
        if not acta or acta.organization_id != (member.organization_id or acta.organization_id):
            raise ErrorConciliacion("Acta no encontrada.", 404)
        if acta.estado != "pendiente":
            raise ErrorConciliacion("El acta %s ya está %s: no admite más firmas." % (acta.numero, acta.estado), 409)
        rol = _exigir_firmante(member, normalizar_roles(acta.roles_firmantes))
        firmas = db.execute(text("SELECT member_id, rol, decision FROM acta_firmas WHERE acta_id=:a"), {"a": acta_id}).fetchall()
        if any(f.member_id == member.id for f in firmas):
            raise ErrorConciliacion("Ya firmaste esta acta. Cada firma debe ser de una persona distinta.", 409)
        if any(f.rol == rol for f in firmas):
            raise ErrorConciliacion("Ya hay una firma del rol %s. Cada firma debe ser de un rol distinto." % rol, 409)

        db.execute(text("""INSERT INTO acta_firmas (acta_id, member_id, rol, decision, comentario)
                           VALUES (:a, :m, :r, :d, :c)"""),
                   {"a": acta_id, "m": member.id, "r": rol, "d": decision, "c": comentario})
        ahora = datetime.now(TZ_PERU)
        if decision == "rechazar":
            db.execute(text("""UPDATE actas_conciliacion SET estado='rechazada', motivo_cierre=:m, cerrada_at=:a WHERE id=:i"""),
                       {"m": "Rechazada por %s: %s" % (rol, comentario), "a": ahora, "i": acta_id})
            res = {"estado": "rechazada", "mensaje": "Acta %s rechazada. No se tocó ninguna deuda." % acta.numero}
        else:
            aprobadas = sum(1 for f in firmas if f.decision == "aprobar") + 1
            if aprobadas >= acta.firmas_requeridas:
                res = _ejecutar(db, acta, getattr(member, "user_id", None))
            else:
                res = {"estado": "pendiente", "mensaje": "Firma registrada. Firmas: %d de %d." % (aprobadas, acta.firmas_requeridas)}
        _auditar_acta(db, "conciliacion_firma_" + decision, acta, actor_user_id=getattr(member, "user_id", None),
                      motivo=comentario or ("firma de %s" % rol), monto=float(acta.monto_fijado or 0),
                      cambios={"estado_acta": {"antes": "pendiente", "despues": res["estado"]}})
        db.commit()
        logger.info("[conciliacion] %s: %s por member %s (%s) → %s", acta.numero, decision, member.id, rol, res["estado"])
        return {"ok": True, "acta_id": acta_id, "numero": acta.numero, **res}
    except Exception:
        db.rollback()
        raise


# ── Lecturas para las pantallas ─────────────────────────────────────────────
def _fila_acta(a, firmas, member=None) -> dict:
    aprobadas = [f for f in firmas if f["decision"] == "aprobar"]
    roles = normalizar_roles(a.roles_firmantes)
    puede = False
    if member is not None and a.estado == "pendiente":
        rol = (member.role or "").lower()
        puede = (rol in roles and rol != "sote"
                 and all(f["member_id"] != member.id for f in firmas)
                 and all(f["rol"] != rol for f in firmas))
    return {
        "id": a.id, "numero": a.numero, "estado": a.estado, "colegiado_id": a.colegiado_id,
        "colegiado": a.apellidos_nombres, "matricula": a.codigo_matricula,
        "deuda_anterior": float(a.deuda_anterior), "monto_fijado": float(a.monto_fijado),
        "diferencia": float(a.diferencia), "sentido": a.sentido, "motivo": a.motivo,
        "documento_url": a.documento_url, "firmas_requeridas": a.firmas_requeridas,
        "firmas_aprobadas": len(aprobadas), "roles_firmantes": roles,
        "condicion_antes": a.condicion_antes, "condicion_prevista": a.condicion_prevista,
        "condicion_despues": a.condicion_despues,
        "deuda_despues": float(a.deuda_despues) if a.deuda_despues is not None else None,
        "detalle": a.detalle_ejecutado if a.estado == "ejecutada" else a.detalle_previsto,
        "regla": (_regla_de(a.detalle_previsto) if any("modo" in (l or {}) for l in (a.detalle_previsto or []))
                  and (a.sentido or "") != SENTIDO_CONFIRMA else None),   # tanda 36 (tanda 44: la confirmatoria no tiene regla)
        "motivo_cierre": a.motivo_cierre,
        # Tanda 31 (columnas opcionales: sin el SQL no existen y el acta es una conciliación normal)
        "declara_perdida": bool(getattr(a, "declara_perdida", False)),
        "perdida": getattr(a, "perdida_resumen", None),
        "deuda_tras_perdida": (float(a.deuda_tras_perdida) if getattr(a, "deuda_tras_perdida", None) is not None else None),
        "creada": a.created_at.astimezone(TZ_PERU).strftime("%d/%m/%Y %H:%M") if a.created_at else None,
        "cerrada": a.cerrada_at.astimezone(TZ_PERU).strftime("%d/%m/%Y %H:%M") if a.cerrada_at else None,
        "firmas": [{"nombre": f["nombre"], "rol": f["rol"], "decision": f["decision"], "comentario": f["comentario"],
                    "fecha": f["created_at"].astimezone(TZ_PERU).strftime("%d/%m/%Y %H:%M") if f["created_at"] else None}
                   for f in firmas],
        "puedo_firmar": puede,
        # Tanda 44: acta confirmatoria
        "confirmatoria": (a.sentido or "") == SENTIDO_CONFIRMA,
        "leyenda": LEYENDA_CONFIRMA if (a.sentido or "") == SENTIDO_CONFIRMA else None,
    }


def contar_pendientes_mi_firma(db: Session, member) -> int:
    """Actas pendientes que ESTE miembro puede firmar ahora (no firmó y su rol aún no firmó)."""
    rol = (member.role or "").lower()
    if rol == "sote" or rol not in ROLES_POSIBLES:
        return 0
    return int(db.execute(text("""
        SELECT count(*) FROM actas_conciliacion a
        WHERE a.organization_id = :o AND a.estado = 'pendiente'
          AND (',' || a.roles_firmantes || ',') LIKE :rol
          AND NOT EXISTS (SELECT 1 FROM acta_firmas f
                          WHERE f.acta_id = a.id AND (f.member_id = :m OR f.rol = :r))
    """), {"o": member.organization_id or 1, "rol": "%," + rol + ",%", "m": member.id, "r": rol}).scalar() or 0)


def generar_pdf_acta(db: Session, org_id: int, acta_id: int) -> tuple:
    """PDF del acta EJECUTADA. Mismo tema que los comprobantes del Colegio
    (pdf_preview_boleta: azul pizarra #1e293b, gris #f1f5f9, borde #cbd5e1).
    Devuelve (bytes, nombre_de_archivo). Lanza ErrorConciliacion si no aplica."""
    import io
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_CENTER, TA_RIGHT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    from xml.sax.saxutils import escape as _esc

    actas = [a for a in listar_actas(db, org_id, estado="todas", limite=300) if a["id"] == acta_id]
    if not actas:
        fila = db.execute(text("SELECT colegiado_id FROM actas_conciliacion WHERE id=:i AND organization_id=:o"),
                          {"i": acta_id, "o": org_id}).fetchone()
        if not fila:
            raise ErrorConciliacion("Acta no encontrada.", 404)
        actas = [a for a in listar_actas(db, org_id, estado="todas", colegiado_id=fila.colegiado_id, limite=300) if a["id"] == acta_id]
    a = actas[0]
    if a["estado"] != "ejecutada":
        raise ErrorConciliacion("El PDF solo está disponible para actas ejecutadas (esta está %s)." % a["estado"], 409)
    org = db.execute(text("SELECT name FROM organizations WHERE id=:o"), {"o": org_id}).fetchone()
    cf = db.execute(text("SELECT ruc, razon_social FROM configuracion_facturacion WHERE organization_id=:o AND activo LIMIT 1"),
                    {"o": org_id}).fetchone()
    nombre_org = (cf.razon_social if cf and cf.razon_social else (org.name if org else "Colegio")).upper()

    AZUL, AZUL_MEDIO = colors.HexColor("#1e293b"), colors.HexColor("#334155")
    GRIS, BORDE = colors.HexColor("#f1f5f9"), colors.HexColor("#cbd5e1")
    st = getSampleStyleSheet()
    H1 = ParagraphStyle("h1", parent=st["Heading1"], fontSize=14, textColor=AZUL, alignment=TA_CENTER, spaceAfter=2)
    SUB = ParagraphStyle("sub", parent=st["Normal"], fontSize=9, textColor=AZUL_MEDIO, alignment=TA_CENTER)
    TIT = ParagraphStyle("tit", parent=st["Normal"], fontSize=13, textColor=AZUL, alignment=TA_CENTER, fontName="Helvetica-Bold")
    LBL = ParagraphStyle("lbl", parent=st["Normal"], fontSize=8, textColor=AZUL_MEDIO)
    VAL = ParagraphStyle("val", parent=st["Normal"], fontSize=10, textColor=AZUL)
    IT = ParagraphStyle("it", parent=st["Normal"], fontSize=8.5, textColor=AZUL, leading=11)
    ITR = ParagraphStyle("itr", parent=IT, alignment=TA_RIGHT)
    SEC = ParagraphStyle("sec", parent=st["Normal"], fontSize=9.5, textColor=AZUL, fontName="Helvetica-Bold", spaceBefore=8, spaceAfter=4)
    PIE = ParagraphStyle("pie", parent=st["Normal"], fontSize=8, textColor=AZUL_MEDIO, alignment=TA_CENTER)
    COND = {"habil": "Hábil", "inhabil": "Inhábil", "vitalicio": "Vitalicio", "suspendido": "Suspendido",
            "fallecido": "Fallecido", "retirado": "Retirado"}

    def P(t, estilo=IT):
        return Paragraph(_esc(str(t if t is not None else "—")), estilo)

    def soles(v):
        return "S/ %s" % format(float(v or 0), ",.2f")

    def caja(filas, anchos, cabecera=True):
        t = Table(filas, colWidths=anchos, repeatRows=1 if cabecera else 0)
        est = [("GRID", (0, 0), (-1, -1), 0.5, BORDE), ("VALIGN", (0, 0), (-1, -1), "TOP"),
               ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4)]
        if cabecera:
            est += [("BACKGROUND", (0, 0), (-1, 0), AZUL), ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, GRIS])]
        else:
            est += [("BACKGROUND", (0, 0), (0, -1), GRIS)]
        t.setStyle(TableStyle(est))
        return t

    BL = ParagraphStyle("bl", parent=IT, textColor=colors.white, fontName="Helvetica-Bold")
    BLR = ParagraphStyle("blr", parent=BL, alignment=TA_RIGHT)
    el = [Paragraph(_esc(nombre_org), H1)]
    if cf and cf.ruc:
        el.append(Paragraph("RUC: %s" % _esc(cf.ruc), SUB))
    el += [Spacer(1, 5 * mm), Paragraph("ACTA DE CONCILIACIÓN DE DEUDA", TIT),
           Paragraph(_esc(a["numero"]), ParagraphStyle("n", parent=TIT, fontSize=11, textColor=AZUL_MEDIO)), Spacer(1, 5 * mm)]
    conf = bool(a.get("confirmatoria"))                                      # tanda 44
    if conf:
        el += [Paragraph(_esc(LEYENDA_CONFIRMA.upper()), ParagraphStyle("conf", parent=TIT, fontSize=12,
                                                                         textColor=colors.HexColor("#166534"))),
               Spacer(1, 4 * mm)]

    el.append(caja([
        [P("Colegiado", LBL), P(a["colegiado"], VAL)],
        [P("Matrícula", LBL), P(a["matricula"], VAL)],
        [P("Acta creada", LBL), P(a["creada"], VAL)],
        [P("Acta ejecutada", LBL), P(a["cerrada"], VAL)],
    ], [38 * mm, 140 * mm], cabecera=False))

    if a.get("declara_perdida") and a.get("perdida"):
        pl = (a["perdida"] or {}).get("plan") or {}
        ej = (a["perdida"] or {}).get("ejecucion") or {}
        el.append(Paragraph("Pérdida del plan %s (declarada en esta acta)" % (pl.get("numero") or ""), SEC))
        el.append(caja([
            [P("Total del plan", LBL), P(soles(pl.get("total_plan")), ITR)],
            [P("Cuotas pagadas (no se tocan)", LBL), P("%s de %s · %s" % (pl.get("cuotas_pagadas"), pl.get("cuotas_total"), soles(pl.get("monto_cuotas_pagadas"))), ITR)],
            [P("Cuotas pendientes", LBL), P("%s (%s vencidas) · %s" % (pl.get("cuotas_pendientes"), pl.get("cuotas_vencidas"), soles(pl.get("monto_pendiente"))), ITR)],
            [P("Ya pagado al plan", LBL), P(soles(pl.get("ya_pagado")), ITR)],
            [P("Deuda nueva «Saldo por pérdida»", LBL), P(soles(ej.get("monto_deuda_perdida", pl.get("deuda_nueva"))), ITR)],
            [P("Deuda con plan → tras la pérdida", LBL), P("%s → %s" % (soles(a["deuda_anterior"]), soles(a.get("deuda_tras_perdida"))), ITR)],
        ], [78 * mm, 100 * mm], cabecera=False))

    el.append(Paragraph("Deuda y condición", SEC))
    sentido = "Baja" if a["sentido"] == "baja" else "Sube"
    el.append(caja([
        [P("", BL), P("Antes", BL), P("Después", BL)],
        [P("Deuda total"), P(soles(a["deuda_anterior"]), ITR), P(soles(a["deuda_despues"] if a["deuda_despues"] is not None else a["monto_fijado"]), ITR)],
        ([P("Diferencia"), P(""), P(LEYENDA_CONFIRMA, ITR)] if conf else
         [P("Diferencia (%s)" % sentido), P(""), P(soles(abs(a["diferencia"])), ITR)]),
        [P("Condición del colegiado"), P(COND.get(a["condicion_antes"], a["condicion_antes"])), P(COND.get(a["condicion_despues"], a["condicion_despues"]))],
    ], [78 * mm, 50 * mm, 50 * mm]))

    el.append(Paragraph("Motivo", SEC))
    el.append(caja([[P(a["motivo"])]], [178 * mm], cabecera=False))

    el.append(Paragraph(("Deudas confirmadas sin cambios (%d)" if conf else "Deudas tocadas (%d)") % len(a["detalle"] or []), SEC))
    if a.get("regla") and not conf:
        el.append(Paragraph(_esc(a["regla"]), IT))
        el.append(Spacer(1, 2 * mm))
    ACC = {"anulada": "Anulada", "saldo_reducido": "Saldo reducido", "creada": "Creada", "confirmada": "Sin cambios"}
    filas = [[P("Deuda", BL), P("Periodo", BL), P("Qué se hizo", BL), P("Por qué", BL), P("Saldo antes", BLR), P("Saldo después", BLR)]]
    for d in a["detalle"] or []:
        filas.append([P(d.get("concepto")), P(d.get("periodo") or "—"), P(ACC.get(d.get("accion"), d.get("accion"))),
                      P(d.get("por_que") or "—"), P(soles(d.get("saldo_antes")), ITR), P(soles(d.get("saldo_despues")), ITR)])
    if len(filas) == 1:
        filas.append([P("Sin deudas tocadas"), P(""), P(""), P(""), P(""), P("")])
    el.append(caja(filas, [48 * mm, 17 * mm, 22 * mm, 47 * mm, 22 * mm, 22 * mm]))

    el.append(Paragraph("Firmas (%d de %d requeridas)" % (a["firmas_aprobadas"], a["firmas_requeridas"]), SEC))
    filas = [[P("Nombre", BL), P("Rol", BL), P("Decisión", BL), P("Fecha", BL), P("Comentario", BL)]]
    for f in a["firmas"]:
        filas.append([P(f["nombre"]), P((f["rol"] or "").capitalize()), P("Aprueba" if f["decision"] == "aprobar" else "Rechaza"),
                      P(f["fecha"]), P(f["comentario"] or "")])
    el.append(caja(filas, [52 * mm, 24 * mm, 22 * mm, 30 * mm, 50 * mm]))

    el += [Spacer(1, 7 * mm),
           Paragraph(("Esta acta no modifica ninguna deuda: deja constancia firmada de que la deuda exigible es la correcta. "
                      "No altera pagos ni comprobantes electrónicos.") if conf else
                     "Esta acta modifica únicamente deudas. No altera pagos ni comprobantes electrónicos.", PIE),
           Paragraph("Documento interno generado por el sistema. No es un comprobante de pago.", PIE)]

    def _pie(canvas, doc):
        canvas.saveState()
        canvas.setFont("Helvetica", 7); canvas.setFillColor(AZUL_MEDIO)
        canvas.drawString(16 * mm, 9 * mm, "%s — %s" % (nombre_org.title(), a["numero"]))
        canvas.drawRightString(A4[0] - 16 * mm, 9 * mm, "Página %d" % doc.page)
        canvas.restoreState()

    buf = io.BytesIO()
    SimpleDocTemplate(buf, pagesize=A4, topMargin=16 * mm, bottomMargin=16 * mm, leftMargin=16 * mm, rightMargin=16 * mm,
                      title="Acta de conciliación %s" % a["numero"]).build(el, onFirstPage=_pie, onLaterPages=_pie)
    return buf.getvalue(), "%s.pdf" % a["numero"]


def listar_actas(db: Session, org_id: int, estado: str = "pendiente", colegiado_id: int = None, member=None, limite: int = 100) -> list:
    cond, p = ["a.organization_id = :o"], {"o": org_id, "lim": min(max(int(limite), 1), 300)}
    if estado and estado != "todas":
        cond.append("a.estado = :e"); p["e"] = estado
    if colegiado_id:
        cond.append("a.colegiado_id = :c"); p["c"] = colegiado_id
    actas = db.execute(text("""
        SELECT a.*, c.apellidos_nombres, c.codigo_matricula
        FROM actas_conciliacion a JOIN colegiados c ON c.id = a.colegiado_id
        WHERE %s ORDER BY (a.estado='pendiente') DESC, a.created_at DESC LIMIT :lim
    """ % " AND ".join(cond)), p).fetchall()
    if not actas:
        return []
    fs = db.execute(text("""
        SELECT f.acta_id, f.member_id, f.rol, f.decision, f.comentario, f.created_at,
               coalesce(u.name, 'Miembro ' || f.member_id) AS nombre
        FROM acta_firmas f LEFT JOIN members m ON m.id = f.member_id LEFT JOIN users u ON u.id = m.user_id
        WHERE f.acta_id = ANY(:ids) ORDER BY f.created_at, f.id
    """), {"ids": [a.id for a in actas]}).fetchall()
    por_acta = {}
    for f in fs:
        por_acta.setdefault(f.acta_id, []).append(dict(f._mapping))
    return [_fila_acta(a, por_acta.get(a.id, []), member) for a in actas]
