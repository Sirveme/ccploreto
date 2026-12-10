"""
app/utils/habilidad_hasta.py — Tanda 51: cálculo ÚNICO de «hábil hasta» por cuotas ordinarias pagadas (cualquier año).

Regla (decisión de Duilio, 10-dic-2026):
  · Desde el mes en curso se avanza mes a mes mientras la cuota ordinaria del mes esté pagada (o el mes esté en gracia
    o la cuota esté condonada/exonerada). El último mes así cubierto, SIN HUECOS, da el «hábil hasta»: fin de ese mes.
  · Si lo cubierto incluye DICIEMBRE de un año Y y no hay multas pendientes → 31/03/(Y+1) (año completo pagado).
  · Si hay una cuota exigible pendiente anterior al mes en curso, o el mes en curso no está cubierto → no hay fecha.
  · Con plan de fraccionamiento activo no calcula nada: rige la regla congelada del plan (app/utils/habilidad_plan.py).
  · Se aplica SOLO a pagos desde ahora (Caja, Secretaría) y al rehabilitar; NUNCA acorta ni recalcula fechas existentes.
"""
from __future__ import annotations

import logging
from calendar import monthrange
from datetime import date, datetime, timezone

from sqlalchemy import text

logger = logging.getLogger(__name__)

PAGADA = ("paid", "pagado")
NO_EXIGIBLE_CUBIERTA = ("condonada", "exonerada", "justificada", "compensada")
EXIGIBLE = ("vigente", "en_cobranza")


def _mes_sig(a, m):
    return (a + 1, 1) if m == 12 else (a, m + 1)


def _primer_mes_pago(colegiado):
    """Gracia: 3 meses calendario contando el de inscripción → primer mes que paga = inscripción + 3."""
    f = getattr(colegiado, "fecha_colegiatura", None)
    if not f:
        return None
    if isinstance(f, datetime):
        f = f.date()
    a, m = f.year, f.month
    for _ in range(3):
        a, m = _mes_sig(a, m)
    return (a, m)


def _multas_pendientes(db, colegiado_id) -> int:
    return db.execute(text("""SELECT count(*) FROM debts WHERE colegiado_id = :c AND debt_type = 'multa'
        AND status IN ('pending', 'partial')
        AND COALESCE(estado_gestion, '') NOT IN ('condonada', 'justificada', 'compensada', 'exonerada')"""),
                      {"c": colegiado_id}).scalar() or 0


def calcular(db, colegiado, hoy: date = None):
    """(fecha | None, regla). Sin efectos."""
    from app.utils.habilidad_fecha import hoy_lima
    hoy = hoy or hoy_lima()
    plan = db.execute(text("SELECT 1 FROM fraccionamientos WHERE colegiado_id = :c AND estado = 'activo' LIMIT 1"),
                      {"c": colegiado.id}).first()
    if plan:
        return None, "plan de fraccionamiento activo: rige la regla del plan"
    filas = db.execute(text(r"""SELECT periodo, status, COALESCE(estado_gestion, 'vigente') AS eg FROM debts
        WHERE colegiado_id = :c AND debt_type = 'cuota_ordinaria' AND periodo ~ '^\d{4}-\d{2}$'
          AND COALESCE(status, '') NOT IN ('cancelled', 'annulled') AND anulada_at IS NULL"""),
                       {"c": colegiado.id}).fetchall()
    cubiertos, pendientes = set(), set()
    for f in filas:
        k = (int(f.periodo[:4]), int(f.periodo[5:7]))
        if (f.status or "") in PAGADA or f.eg in NO_EXIGIBLE_CUBIERTA:
            cubiertos.add(k)
        elif (f.status or "") in ("pending", "partial") and f.eg in EXIGIBLE:
            pendientes.add(k)
    pendientes -= cubiertos
    actual = (hoy.year, hoy.month)
    primer = _primer_mes_pago(colegiado)
    previas = sorted(p for p in pendientes if p < actual and (primer is None or p >= primer))
    if previas:
        return None, "cuota pendiente de %02d/%d" % (previas[0][1], previas[0][0])
    a, m = actual
    ultimo = None
    for _ in range(600):                                   # tope de seguridad: 50 años
        en_gracia = primer is not None and (a, m) < primer
        if (a, m) in cubiertos or en_gracia:
            ultimo = (a, m)
            a, m = _mes_sig(a, m)
        else:
            break
    if ultimo is None:
        return None, "el mes en curso no está cubierto"
    fin = date(ultimo[0], ultimo[1], monthrange(ultimo[0], ultimo[1])[1])
    y = ultimo[0] if ultimo[1] == 12 else ultimo[0] - 1     # último diciembre cubierto
    if (y, 12) >= actual and _multas_pendientes(db, colegiado.id) == 0:
        marzo = date(y + 1, 3, 31)
        if marzo > fin:
            return marzo, "cubre diciembre de %d sin multas pendientes → 31/03/%d" % (y, y + 1)
    return fin, "fin del último mes cubierto sin huecos (%02d/%d)" % (ultimo[1], ultimo[0])


def extender_tras_pago(db, colegiado, hoy: date = None) -> dict:
    """Tras un cobro de cuotas: si el colegiado está HÁBIL, lleva «hábil hasta» a la fecha calculada. Nunca acorta.
    No hace commit. Devuelve {aplicada, habil_hasta, regla, leyenda}."""
    from app.utils.habilidad_fecha import fecha_habilidad, hoy_lima, vence_hasta
    hoy = hoy or hoy_lima()
    try:
        db.flush()                                         # la sesión no hace autoflush: ver lo recién pagado
    except Exception as e:
        logger.warning("[hábil hasta] flush previo falló para %s: %s", getattr(colegiado, "id", None), e)
    r = {"aplicada": False, "habil_hasta": None, "regla": None, "leyenda": None}
    if (getattr(colegiado, "condicion", "") or "").lower() != "habil":
        r["regla"] = "no está hábil: la fecha no se extiende"
        return r
    nueva, regla = calcular(db, colegiado, hoy)
    r["regla"] = regla
    if nueva is None:
        return r
    antes = fecha_habilidad(colegiado.habilidad_vence)
    if antes and antes >= nueva:
        r["regla"] = "ya era igual o mayor (%s): no se acorta" % antes.isoformat()
        return r
    colegiado.habilidad_vence = vence_hasta(nueva)
    try:
        colegiado.fecha_actualizacion_condicion = datetime.now(timezone.utc)
    except Exception:
        pass
    r.update({"aplicada": True, "habil_hasta": nueva.isoformat(),
              "leyenda": "Hábil hasta %s — %s" % (nueva.strftime("%d/%m/%Y"), regla)})
    return r
