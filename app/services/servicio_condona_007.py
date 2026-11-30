"""
app/services/servicio_condona_007.py
Acuerdo 007 — condonación de deudas hasta 2019 AL PAGAR LA CUOTA INICIAL de un fraccionamiento (tanda 27).

REGLA (zona intocable 7; texto técnico: ColegiosPro_Arquitectura_2026.docx §5):
  Se condonan, a quien formaliza un fraccionamiento de su deuda 2020 en adelante y paga la cuota inicial:
    - cuotas ordinarias de periodo 2019 o anterior (corte FIJO: zona intocable 7);
    - multas de inasistencia a asamblea (MULT-INA) hasta el año TOPE (parámetro acuerdo_007.tope_multas_anio,
      por defecto 2019; pendiente de confirmar con Limber).
  Nunca se condonan: multas de elecciones (código MULT-ELE o nombre con «elecci»), cuotas extraordinarias,
  eventos, derechos, ni deuda de 2020 en adelante. Solo deuda vigente o en cobranza, con saldo y FUERA de un plan.

PARÁMETROS (sección acuerdo_007; si falta la fila, el valor por defecto = el de hoy):
  vigencia_desde 2026-02-26 · vigencia_hasta 2027-12-31 · tope_multas_anio 2019 · barrido_activo NO.
  Sustento (número/texto del acuerdo): fraccionamiento.sustento_condonacion (editable; ya existe).

CUÁNDO (decisión de Duilio, 29-nov): al PAGAR la cuota inicial, desacoplado del cobro
  (app/services/condona_007_tras_inicial.py: botón en la ficha + barrido opcional). Al CREAR el plan no se condona:
  las deudas condonables quedan FUERA del plan («No incluye», ver fraccionamiento_reglas) y se condonan después.
  `aplicar_condona_acuerdo_007` (la llamada que ya hace crear_fraccionamiento) NO escribe: solo informa.

Ningún error se traga: las funciones que escriben lanzan; quien llama lo registra y lo muestra.
"""
import logging
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import List, Optional

from sqlalchemy import text
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

# ─── Valores por defecto (= comportamiento de hoy) ───────────────────────────
SUSTENTO_DEFECTO     = "Condonación de deudas hasta 2019"
VIGENCIA_DESDE_DEF   = date(2026, 2, 26)
VIGENCIA_HASTA_DEF   = date(2027, 12, 31)
TOPE_MULTAS_DEF      = 2019
CORTE_ORDINARIAS     = "2019"       # FIJO (zona intocable 7): cuotas ordinarias periodo ≤ 2019-12
MULT_ASAMBLEA_CODIGO = "MULT-INA"   # multas de asamblea (sí se condonan, hasta el tope)
MULT_ELECCION_CODIGO = "MULT-ELE"   # multas de elecciones (NUNCA)
ORGANIZATION_ID      = 1
TZ_PERU              = timezone(timedelta(hours=-5))
DESCRIPCION_REGLA    = ("Condonación de cuotas ordinarias hasta 2019 y multas de asamblea hasta el año tope, "
                        "al pagar la cuota inicial de un fraccionamiento de deuda 2020 en adelante.")


def hoy_peru() -> date:
    return datetime.now(TZ_PERU).date()


def _param(db, clave, defecto, org_id=ORGANIZATION_ID):
    try:
        from app.services import parametros_service as PS
        v = PS.get_param(db, "acuerdo_007", clave, org_id=org_id, default=None)
        return defecto if v is None or v == "" else v
    except Exception:
        return defecto


def _fecha(v, defecto: date) -> date:
    if isinstance(v, date):
        return v
    try:
        return date.fromisoformat(str(v).strip()[:10])
    except Exception:
        logger.error("[Acuerdo 007] fecha de vigencia inválida en Parámetros (%r); se usa %s", v, defecto)
        return defecto


def configuracion(db, org_id: int = ORGANIZATION_ID) -> dict:
    """Valores vigentes del Acuerdo (desde Parámetros; por defecto los de hoy)."""
    try:
        tope = int(_param(db, "tope_multas_anio", TOPE_MULTAS_DEF, org_id))
    except Exception:
        tope = TOPE_MULTAS_DEF
    return {
        "vigencia_desde": _fecha(_param(db, "vigencia_desde", VIGENCIA_DESDE_DEF.isoformat(), org_id), VIGENCIA_DESDE_DEF),
        "vigencia_hasta": _fecha(_param(db, "vigencia_hasta", VIGENCIA_HASTA_DEF.isoformat(), org_id), VIGENCIA_HASTA_DEF),
        "tope_multas_anio": tope,
        "barrido_activo": bool(_param(db, "barrido_activo", False, org_id)),
        "sustento": sustento_condonacion(db, org_id),
    }


def sustento_condonacion(db, org_id: int = ORGANIZATION_ID) -> str:
    """Texto del sustento (número de acuerdo): parámetro editable fraccionamiento.sustento_condonacion."""
    try:
        from app.services import parametros_service as PS
        v = PS.get_param(db, "fraccionamiento", "sustento_condonacion", org_id=org_id, default=None)
        v = (v or "").strip()
        return v[:100] if v else SUSTENTO_DEFECTO
    except Exception:
        return SUSTENTO_DEFECTO


def acuerdo_vigente(db=None, en_fecha: Optional[date] = None, org_id: int = ORGANIZATION_ID) -> bool:
    f = en_fecha or hoy_peru()
    if db is None:
        return VIGENCIA_DESDE_DEF <= f <= VIGENCIA_HASTA_DEF
    cfg = configuracion(db, org_id)
    return cfg["vigencia_desde"] <= f <= cfg["vigencia_hasta"]


@dataclass
class ResumenCondona:
    colegiado_id:   int
    aplicado:       bool
    fuera_vigencia: bool = False
    filas_condonadas: int = 0
    monto_condonado:  float = 0.0
    detalle: list = field(default_factory=list)
    mensaje: str = ""


# ─── Criterio único de selección ─────────────────────────────────────────────
# Fragmento SQL ÚNICO (lo usan _condonables y la lista de pendientes) sobre `debts d` + `conceptos_cobro cc`.
WHERE_CONDONABLE = """
          d.balance         > 0
          AND d.status          IN ('pending', 'partial')
          AND coalesce(d.estado_gestion, 'vigente') IN ('vigente', 'en_cobranza')
          AND d.fraccionamiento_id IS NULL
          AND left(coalesce(d.periodo, ''), 4) ~ '^[0-9]{4}$'
          AND coalesce(cc.codigo, '') <> :mult_ele
          AND coalesce(d.concept, '') NOT ILIKE '%elecci%'
          AND (   (d.debt_type = 'cuota_ordinaria' AND left(d.periodo, 4) <= :corte_ord)
               OR (cc.codigo = :mult_asm AND left(d.periodo, 4) <= :tope_mul))"""


def params_condonable(db, org_id: int = ORGANIZATION_ID) -> dict:
    return {"corte_ord": CORTE_ORDINARIAS, "tope_mul": str(configuracion(db, org_id)["tope_multas_anio"]),
            "mult_asm": MULT_ASAMBLEA_CODIGO, "mult_ele": MULT_ELECCION_CODIGO}


def _condonables(db: Session, colegiado_id: int, org_id: int, bloquear: bool = False) -> list:
    """Deudas del colegiado que el Acuerdo condona HOY (vigentes/en cobranza, con saldo, fuera de plan)."""
    return db.execute(text("""
        SELECT d.id, d.concept, d.periodo, d.debt_type, d.balance, d.amount, d.status,
               d.estado_gestion, cc.codigo AS codigo_cobro
        FROM debts d
        LEFT JOIN conceptos_cobro cc ON cc.id = d.concepto_cobro_id
        WHERE d.organization_id = :org
          AND d.colegiado_id    = :col
          AND """ + WHERE_CONDONABLE + """
        ORDER BY d.periodo, d.id
    """ + (" FOR UPDATE OF d" if bloquear else "")), dict(params_condonable(db, org_id), org=org_id, col=colegiado_id)).fetchall()


def ids_condonables(db: Session, colegiado_id: int, org_id: int = ORGANIZATION_ID) -> set:
    """Ids que el Acuerdo condona hoy (vacío si no está vigente). LANZA si no se puede evaluar."""
    if not acuerdo_vigente(db, org_id=org_id):
        return set()
    return {r.id for r in _condonables(db, colegiado_id, org_id)}


def _fila(r) -> dict:
    return {"debt_id": r.id, "concepto": r.concept, "periodo": r.periodo,
            "tipo": "multa de asamblea" if r.codigo_cobro == MULT_ASAMBLEA_CODIGO else "cuota ordinaria",
            "monto": round(float(r.balance), 2)}


# ─── 1. Vista previa (solo lectura) ──────────────────────────────────────────
def previsualizar_condona(db: Session, colegiado_id: int, deuda_ids: List[int] = None,
                          org_id: int = ORGANIZATION_ID) -> dict:
    """Qué se condonaría al pagar la inicial y qué entra al plan. No escribe."""
    cfg = configuracion(db, org_id)
    vig = cfg["vigencia_desde"] <= hoy_peru() <= cfg["vigencia_hasta"]
    elegidas = set(int(i) for i in (deuda_ids or []))
    cond = [_fila(r) for r in _condonables(db, colegiado_id, org_id)] if vig else []
    ids_cond = {c["debt_id"] for c in cond}
    return {"vigente": vig, "sustento": cfg["sustento"], "vence": cfg["vigencia_hasta"].strftime("%d/%m/%Y"),
            "tope_multas_anio": cfg["tope_multas_anio"], "condonables": cond,
            "total_condonado": round(sum(c["monto"] for c in cond), 2),
            "deuda_ids_plan": sorted(elegidas - ids_cond), "movidas_del_plan": len(elegidas & ids_cond)}


# ─── 2. Llamada que ya hace crear_fraccionamiento: SOLO INFORMA (no condona al crear) ─────────
def aplicar_condona_acuerdo_007(db: Session, colegiado_id: int, org_id: int = ORGANIZATION_ID,
                                aprobado_por_id: Optional[int] = None, commit: bool = True) -> ResumenCondona:
    """Tanda 27: al CREAR el plan NO se condona. Informa qué se condonará al pagar la cuota inicial.
    No escribe nada. Si no puede evaluar, lanza (crear_fraccionamiento lo muestra en la respuesta)."""
    p = previsualizar_condona(db, colegiado_id, [], org_id)
    if not p["vigente"]:
        return ResumenCondona(colegiado_id=colegiado_id, aplicado=False, fuera_vigencia=True,
                              mensaje="El Acuerdo 007 no está vigente hoy.")
    n, m = len(p["condonables"]), p["total_condonado"]
    return ResumenCondona(colegiado_id=colegiado_id, aplicado=False, filas_condonadas=0, detalle=p["condonables"],
                          mensaje=(f"Acuerdo 007: {n} deuda(s) por S/ {m:,.2f} quedan fuera del plan y se condonarán "
                                   f"al pagar la cuota inicial ({p['sustento']})." if n else
                                   "Acuerdo 007: no hay deudas condonables."))


# ─── 3. Condonación real (la usa condona_007_tras_inicial) ────────────────────────────────────
def condonar_deudas(db: Session, colegiado_id: int, fraccionamiento_id: int, aprobado_por_id: int,
                    org_id: int = ORGANIZATION_ID, commit: bool = False) -> ResumenCondona:
    """Condona las deudas que indica el Acuerdo y deja constancia en debt_actions (con el plan).
    LANZA ante cualquier error (no se traga nada)."""
    cfg = configuracion(db, org_id)
    if not (cfg["vigencia_desde"] <= hoy_peru() <= cfg["vigencia_hasta"]):
        return ResumenCondona(colegiado_id=colegiado_id, aplicado=False, fuera_vigencia=True,
                              mensaje="El Acuerdo 007 rige del %s al %s." % (
                                  cfg["vigencia_desde"].strftime("%d/%m/%Y"), cfg["vigencia_hasta"].strftime("%d/%m/%Y")))
    if aprobado_por_id is None:
        raise ValueError("Acuerdo 007: falta el usuario que registra la condonación.")
    rows = _condonables(db, colegiado_id, org_id, bloquear=True)
    if not rows:
        return ResumenCondona(colegiado_id=colegiado_id, aplicado=True, mensaje="No hay deudas condonables.")
    ahora = datetime.now(timezone.utc)
    sustento = cfg["sustento"]
    condonadas, total = [], 0.0
    for row in rows:
        monto = round(float(row.balance), 2)
        db.execute(text("""
            UPDATE debts
            SET balance = 0, status = 'paid', estado_gestion = 'condonada', updated_at = :now,
                notes = coalesce(notes || E'\\n', '') || :nota
            WHERE id = :id
        """), {"id": row.id, "now": ahora,
               "nota": f"[CONDONACION] S/ {monto:.2f} condonado al pagar la cuota inicial — {sustento}"})
        db.execute(text("""
            INSERT INTO debt_actions (
                organization_id, debt_id, fraccionamiento_id, tipo, descripcion, monto_afectado,
                balance_anterior, balance_nuevo, estado_gestion_anterior, estado_gestion_nuevo,
                base_legal_referencia, created_by, approved_by, fecha_aprobacion, created_at
            ) VALUES (
                :org, :debt_id, :fracc, 'condonacion', :descripcion, :monto,
                :monto, 0, :gestion_antes, 'condonada', :base_legal, :por, :por, :now, :now
            )
        """), {"org": org_id, "debt_id": row.id, "fracc": fraccionamiento_id, "monto": monto,
               "gestion_antes": row.estado_gestion or "vigente", "base_legal": sustento,
               "descripcion": f"{DESCRIPCION_REGLA} Sustento: {sustento}.", "por": aprobado_por_id, "now": ahora})
        total += monto
        condonadas.append(_fila(row))
    db.flush()
    if commit:
        db.commit()
    return ResumenCondona(colegiado_id=colegiado_id, aplicado=True, filas_condonadas=len(condonadas),
                          monto_condonado=round(total, 2), detalle=condonadas,
                          mensaje=f"Se condonaron {len(condonadas)} deudas por S/ {total:,.2f} ({sustento}).")


def preview_condona_colegiado(db: Session, colegiado_id: int, org_id: int = ORGANIZATION_ID) -> dict:
    """Compatibilidad: cuántas deudas y qué monto se condonarían hoy."""
    p = previsualizar_condona(db, colegiado_id, [], org_id)
    return {"colegiado_id": colegiado_id, "filas": len(p["condonables"]), "monto": p["total_condonado"],
            "vigente": p["vigente"], "detalle": p["condonables"]}
