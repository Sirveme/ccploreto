"""
app/services/fraccionamiento_refinanciar_service.py
Núcleo del REFINANCIAMIENTO de un fraccionamiento (tercera salida del ciclo,
independiente de Pérdida).

Diseño aprobado (Decano):
  • Deuda PUENTE = saldo del viejo UNA sola vez (anti-doble-conteo).
  • Linaje consultable: fraccionamientos.refinanciado_por_id (nuevo → viejo).
  • ALCANCE: solo fraccionamientos SANOS (distinct_venc > 1). Los del batch
    (saldo sin conciliar) se RECHAZAN con mensaje claro. Tanda 41: salvo un plan PERDIDO cuya pérdida declaró un acta
    de conciliación ejecutada (el acta ya fijó la deuda: se refinancia su «Saldo por pérdida»).
  • hoy_peru() en los sellos del orquestador.

Tanda 37 (Duilio / Decano, 30-nov-2026) — invariantes sin parámetro:
  • Refinanciar crea una PROPUESTA (como el fraccionamiento de la tanda 34): sin número, sin deuda puente y sin tocar
    el plan anterior. Solo existe la deuda de la cuota inicial.
  • Al confirmarse el pago de la inicial (barrido, botón «Activar plan» o el cobro en Caja), en UN paso: número,
    deuda puente con el saldo VIGENTE en ese momento, plan anterior → 'refinanciado' (o el «Saldo por pérdida» →
    'fraccionada' si el plan era perdido), recálculo si el saldo bajó (misma fórmula; menos cuotas si la cuota queda bajo la mínima, nunca menos de 2),
    flag y Auditoría (`preparar_activacion` + `cerrar_activacion`, llamadas desde fraccionamiento_propuesta).
  • Si la inicial no se paga, la propuesta se descarta a medianoche de Lima (barrido de la tanda 34); el plan
    anterior sigue intacto.
  • Refinanciar nunca rebaja deuda: cualquier rebaja va por acta de conciliación.
Parámetros (sección «refinanciamiento»; sin fila → valor por defecto del código):
  nivel_aprobacion (ninguna | previa | por_umbral; CCPL sin fila = ninguna, otro colegio sin fila = previa),
  umbral_aprobacion (S/), max_por_deuda (0 = sin límite), que_se_puede (activo_al_dia, activo_con_atrasos,
  perdido; por defecto los tres), inicial_pct e inicial_monto_min (vacío = los de Fraccionamiento).
"""
from datetime import datetime, timezone, timedelta
import logging
import re

from sqlalchemy import text
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

PERU_TZ = timezone(timedelta(hours=-5))


def _hoy_peru():
    """Fecha de HOY en zona Perú (UTC-5). Frente timezone: no date.today()."""
    return datetime.now(PERU_TZ).date()


# Tanda 15-17: textos de los mensajes en lenguaje simple (no cambian la lógica).
_ESTADO_TXT = {"activo": "vigente", "completado": "terminado", "perdido": "declarado perdido",
               "refinanciado": "ya refinanciado", "anulado": "anulado", "cancelado": "cancelado",
               "condonada": "condonada", "fraccionada": "dentro de un plan", "compensada": "reemplazada",
               "anulada": "anulada", "exonerada": "exonerada", "justificada": "justificada",
               "propuesta": "en propuesta (pendiente de la cuota inicial)", "descartada": "descartado"}


def _sol(v) -> str:
    """S/ 250 · S/ 250.50 (sin decimales cuando el monto es entero)."""
    v = round(float(v or 0), 2)
    return "S/ {:,.0f}".format(v) if abs(v - round(v)) < 0.005 else "S/ {:,.2f}".format(v)


def _concepto(d) -> str:
    """Nombre de una deuda para un mensaje: concepto y periodo."""
    c = (getattr(d, "concept", None) or "Deuda").strip()
    p = (getattr(d, "period_label", None) or getattr(d, "periodo", None) or "").strip()
    return ("%s %s" % (c, p)).strip() if p and p not in c else c


class RefinanciarError(Exception):
    """Error de dominio del refinanciamiento. status_code/detail para que el
    endpoint lo mapee a HTTPException sin acoplar el core a FastAPI."""
    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


# ════════════════════════════════════════════════════════════════════════════
# Tanda 37 — parámetros
# ════════════════════════════════════════════════════════════════════════════
SECCION = "refinanciamiento"
TIPOS_PLAN = ("activo_al_dia", "activo_con_atrasos", "perdido")
TIPO_TXT = {"activo_al_dia": "vigente y al día", "activo_con_atrasos": "vigente con cuotas atrasadas",
            "perdido": "declarado perdido"}
NIVELES = ("ninguna", "previa", "por_umbral")
CLAVES = ("nivel_aprobacion", "umbral_aprobacion", "max_por_deuda", "que_se_puede", "inicial_pct", "inicial_monto_min",
          "migrado_saldo_incierto", "migrado_cuotas_refuerzo")          # tanda 43: las 2 últimas
# Tanda 43 — plan migrado (una sola fecha de vencimiento) con saldo incierto: qué hace el sistema al refinanciarlo.
MODOS_MIGRADO = ("bloquear", "advertir", "permitir")
MODO_MIGRADO_TXT = {"bloquear": "bloquear (exige conciliar antes)", "advertir": "advertir y registrar",
                    "permitir": "permitir (sin aviso)"}
CUOTAS_REFUERZO_DEFECTO = 12
MOTIVO_RIESGO_MIN = 10
ACCION_SALDO_INCIERTO = "refi_saldo_incierto"     # audit_log_finanzas.accion (informe para Administración)
_PAGO_EN_NOTA = re.compile(r"pag[oó]\s+todo|cancel[oó]|al\s+d[ií]a|pagad[oa]|sin\s+deuda|no\s+debe|ya\s+pag", re.I)
_MARCA_OPERADOR = re.compile(r"\[[A-Z][A-Z_\-]*:\d+\]\s*")    # «[EDIT-SECRETARIA:12345678]» → no se muestra el documento
ROLES_APRUEBAN = ("admin", "tesorero")          # nunca sote
TIPO_REQUIERE = "refi_requiere_aprobacion"   # debt_actions.tipo (máx. 30 caracteres), en la inicial de la propuesta
TIPO_APROBACION = "refi_aprobado"
TIPO_DEUDA_PERDIDA = "saldo_perdida_fraccionamiento"
MSG_FALTA_APROBACION = "Falta la aprobación del refinanciamiento"


def _param(db, clave, org_id, default):
    try:
        from app.services import parametros_service
        v = parametros_service.get_param(db, SECCION, clave, org_id=org_id, default=None)
    except Exception:
        v = None
    return default if v is None else v


def configuracion(db: Session, org_id: int = 1) -> dict:
    """Parámetros del refinanciamiento. Nunca lanza: ante cualquier fallo, el valor por defecto."""
    nivel = str(_param(db, "nivel_aprobacion", org_id, "") or "").strip().lower()
    if nivel not in NIVELES:
        nivel = "ninguna" if org_id == 1 else "previa"   # CCPL sin fila = hoy; otro colegio = previa
    try:
        umbral = max(0.0, float(_param(db, "umbral_aprobacion", org_id, 0) or 0))
    except (TypeError, ValueError):
        umbral = 0.0
    try:
        maximo = max(0, int(float(_param(db, "max_por_deuda", org_id, 0) or 0)))
    except (TypeError, ValueError):
        maximo = 0
    que = [x.strip() for x in str(_param(db, "que_se_puede", org_id, "") or "").split(",") if x.strip() in TIPOS_PLAN]
    pct = _param(db, "inicial_pct", org_id, None)
    piso = _param(db, "inicial_monto_min", org_id, None)
    # Tanda 43: sin fila, CCPL (org 1) = advertir y registrar; otro colegio = bloquear.
    migrado = str(_param(db, "migrado_saldo_incierto", org_id, "") or "").strip().lower()
    if migrado not in MODOS_MIGRADO:
        migrado = "advertir" if org_id == 1 else "bloquear"
    try:
        refuerzo = int(float(_param(db, "migrado_cuotas_refuerzo", org_id, CUOTAS_REFUERZO_DEFECTO)))
    except (TypeError, ValueError):
        refuerzo = CUOTAS_REFUERZO_DEFECTO
    if refuerzo < 1:
        refuerzo = CUOTAS_REFUERZO_DEFECTO
    return {"nivel_aprobacion": nivel, "umbral_aprobacion": umbral, "max_por_deuda": maximo,
            "que_se_puede": que or list(TIPOS_PLAN),
            "inicial_pct": float(pct) if pct is not None else None,
            "inicial_monto_min": float(piso) if piso is not None else None,
            "migrado_saldo_incierto": migrado, "migrado_cuotas_refuerzo": refuerzo}


def requiere_aprobacion(cfg: dict, total: float) -> bool:
    if cfg["nivel_aprobacion"] == "previa":
        return True
    if cfg["nivel_aprobacion"] == "por_umbral":
        return round(float(total or 0), 2) > cfg["umbral_aprobacion"]
    return False


def reglas_refinanciamiento(db: Session, org_id: int = 1) -> dict:
    """Reglas del fraccionamiento con la inicial propia del refinanciamiento (si el Administrador la fijó)."""
    from app.services.fraccionamiento_reglas import reglas
    return reglas(db, org_id, para_refinanciar=True)


# ════════════════════════════════════════════════════════════════════════════
# Tanda 37 — cadena de refinanciamientos
# ════════════════════════════════════════════════════════════════════════════
def ordinal(n: int) -> str:
    n = int(n)
    return "%d.er" % n if n in (1, 3) else "%d.º" % n


def cadena(db: Session, fracc_id: int) -> list:
    """Planes anteriores siguiendo refinanciado_por_id, del inmediato al más antiguo: [{id, numero}]."""
    out, visto = [], {fracc_id}
    actual = db.execute(text("SELECT refinanciado_por_id FROM fraccionamientos WHERE id = :f"), {"f": fracc_id}).scalar()
    while actual and actual not in visto and len(out) < 50:
        visto.add(actual)
        r = db.execute(text("SELECT numero_solicitud, refinanciado_por_id FROM fraccionamientos WHERE id = :f"),
                       {"f": actual}).fetchone()
        if r is None:
            break
        out.append({"id": actual, "numero": r.numero_solicitud or ("plan #%s" % actual)})
        actual = r.refinanciado_por_id
    return out


def texto_cadena(anteriores: list) -> str:
    """«2.º refinanciamiento — viene de FRACC-2026-0016 ← FRACC-2026-0015» (None si no viene de otro plan)."""
    if not anteriores:
        return None
    return "%s refinanciamiento — viene de %s" % (ordinal(len(anteriores)), " ← ".join(a["numero"] for a in anteriores))


def info_plan(db: Session, fracc) -> dict:
    """Para la tarjeta del plan, el PDF y la Auditoría: cadena y, si es propuesta de refinanciamiento, aprobación."""
    ant = cadena(db, fracc.id)
    if not ant:
        return None
    out = {"orden": len(ant), "orden_texto": "%s refinanciamiento" % ordinal(len(ant)), "viene_de": ant[0]["numero"],
           "cadena_texto": texto_cadena(ant)}
    if (getattr(fracc, "estado", "") or "") == "propuesta":
        out.update(_estado_aprobacion(db, fracc.id))
    return out


def _estado_aprobacion(db: Session, fracc_id: int) -> dict:
    req = db.execute(text("SELECT 1 FROM debt_actions WHERE fraccionamiento_id = :f AND tipo = :t LIMIT 1"),
                     {"f": fracc_id, "t": TIPO_REQUIERE}).fetchone() is not None
    apr = db.execute(text("""SELECT a.created_by, a.created_at, u.name FROM debt_actions a LEFT JOIN users u ON u.id = a.created_by
                             WHERE a.fraccionamiento_id = :f AND a.tipo = :t ORDER BY a.id DESC LIMIT 1"""),
                     {"f": fracc_id, "t": TIPO_APROBACION}).fetchone()
    return {"requiere_aprobacion": req, "aprobado": apr is not None,
            "aprobado_por": (apr.name or "usuario %s" % apr.created_by) if apr else None,
            "aprobado_el": apr.created_at.astimezone(PERU_TZ).strftime("%d/%m/%Y %H:%M") if apr and apr.created_at else None}


# ════════════════════════════════════════════════════════════════════════════
# Elegibilidad
# ════════════════════════════════════════════════════════════════════════════
def _es_sano(fracc) -> bool:
    """Marcador de salud: vencimientos escalonados (cronograma real). Igual que
    el detector de pérdida. Excluye el batch 'Importación masiva Excel — Sandra'."""
    distinct_venc = len({
        c.fecha_vencimiento for c in fracc.cuotas if c.fecha_vencimiento is not None
    })
    return distinct_venc > 1


def perdida_por_acta(db: Session, fracc_id: int) -> bool:
    """Tanda 41: True si un ACTA DE CONCILIACIÓN ejecutada declaró la pérdida de este plan (tanda 31). Si la base aún no
    tiene las columnas de la tanda 31 (SQL sin correr), ninguna acta pudo declararla: False. Solo lectura; nunca lanza."""
    try:
        if db.execute(text("""SELECT 1 FROM information_schema.columns
                              WHERE table_name = 'actas_conciliacion' AND column_name = 'declara_perdida'""")).first() is None:
            return False
        return db.execute(text("""SELECT 1 FROM actas_conciliacion
                                  WHERE fraccionamiento_id = :f AND declara_perdida AND estado = 'ejecutada' LIMIT 1"""),
                          {"f": fracc_id}).first() is not None
    except Exception as e:
        logger.warning("[refinanciar] no se pudo leer el acta de pérdida del plan %s: %s", fracc_id, e)
        return False


def confirmada_por_acta(db: Session, fracc) -> bool:
    """Tanda 44: ¿hay un acta de conciliación CONFIRMATORIA («Deuda confirmada sin cambios») EJECUTADA del colegiado,
    posterior a la creación del plan y que confirmó el saldo de ESTE plan? Entonces su saldo ya está verificado
    (reemplaza el aviso de saldo incierto del plan migrado). Solo lectura; nunca lanza."""
    try:
        return db.execute(text("""
            SELECT 1 FROM actas_conciliacion
            WHERE colegiado_id = :c AND estado = 'ejecutada' AND sentido = 'confirma'
              AND cerrada_at >= :desde
              AND detalle_ejecutado @> CAST(:linea AS jsonb)
            LIMIT 1"""), {"c": fracc.colegiado_id, "desde": fracc.created_at,
                          "linea": '[{"tipo": "plan_fraccionamiento", "fraccionamiento_id": %d}]' % int(fracc.id)}).first() is not None
    except Exception as e:
        logger.warning("[refinanciar] no se pudo leer el acta confirmatoria del plan %s: %s", getattr(fracc, "id", "?"), e)
        return False


def apto_para_refinanciar(db: Session, fracc) -> bool:
    """Puerta de «conciliar antes de refinanciar»: plan SANO, o PERDIDO con su pérdida declarada por acta (tanda 41), o
    con su saldo confirmado por un acta confirmatoria posterior al plan (tanda 44)."""
    return (_es_sano(fracc) or ((fracc.estado or "") == "perdido" and perdida_por_acta(db, fracc.id))
            or confirmada_por_acta(db, fracc))


def nota_migracion(db: Session, colegiado_id: int) -> dict:
    """Tanda 43: nota que dejó la secretaria al migrar el fraccionamiento del colegiado (deuda marca «Saldo de
    Fraccionamiento (revisar)», origen 'migracion_xlsx') y si indica pago («PAGÓ TODO», «al día»…). Solo lectura."""
    try:
        filas = db.execute(text("""
            SELECT coalesce(d.concept, ''), coalesce(d.notes, '')
            FROM debts d
            WHERE d.colegiado_id = :c AND d.origen = 'migracion_xlsx'
              AND coalesce(d.concept, '') ILIKE 'Saldo de Fraccionamiento%'      -- la marca que dejó la secretaria
            ORDER BY d.id"""), {"c": colegiado_id}).fetchall()
    except Exception as e:
        logger.warning("[refinanciar] no se pudo leer la nota de migración del colegiado %s: %s", colegiado_id, e)
        return {"texto": None, "indica_pago": False}
    partes = []
    for concepto, notas in filas:
        t = _MARCA_OPERADOR.sub("", ("%s — %s" % (concepto.strip(), notas.strip())).strip(" —"))
        t = re.sub(r"\s+", " ", t).strip()
        if t and t not in partes:
            partes.append(t)
    texto = " | ".join(partes)[:400] or None
    return {"texto": texto, "indica_pago": bool(texto and _PAGO_EN_NOTA.search(texto))}


def info_saldo_incierto(db: Session, fracc, cfg: dict) -> dict:
    """Tanda 43: datos del aviso «saldo de plan migrado con datos inciertos» (la marca «una sola fecha» no se toca)."""
    n_cuotas = sum(1 for c in fracc.cuotas if (c.numero_cuota or 0) >= 1)
    nota = nota_migracion(db, fracc.colegiado_id)
    limite = int(cfg.get("migrado_cuotas_refuerzo") or CUOTAS_REFUERZO_DEFECTO)
    razones = []
    if n_cuotas > limite:
        razones.append("tiene %d cuotas (más de %d)" % (n_cuotas, limite))
    if nota["indica_pago"]:
        razones.append("la nota de la migración indica pago")
    reforzado = bool(razones)
    saldo = saldo_base(db, fracc)
    if reforzado:
        texto = ("RIESGO ALTO: saldo de plan migrado con datos inciertos; se sugiere conciliar. Este plan %s: es posible "
                 "que el colegiado ya haya pagado parte o todo este saldo (%s) en el sistema anterior. Verifique con la "
                 "ficha del sistema anterior antes de continuar." % (" y ".join(razones), _sol(saldo)))
    else:
        texto = ("RIESGO: saldo de plan migrado con datos inciertos; se sugiere conciliar. Este plan viene de la migración "
                 "del sistema anterior (todas sus cuotas con la misma fecha): su saldo (%s) puede no descontar pagos hechos "
                 "antes." % _sol(saldo))
    return {"modo": cfg["migrado_saldo_incierto"], "reforzado": reforzado, "razones": razones, "n_cuotas": n_cuotas,
            "limite_cuotas": limite, "saldo": saldo, "nota_migracion": nota["texto"], "nota_indica_pago": nota["indica_pago"],
            "texto": texto, "motivo_min": MOTIVO_RIESGO_MIN,
            "pide_aceptacion": cfg["migrado_saldo_incierto"] == "advertir"}


def tipo_plan(fracc, hoy=None) -> str:
    """activo_al_dia · activo_con_atrasos · perdido · None (cualquier otro estado)."""
    hoy = hoy or _hoy_peru()
    if fracc.estado == "perdido":
        return "perdido"
    if fracc.estado == "activo":
        atraso = any((not c.pagada) and c.fecha_vencimiento is not None and c.fecha_vencimiento < hoy
                     for c in fracc.cuotas)
        return "activo_con_atrasos" if atraso else "activo_al_dia"
    return None


def saldo_por_perdida(db: Session, fracc_id: int, bloquear: bool = False):
    """Deuda «Saldo por pérdida» del plan perdido, aún cobrable y fuera de otro plan (ORM) o None."""
    from app.models_debt_management import Debt
    did = db.execute(text("""
        SELECT id FROM debts
        WHERE fraccionamiento_id_origen = :f AND debt_type = :t AND fraccionamiento_id IS NULL
          AND status IN ('pending', 'partial') AND coalesce(estado_gestion, 'vigente') IN ('vigente', 'en_cobranza')
          AND balance > 0
        ORDER BY id LIMIT 1"""), {"f": fracc_id, "t": TIPO_DEUDA_PERDIDA}).scalar()
    if not did:
        return None
    q = db.query(Debt).filter(Debt.id == did)
    return (q.with_for_update() if bloquear else q).first()


def saldo_base(db: Session, fracc) -> float:
    """Lo que se refinancia del plan: su saldo pendiente (activo) o su «Saldo por pérdida» (perdido)."""
    if fracc.estado == "perdido":
        sp = saldo_por_perdida(db, fracc.id)
        return round(float(sp.balance or 0), 2) if sp else 0.0
    return round(float(fracc.saldo_pendiente or 0), 2)


def verificar_elegible(db: Session, old, cfg: dict = None) -> dict:
    """Valida si el plan se puede refinanciar. Devuelve {tipo, orden, anteriores}. Lanza RefinanciarError."""
    from app.models_debt_management import Fraccionamiento
    cfg = cfg or configuracion(db, old.organization_id)
    tipo = tipo_plan(old)
    if tipo is None:
        raise RefinanciarError(409, f"Este plan está {_ESTADO_TXT.get(old.estado, old.estado)}: solo se puede refinanciar "
                                    "un plan vigente o declarado perdido.")
    if tipo not in cfg["que_se_puede"]:
        permitidos = ", ".join(TIPO_TXT[t] for t in cfg["que_se_puede"])
        raise RefinanciarError(409, f"Según Parámetros no se puede refinanciar un plan {TIPO_TXT[tipo]}. "
                                    f"Hoy se permite: {permitidos}.")
    # GATE de alcance: solo SANOS. Batch (dv<=1) → conciliación previa. Tanda 41: un plan perdido por ACTA ya está
    # conciliado (el acta fijó su saldo por pérdida): no se le exige otra conciliación.
    # Tanda 43: el plan migrado (saldo incierto) ya no se bloquea siempre: depende de Parámetros
    # (bloquear | advertir y registrar | permitir). La marca «una sola fecha» no se toca.
    incierto = None
    if not apto_para_refinanciar(db, old):
        if cfg.get("migrado_saldo_incierto", "bloquear") == "bloquear":
            raise RefinanciarError(409, f"El plan {old.numero_solicitud} necesita conciliar su deuda antes de refinanciar.")
        incierto = info_saldo_incierto(db, old, cfg)
    # Tanda 13: si el colegiado tiene OTRO plan activo (p. ej. uno del lote migrado por la misma deuda),
    # refinanciar este dejaría vivo el duplicado → requiere conciliación primero.
    otro = db.query(Fraccionamiento).filter(
        Fraccionamiento.colegiado_id == old.colegiado_id,
        Fraccionamiento.estado.in_(["activo", "propuesta"]),   # tanda 34: una propuesta también cuenta
        Fraccionamiento.id != old.id,
    ).first()
    if otro is not None:
        if (otro.estado or "") == "propuesta":
            raise RefinanciarError(409, "El colegiado ya tiene una propuesta pendiente de pago de la cuota inicial "
                                        f"({_sol(otro.cuota_inicial)}). Cóbrela o espere: si no se paga, se descarta sola "
                                        "a medianoche.")
        raise RefinanciarError(409, "El colegiado tiene otro plan vigente; puede ser la misma deuda dos veces. "
                                    "Hay que conciliar su deuda antes de refinanciar.")
    if tipo == "perdido" and saldo_por_perdida(db, old.id) is None:
        raise RefinanciarError(409, f"El saldo por pérdida de {old.numero_solicitud} ya no está pendiente (pagado o dentro "
                                    "de otro plan): no hay nada que refinanciar.")
    anteriores = cadena(db, old.id)
    orden = len(anteriores) + 1
    if cfg["max_por_deuda"] and orden > cfg["max_por_deuda"]:
        de_donde = (" Este plan ya es el %s." % texto_cadena(anteriores)) if anteriores else ""
        raise RefinanciarError(409, "Esta deuda ya llegó al máximo de %d refinanciamiento%s fijado en Parámetros.%s"
                                    % (cfg["max_por_deuda"], "" if cfg["max_por_deuda"] == 1 else "s", de_donde))
    return {"tipo": tipo, "orden": orden, "anteriores": anteriores, "saldo_incierto": incierto}


def _planificar_refinanciamiento(
    db: Session,
    fracc_viejo_id: int,
    deudas_adicionales_ids,
    monto_inicial: float,
    num_cuotas: int,
) -> dict:
    """FASE READ-ONLY (sin escrituras, sin locks): valida y consolida. Devuelve el
    'plan'. Lanza RefinanciarError si algo no cuadra."""
    from app.models_debt_management import Debt, Fraccionamiento
    from app.services.fraccionamiento_service import _resolver_parametros_fracc
    from app.services.fraccionamiento_reglas import inicial_minima

    old = db.query(Fraccionamiento).filter(Fraccionamiento.id == fracc_viejo_id).first()
    if not old:
        raise RefinanciarError(404, "No se encontró el plan que quiere refinanciar.")
    colegiado = old.colegiado
    if colegiado is None:
        raise RefinanciarError(404, "No se encontró al colegiado de este plan.")

    cfg = configuracion(db, old.organization_id)
    eleg = verificar_elegible(db, old, cfg)

    deuda_min, cuota_mensual_min, max_cuotas, _pct_fracc = \
        _resolver_parametros_fracc(db, old.organization_id)

    if not (2 <= num_cuotas <= max_cuotas):
        raise RefinanciarError(400, f"Elija entre 2 y {max_cuotas} cuotas.")

    # ── Consolidación (anti-doble-conteo) ──
    sp = saldo_por_perdida(db, old.id) if eleg["tipo"] == "perdido" else None
    old_saldo = round(float(sp.balance or 0), 2) if sp is not None else round(float(old.saldo_pendiente or 0), 2)

    adicionales = []
    ids = [i for i in dict.fromkeys(deudas_adicionales_ids or []) if not (sp is not None and i == sp.id)]
    if ids:
        adicionales = db.query(Debt).filter(
            Debt.id.in_(ids),
            Debt.colegiado_id == colegiado.id,
        ).all()
        encontradas = {d.id for d in adicionales}
        faltantes = set(ids) - encontradas
        if faltantes:
            raise RefinanciarError(400, "Alguna de las deudas elegidas ya no está disponible. Cierre y vuelva a abrir Refinanciar.")
        for d in adicionales:
            # guard anti-doble-conteo: no puede estar ya en un fracc ni resuelta
            if d.fraccionamiento_id is not None:
                raise RefinanciarError(400, f"«{_concepto(d)}» ya está dentro de un plan: no se puede sumar.")
            if d.estado_gestion not in ("vigente", "en_cobranza"):
                raise RefinanciarError(400, f"«{_concepto(d)}» ya no se cobra (está {_ESTADO_TXT.get(d.estado_gestion, d.estado_gestion)}): no se puede sumar.")
            if float(d.balance or 0) <= 0:
                raise RefinanciarError(400, f"«{_concepto(d)}» ya está pagada: no se puede sumar.")

    total_adicionales = round(sum(float(d.balance or 0) for d in adicionales), 2)
    total = round(old_saldo + total_adicionales, 2)  # ← saldo viejo UNA vez

    if total < deuda_min:
        raise RefinanciarError(400, f"El total ({_sol(total)}) no llega al mínimo para fraccionar ({_sol(deuda_min)}).")
    if monto_inicial >= total:
        raise RefinanciarError(400, "La cuota inicial cubre toda la deuda: en ese caso no hace falta un plan, cóbrela directamente en Caja.")

    # Factibilidad de la cuota mensual
    saldo = round(total - monto_inicial, 2)
    # Sin céntimos (tanda 8): mismo reparto que crear_fraccionamiento.
    from app.utils.cuotas_enteras import repartir, texto_cuotas
    montos = repartir(saldo, num_cuotas)
    mensual = montos[0] if montos else 0.0
    if mensual < cuota_mensual_min:
        # Tanda 12: aviso en términos simples, evaluando la cuota REGULAR (la más baja).
        import math as _m
        _min_ent = _m.ceil(float(cuota_mensual_min))
        _k = int(_m.floor(round(saldo / _min_ent, 6))) if _min_ent > 0 else num_cuotas
        _smin = texto_cuotas([float(cuota_mensual_min)]).split("de ", 1)[1]
        raise RefinanciarError(
            400,
            (f"Con la cuota mínima de {_smin}, esta deuda admite hasta {_k} cuotas." if _k >= 2 else
             f"Con la cuota mínima de {_smin}, esta deuda no alcanza para 2 cuotas: baje la inicial.")
            + f" Con {num_cuotas} cuotas, cada una sería de S/ {mensual:,.0f}."
        )

    # Inicial sugerida: fórmula congelada (ceil(total × %)) + piso en soles; tanda 37: con los valores propios del
    # refinanciamiento si el Administrador los fijó (si no, los del fraccionamiento).
    R = reglas_refinanciamiento(db, old.organization_id)
    minimo_inicial = inicial_minima(total, R)
    inicial_bajo_min = monto_inicial < minimo_inicial - 0.009
    inicial_bloquea = bool(R.get("inicial_minima_bloquea"))
    pct_txt = ("{:g} %".format(round(R["inicial_pct"] * 100, 4)) +
               (" o " + _sol(R["inicial_monto_min"]) if R["inicial_monto_min"] > 0 else ""))
    req = requiere_aprobacion(cfg, total)

    return {
        "fracc_viejo_id": old.id,
        "numero_solicitud_viejo": old.numero_solicitud,
        "colegiado_id": colegiado.id,
        "condicion_previa": colegiado.condicion,
        "tipo_plan": eleg["tipo"],
        "tipo_texto": TIPO_TXT[eleg["tipo"]],
        "saldo_perdida_id": sp.id if sp is not None else None,
        "orden": eleg["orden"],
        "orden_texto": "%s refinanciamiento" % ordinal(eleg["orden"]),
        "cadena_texto": texto_cadena([{"numero": old.numero_solicitud or "plan #%s" % old.id}] + eleg["anteriores"]),
        "nivel_aprobacion": cfg["nivel_aprobacion"],
        "requiere_aprobacion": req,
        "old_saldo": old_saldo,
        "adicionales_ids": [d.id for d in adicionales],
        "total_adicionales": total_adicionales,
        "total_consolidado": total,
        "num_cuotas": num_cuotas,
        "monto_inicial": round(float(monto_inicial), 2),
        "saldo_a_fraccionar": saldo,
        "monto_mensual": mensual,
        "monto_ultima": montos[-1] if montos else 0.0,
        "texto_cuotas": texto_cuotas(montos),
        # Tanda 12: línea de cuadre "Inicial S/ 52 + cuotas S/ 208 = Total S/ 260".
        "texto_cuadre": "Inicial %s + cuotas %s = Total %s" % (
            texto_cuotas([round(float(monto_inicial), 2)]).split("de ", 1)[1],
            texto_cuotas([round(sum(montos), 2)]).split("de ", 1)[1],
            texto_cuotas([round(float(monto_inicial) + sum(montos), 2)]).split("de ", 1)[1]),
        "minimo_inicial_20": minimo_inicial,
        "inicial_pct_texto": pct_txt,
        "inicial_propia": cfg["inicial_pct"] is not None or cfg["inicial_monto_min"] is not None,
        "inicial_bajo_min": inicial_bajo_min,
        "advertencia_20": inicial_bajo_min and not inicial_bloquea,
        "bloquearia_20": inicial_bajo_min and inicial_bloquea,
        "orden_ejecucion": "propuesta -> (pago de la inicial) -> puente + cerrar viejo + activar",
        "saldo_incierto": eleg.get("saldo_incierto"),          # tanda 43
    }


# ════════════════════════════════════════════════════════════════════════════
# Crear la PROPUESTA (tanda 37)
# ════════════════════════════════════════════════════════════════════════════
def _ejecutar_refinanciamiento(
    db: Session,
    plan: dict,
    user_id,
    monto_cuota_mensual=None,
    metodo_pago_inicial: str = "efectivo",
    operacion_inicial=None,
    reevaluar_habilidad: bool = True,
    acepta_riesgo: bool = False,
    motivo_riesgo: str = None,
    actor_rol: str = None,
) -> dict:
    """Crea la PROPUESTA de refinanciamiento. Una transacción (commit al final). No toca el plan anterior."""
    from dateutil.relativedelta import relativedelta
    from app.models import Colegiado
    from app.models_debt_management import Debt, DebtAction
    from app.services.fraccionamiento_propuesta import auditar, crear_propuesta, descartar_si_vencida
    from app.services.fraccionamiento_service import dia_vencimiento_plan, primer_vencimiento
    from app.utils.cuotas_enteras import repartir

    if plan.get("bloquearia_20"):
        raise RefinanciarError(400, "La cuota inicial (S/ %.2f) es menor a la mínima de S/ %.2f fijada en Parámetros."
                                    % (plan["monto_inicial"], plan["minimo_inicial_20"]))
    # Tanda 43: plan migrado en modo «advertir»: casilla «Entiendo el riesgo» + motivo, antes de escribir nada.
    incierto = plan.get("saldo_incierto")
    motivo_riesgo = (motivo_riesgo or "").strip()
    if incierto and incierto["pide_aceptacion"] and (not acepta_riesgo or len(motivo_riesgo) < MOTIVO_RIESGO_MIN):
        raise RefinanciarError(400, "Este plan viene de la migración y su saldo es incierto: para crear la propuesta marque "
                                    "«Entiendo el riesgo» y escriba el motivo (mínimo %d caracteres)." % MOTIVO_RIESGO_MIN)
    # Una propuesta de un día anterior sin pagar se descarta antes (hace su propio commit; aún no se escribió nada).
    descartar_si_vencida(db, plan["colegiado_id"])

    # 1. Re-validar el viejo BAJO LOCK (FOR UPDATE): mismo estado y nada nuevo en el colegiado.
    old = db.execute(text("""
        SELECT id, colegiado_id, organization_id, numero_solicitud, estado, saldo_pendiente
        FROM fraccionamientos WHERE id = :fid FOR UPDATE
    """), {"fid": plan["fracc_viejo_id"]}).fetchone()
    esperado = "perdido" if plan["tipo_plan"] == "perdido" else "activo"
    if not old or old.estado != esperado:
        raise RefinanciarError(409, "El plan cambió mientras lo revisaba. Cierre y vuelva a abrir Refinanciar.")
    otro = db.execute(text("""SELECT 1 FROM fraccionamientos WHERE colegiado_id = :c AND id <> :f
                              AND estado IN ('activo', 'propuesta') LIMIT 1"""),
                      {"c": old.colegiado_id, "f": old.id}).fetchone()
    if otro:
        raise RefinanciarError(409, "El colegiado ya tiene otro plan o una propuesta pendiente. Cierre y vuelva a abrir Refinanciar.")

    colegiado = db.query(Colegiado).filter(Colegiado.id == plan["colegiado_id"]).first()
    deudas = []
    if plan["saldo_perdida_id"]:
        sp = saldo_por_perdida(db, old.id, bloquear=True)
        if sp is None or sp.id != plan["saldo_perdida_id"]:
            raise RefinanciarError(409, "El saldo por pérdida cambió mientras lo revisaba. Cierre y vuelva a abrir Refinanciar.")
        deudas.append(sp)
    if plan["adicionales_ids"]:
        deudas += db.query(Debt).filter(Debt.id.in_(plan["adicionales_ids"])).order_by(Debt.id).with_for_update().all()

    hoy = _hoy_peru()
    n = int(plan["num_cuotas"])
    primer = primer_vencimiento(hoy, dia_vencimiento_plan(db, old.organization_id))
    montos = repartir(plan["saldo_a_fraccionar"], n)
    nota = "[REFINANCIAMIENTO] %s de %s (%s)" % (plan["orden_texto"], old.numero_solicitud, plan["tipo_texto"])
    adv = None
    if plan.get("advertencia_20"):
        adv = ("Cuota inicial S/ %.2f por debajo de la SUGERIDA S/ %.2f (%s). Inicial de monto libre: se registra igual."
               % (plan["monto_inicial"], plan["minimo_inicial_20"], plan["inicial_pct_texto"]))
    p = crear_propuesta(db, colegiado=colegiado, deudas_qs=deudas, total=plan["total_consolidado"],
                        monto_inicial=plan["monto_inicial"], n_cuotas=n, monto_mensual=montos[0],
                        saldo=plan["saldo_a_fraccionar"], fecha_fin=primer + relativedelta(months=n - 1),
                        created_by_user_id=user_id, nota_audit=nota, advertencia_inicial=adv, commit=False)
    nuevo = p["fraccionamiento"]
    # Linaje: el nuevo VIENE del viejo (SQL crudo: la columna NO está mapeada en el ORM a propósito).
    db.execute(text("UPDATE fraccionamientos SET refinanciado_por_id = :old WHERE id = :new"),
               {"old": old.id, "new": nuevo.id})
    if plan["requiere_aprobacion"]:
        db.add(DebtAction(organization_id=old.organization_id, debt_id=p["cuota_inicial_debt_id"], fraccionamiento_id=nuevo.id,
                          tipo=TIPO_REQUIERE, created_by=user_id,
                          descripcion=("Requiere aprobación (Parámetros: %s) antes de cobrar la cuota inicial."
                                       % plan["nivel_aprobacion"])[:500]))
    auditar(db, accion="fracc_refinanciamiento_propuesto", entidad_tipo="fraccionamientos", entidad_id=nuevo.id,
            colegiado_id=old.colegiado_id, monto=float(plan["total_consolidado"] or 0), actor_id=user_id,
            org_id=old.organization_id, plan="Propuesta (%s) de %s" % (plan["orden_texto"], old.numero_solicitud),
            motivo="Refinanciamiento propuesto: %s %s + %d deuda(s) adicional(es); inicial S/ %.2f pendiente. "
                   "El plan anterior no cambia hasta que se pague la inicial."
                   % ("saldo por pérdida de" if plan["tipo_plan"] == "perdido" else "saldo del plan",
                      old.numero_solicitud, len(plan["adicionales_ids"] or []), float(plan["monto_inicial"] or 0)),
            cambios={"plan_anterior": {"antes": old.estado, "despues": "%s (sin cambios hasta el pago)" % old.estado},
                     "propuesta": {"antes": "—", "despues": "%s, %s" % (plan["orden_texto"], plan["texto_cuotas"])},
                     "cadena": {"antes": "—", "despues": plan["cadena_texto"]},
                     "aprobacion": {"antes": "—", "despues": ("requerida (%s)" % plan["nivel_aprobacion"])
                                    if plan["requiere_aprobacion"] else "no requerida"},
                     "total_consolidado": {"antes": "—", "despues": float(plan["total_consolidado"] or 0)}})
    if incierto:
        # Tanda 43: quién aceptó el riesgo, cuándo (created_at), el saldo, el motivo y la nota de la migración.
        auditar(db, accion=ACCION_SALDO_INCIERTO, entidad_tipo="fraccionamientos", entidad_id=nuevo.id,
                colegiado_id=old.colegiado_id, monto=float(incierto["saldo"] or 0), actor_id=user_id, actor_rol=actor_rol,
                org_id=old.organization_id, plan="Propuesta de %s (plan migrado)" % old.numero_solicitud,
                motivo=(motivo_riesgo or "(sin motivo: Parámetros = permitir)"),
                cambios={"plan_migrado": {"antes": "—", "despues": old.numero_solicitud},
                         "saldo_incierto": {"antes": "—", "despues": float(incierto["saldo"] or 0)},
                         "total_refinanciado": {"antes": "—", "despues": float(plan["total_consolidado"] or 0)},
                         "modo": {"antes": "—", "despues": MODO_MIGRADO_TXT.get(incierto["modo"], incierto["modo"])},
                         "riesgo_aceptado": {"antes": "—", "despues": "sí" if incierto["pide_aceptacion"] else "no se pidió"},
                         "aviso_reforzado": {"antes": "—", "despues": ("sí: " + "; ".join(incierto["razones"]))
                                             if incierto["reforzado"] else "no"},
                         "n_cuotas_plan_migrado": {"antes": "—", "despues": incierto["n_cuotas"]},
                         "nota_migracion": {"antes": "—", "despues": incierto["nota_migracion"] or "(sin nota)"}})
    db.commit()

    logger.info("REFINANCIAMIENTO PROPUESTO fracc %s -> propuesta %s por user=%s: total=%s inicial=%s adic=%s",
                old.numero_solicitud, nuevo.id, user_id, plan["total_consolidado"], plan["monto_inicial"],
                plan["adicionales_ids"])
    msg = ("Propuesta de refinanciamiento creada (%s). El plan %s no cambia hasta que se pague la cuota inicial de "
           "S/ %.2f; si no se paga hoy, la propuesta se descarta sola a medianoche."
           % (plan["orden_texto"], old.numero_solicitud, plan["monto_inicial"]))
    if plan["requiere_aprobacion"]:
        msg += " Requiere aprobación (administrador o tesorero) antes de cobrar la inicial."
    return {
        "ok": True,
        "propuesta": True,
        "fracc_viejo_id": old.id,
        "fracc_nuevo_id": nuevo.id,
        "numero_solicitud_nuevo": None,
        "refinanciado_por_id": old.id,
        "total_consolidado": plan["total_consolidado"],
        "cronograma": p["cronograma"],
        "advertencia_inicial": adv,
        "pago_inicial": None,
        "reevaluacion_habilidad": None,
        "inicial_pendiente": True,
        "cuota_inicial_debt_id": p["cuota_inicial_debt_id"],
        "monto_inicial": plan["monto_inicial"],
        "orden_texto": plan["orden_texto"],
        "cadena_texto": plan["cadena_texto"],
        "requiere_aprobacion": plan["requiere_aprobacion"],
        "mensaje": msg,
    }


def refinanciar_core(
    db: Session,
    fracc_viejo_id: int,
    deudas_adicionales_ids,
    monto_inicial: float,
    num_cuotas: int,
    user_id,
    monto_cuota_mensual=None,
    metodo_pago_inicial: str = "efectivo",
    operacion_inicial=None,
    reevaluar_habilidad: bool = True,
    acepta_riesgo: bool = False,
    motivo_riesgo: str = None,
    actor_rol: str = None,
) -> dict:
    """Tanda 37: crea la PROPUESTA de refinanciamiento (el plan anterior no cambia hasta el pago de la inicial).
    Atómico. Lanza RefinanciarError en los casos inválidos. Tanda 43: acepta_riesgo/motivo_riesgo para un plan
    migrado con saldo incierto (Parámetros = advertir)."""
    plan = _planificar_refinanciamiento(
        db, fracc_viejo_id, deudas_adicionales_ids, monto_inicial, num_cuotas)
    try:
        return _ejecutar_refinanciamiento(
            db, plan, user_id,
            monto_cuota_mensual=monto_cuota_mensual,
            metodo_pago_inicial=metodo_pago_inicial,
            operacion_inicial=operacion_inicial,
            reevaluar_habilidad=reevaluar_habilidad,
            acepta_riesgo=acepta_riesgo,
            motivo_riesgo=motivo_riesgo,
            actor_rol=actor_rol,
        )
    except Exception:
        db.rollback()   # atomicidad: cualquier fallo revierte TODO
        raise


# ════════════════════════════════════════════════════════════════════════════
# Aprobación («previa» / «por umbral»)
# ════════════════════════════════════════════════════════════════════════════
def aprobar(db: Session, fracc_id: int, *, user_id, rol: str) -> dict:
    from app.models_debt_management import DebtAction, Fraccionamiento
    from app.services.fraccionamiento_propuesta import auditar, _inicial
    if (rol or "") not in ROLES_APRUEBAN:
        raise RefinanciarError(403, "Aprueba un refinanciamiento solo el administrador o el tesorero.")
    f = db.query(Fraccionamiento).filter(Fraccionamiento.id == fracc_id).with_for_update().first()
    if f is None:
        raise RefinanciarError(404, "No se encontró la propuesta.")
    viene = db.execute(text("SELECT refinanciado_por_id FROM fraccionamientos WHERE id = :f"), {"f": f.id}).scalar()
    if (f.estado or "") != "propuesta" or not viene:
        raise RefinanciarError(409, "Solo se aprueba una propuesta de refinanciamiento pendiente.")
    est = _estado_aprobacion(db, f.id)
    if not est["requiere_aprobacion"]:
        raise RefinanciarError(409, "Esta propuesta no requiere aprobación.")
    if est["aprobado"]:
        raise RefinanciarError(409, "Ya fue aprobada por %s." % est["aprobado_por"])
    if user_id is not None and f.created_by == user_id:
        raise RefinanciarError(409, "La aprueba una persona distinta de quien la creó.")
    ini = _inicial(db, f.id)
    db.add(DebtAction(organization_id=f.organization_id, debt_id=ini.id if ini else None, fraccionamiento_id=f.id,
                      tipo=TIPO_APROBACION, created_by=user_id, descripcion="Refinanciamiento aprobado (%s)." % rol))
    viejo = db.execute(text("SELECT numero_solicitud FROM fraccionamientos WHERE id = :f"), {"f": viene}).scalar()
    auditar(db, accion="fracc_refinanciamiento_aprobado", entidad_tipo="fraccionamientos", entidad_id=f.id,
            colegiado_id=f.colegiado_id, monto=float(f.deuda_total_original or 0), actor_id=user_id, actor_rol=rol,
            org_id=f.organization_id, plan="Propuesta de refinanciamiento de %s" % viejo,
            motivo="Aprobación del refinanciamiento: ya se puede cobrar la cuota inicial.",
            cambios={"aprobacion": {"antes": "pendiente", "despues": "aprobada"}})
    db.commit()
    return {"ok": True, "mensaje": "Refinanciamiento aprobado: ya se puede cobrar la cuota inicial."}


# ════════════════════════════════════════════════════════════════════════════
# Activación (la llama fraccionamiento_propuesta._activar_core; SIN commit)
# ════════════════════════════════════════════════════════════════════════════
def preparar_activacion(db: Session, fracc, viejo_id: int, rel: list) -> dict:
    """Con la inicial ya pagada: valida, crea la deuda puente / toma el «Saldo por pérdida», cierra el plan anterior y,
    si el saldo bajó, recalcula las cuotas del nuevo con la misma fórmula. Devuelve las deudas que el plan nuevo
    absorbe. Lanza _NoSeActiva si algo no cuadra (el plan anterior queda intacto: todo va en la misma transacción)."""
    from app.models_debt_management import Debt
    from app.services.fraccionamiento_propuesta import _NoSeActiva
    from app.services.fraccionamiento_service import dia_vencimiento_plan, primer_vencimiento
    from app.utils.cuotas_enteras import repartir, texto_cuotas
    from dateutil.relativedelta import relativedelta

    est = _estado_aprobacion(db, fracc.id)
    if est["requiere_aprobacion"] and not est["aprobado"]:
        raise _NoSeActiva(MSG_FALTA_APROBACION + " (administrador o tesorero) antes de cobrar la cuota inicial.")
    old = db.execute(text("""SELECT id, colegiado_id, organization_id, numero_solicitud, estado, saldo_pendiente
                             FROM fraccionamientos WHERE id = :f FOR UPDATE"""), {"f": viejo_id}).fetchone()
    if old is None:
        raise _NoSeActiva("No se encontró el plan que se refinancia.")
    hoy = _hoy_peru()
    ahora = datetime.now(PERU_TZ)
    originales = db.query(Debt).filter(Debt.id.in_([r.debt_id for r in rel])).with_for_update().all() if rel else []
    malas = [d for d in originales if (d.status or "") not in ("pending", "partial")
             or (d.estado_gestion or "vigente") not in ("vigente", "en_cobranza") or d.fraccionamiento_id is not None]
    if malas or len(originales) != len(rel):
        raise _NoSeActiva("Cambiaron deudas de la propuesta desde que se creó (%s): hay que revisarlas a mano."
                          % (", ".join("%s %s" % (d.concept or d.id, d.status) for d in malas[:4]) or "faltan deudas"))
    if old.estado == "perdido":
        # Toma el «Saldo por pérdida» (ya está entre las deudas de la propuesta). El plan perdido sigue «perdido».
        if not any((d.debt_type or "") == TIPO_DEUDA_PERDIDA for d in originales):
            raise _NoSeActiva("El saldo por pérdida de %s ya no está pendiente: hay que revisarlo a mano." % old.numero_solicitud)
        total_actual = round(sum(float(d.balance or 0) for d in originales), 2)
        cierre = {"plan_anterior": {"antes": "perdido", "despues": "perdido (su saldo por pérdida pasa al plan nuevo)"}}
    elif old.estado == "activo":
        saldo_viejo = round(float(old.saldo_pendiente or 0), 2)
        if saldo_viejo <= 0:
            raise _NoSeActiva("El plan %s ya no tiene saldo: hay que revisarlo a mano." % old.numero_solicitud)
        # Deuda PUENTE = saldo viejo UNA vez, el VIGENTE ahora.
        puente = Debt(
            organization_id=old.organization_id, colegiado_id=old.colegiado_id,
            concept=f"Saldo refinanciado de {old.numero_solicitud}", periodo=None,
            period_label=f"Refinanciamiento de {old.numero_solicitud}", debt_type="cuota_ordinaria",
            amount=saldo_viejo, balance=saldo_viejo, status="pending", estado_gestion="vigente",
            fecha_generacion=hoy, origen="refinanciamiento",
            notes=f"[REFINANCIAMIENTO] puente del fracc {old.numero_solicitud} (id {old.id}) — {ahora:%d/%m/%Y %H:%M}",
            created_by=fracc.created_by)
        db.add(puente)
        db.flush()
        # CERRAR EL VIEJO (como antes): cancelar sus cuotas espejo + estado refinanciado + saldo 0.
        for cd in db.execute(text("SELECT id FROM debts WHERE fraccionamiento_id = :fid"), {"fid": old.id}).fetchall():
            db.execute(text("""
                UPDATE debts SET balance = 0, status = 'cancelled', estado_gestion = 'anulada',
                       updated_at = NOW(),
                       notes = COALESCE(notes,'') || E'\\n[REFINANCIADO] cuota trasladada al nuevo plan'
                WHERE id = :did
            """), {"did": cd.id})
        db.execute(text("""UPDATE fraccionamientos SET estado = 'refinanciado', saldo_pendiente = 0, updated_at = NOW()
                           WHERE id = :fid"""), {"fid": old.id})
        total_actual = round(saldo_viejo + sum(float(d.balance or 0) for d in originales), 2)
        originales = [puente] + originales
        cierre = {"plan_anterior": {"antes": "activo", "despues": "refinanciado"},
                  "deuda_puente": {"antes": "—", "despues": saldo_viejo}}
    else:
        raise _NoSeActiva("El plan %s ya no está vigente (está %s): hay que revisarlo a mano."
                          % (old.numero_solicitud, _ESTADO_TXT.get(old.estado, old.estado)))

    original = round(float(fracc.deuda_total_original or 0), 2)
    recalculo = None
    if total_actual > original + 0.01:
        raise _NoSeActiva("La deuda subió desde la propuesta (era S/ %.2f y ahora es S/ %.2f): hay que revisarla a mano."
                          % (original, total_actual))
    if total_actual < original - 0.01:
        # Decisión de Duilio: recalcular con la misma fórmula; la inicial no cambia.
        restante = round(total_actual - float(fracc.cuota_inicial or 0), 2)
        if restante <= 0:
            raise _NoSeActiva("La cuota inicial pagada ya cubre todo el saldo actual (S/ %.2f): hay que revisarlo a mano."
                              % total_actual)
        n_antes = int(fracc.num_cuotas or 0)
        n = n_antes
        # Decisión de Duilio (30-nov): si la cuota regular (soles enteros hacia abajo) queda bajo la cuota mínima,
        # se reduce el número de cuotas hasta respetarla, nunca por debajo de 2 cuotas.
        cuota_min = float(reglas_refinanciamiento(db, fracc.organization_id or 1).get("cuota_min") or 0)
        if cuota_min > 0:
            while n > 2 and int(restante / n + 1e-9) < cuota_min:
                n -= 1
        if restante < n:
            n = max(1, int(restante))
        montos = repartir(restante, n)
        antes_txt = "S/ %.2f — %s" % (original, texto_cuotas(repartir(float(fracc.saldo_a_fraccionar or 0),
                                                                      int(fracc.num_cuotas or 0))))
        fracc.deuda_total_original = total_actual
        fracc.saldo_a_fraccionar = restante
        fracc.saldo_pendiente = total_actual
        fracc.num_cuotas = n
        fracc.monto_cuota = montos[0]
        primer = primer_vencimiento(fracc.fecha_solicitud or hoy, dia_vencimiento_plan(db, fracc.organization_id))
        fracc.fecha_fin_estimada = primer + relativedelta(months=n - 1)
        recalculo = {"antes": antes_txt, "despues": "S/ %.2f — %s" % (total_actual, texto_cuotas(montos))}
        if n != n_antes:
            recalculo["num_cuotas"] = {"antes": n_antes, "despues": n,
                                       "motivo": "cuota mínima S/ %g" % cuota_min if cuota_min > 0 else "saldo menor"}
    anteriores = cadena(db, fracc.id)
    orden_texto = "%s refinanciamiento" % ordinal(max(1, len(anteriores)))
    return {"originales": originales, "viejo": old, "cierre": cierre, "recalculo": recalculo,
            "orden_texto": orden_texto, "cadena_texto": texto_cadena(anteriores),
            "nota": "[REFINANCIAMIENTO] %s de %s" % (orden_texto, old.numero_solicitud)}


def cerrar_activacion(db: Session, fracc, prep: dict, numero: str, usuario_id=None, origen: str = "barrido") -> None:
    """Después de numerar y crear las cuotas: flag y Auditoría (con la cadena). SIN commit."""
    from app.services.fraccionamiento_propuesta import auditar
    from app.services.politicas_financieras import refrescar_flag_fraccionamiento
    db.flush()
    refrescar_flag_fraccionamiento(db, fracc.colegiado_id)
    old = prep["viejo"]
    cambios = dict(prep["cierre"] or {})
    cambios["plan_nuevo"] = {"antes": "propuesta", "despues": "%s (%s)" % (numero, prep["orden_texto"])}
    cambios["cadena"] = {"antes": "—", "despues": prep["cadena_texto"]}
    if prep["recalculo"]:
        cambios["recalculado"] = prep["recalculo"]
    auditar(db, accion="fracc_refinanciado", entidad_tipo="fraccionamientos", entidad_id=old.id,
            colegiado_id=old.colegiado_id, monto=float(fracc.deuda_total_original or 0), actor_id=usuario_id,
            actor_respaldo=fracc.created_by, org_id=old.organization_id,
            plan="%s → %s (%s)" % (old.numero_solicitud, numero, prep["orden_texto"]),
            motivo="Refinanciamiento activado al pagarse la cuota inicial (S/ %.2f, %s)%s"
                   % (float(fracc.cuota_inicial or 0), origen,
                      "; saldo menor que en la propuesta: cuotas recalculadas con la misma fórmula" if prep["recalculo"] else ""),
            cambios=cambios)
