"""
Reglas del fraccionamiento — TODAS desde Parámetros (sección «fraccionamiento»). Tanda 26.
app/services/fraccionamiento_reglas.py

Principio (Duilio, 29-nov): lo que se aplica y lo que se muestra al fraccionar es el conjunto de
parámetros fijados por el Administrador. Aquí no hay cifras ni conceptos fijos: si falta un
parámetro, se usa el valor que reproduce el comportamiento de HOY (para que nada cambie hasta que
el Administrador lo decida).

Usado por: /api/finanzas/situacion (pantalla de Caja), crear_fraccionamiento (servidor) y
condiciones_fracc_service (panel «Condiciones vigentes»).

NO toca la fórmula congelada (app/utils/cuotas_enteras.py: inicial = ceil(total × %); cuotas
enteras hacia abajo y la última absorbe la diferencia). Solo decide QUÉ deuda entra y si la
inicial por debajo de la mínima se RECHAZA (parámetro inicial_minima_bloquea).
"""
from datetime import date
import re

PATRON_MES = re.compile(r"^(\d{4})-(\d{2})$")

# Valor por defecto de cada parámetro nuevo = comportamiento actual.
POR_DEFECTO = {
    "tipos_no_fraccionables": "",          # lista de debt_type separados por coma (vacío = todos se fraccionan)
    "conceptos_no_fraccionables": "",      # lista de ids de conceptos_cobro separados por coma (vacío = todos)
    "ordinarias_futuras": "incluir",       # incluir (marcadas, desmarcables) · opcional (desmarcadas) · excluir
    "ordinarias_vencidas_obligatorias": True,   # cuotas ordinarias vencidas del año: no se pueden desmarcar
    "inicial_minima_bloquea": False,       # False = la inicial es libre (hoy) · True = inicial < mínima se rechaza
    "cuota_inicial_monto_min": 0.0,        # piso absoluto de la inicial en soles (0 = solo el %)
}
_ORIGENES_INTERNOS = {"refinanciamiento"}  # deuda puente del refinanciamiento: siempre entra


def _lista(v):
    if v is None:
        return []
    if isinstance(v, (list, tuple)):
        return [str(x).strip() for x in v if str(x).strip()]
    return [x.strip() for x in str(v).split(",") if x.strip()]


def reglas(db, organization_id: int = 1, para_refinanciar: bool = False) -> dict:
    """Todas las reglas vigentes. Nunca lanza: ante cualquier fallo, valores por defecto.
    Tanda 37: con para_refinanciar=True, el % y el piso en soles de la inicial salen de la sección
    «refinanciamiento» cuando el Administrador los fijó (vacío = los de Fraccionamiento). Solo cambian los
    VALORES que entran a la fórmula congelada; la fórmula es la misma."""
    from app.services.fraccionamiento_service import _resolver_parametros_fracc
    from app.services import parametros_service as PS
    deuda_min, cuota_min, max_cuotas, inicial_frac = _resolver_parametros_fracc(db, organization_id)
    try:
        cfg = PS.get_seccion(db, "fraccionamiento", org_id=organization_id) or {}
    except Exception:
        cfg = {}
    R = dict(POR_DEFECTO)
    for k in POR_DEFECTO:
        if cfg.get(k) is not None:
            R[k] = cfg[k]
    nombres = {}
    excl_c = [int(x) for x in _lista(R["conceptos_no_fraccionables"]) if x.isdigit()]
    if excl_c:
        try:
            from app.models import ConceptoCobro
            for c in db.query(ConceptoCobro).filter(ConceptoCobro.id.in_(excl_c)).all():
                nombres[c.id] = c.nombre
        except Exception:
            pass
    if para_refinanciar:
        try:
            _ref = PS.get_seccion(db, "refinanciamiento", org_id=organization_id) or {}
        except Exception:
            _ref = {}
        if _ref.get("inicial_pct") is not None:
            inicial_frac = float(_ref["inicial_pct"]) / 100.0
        if _ref.get("inicial_monto_min") is not None:
            R["cuota_inicial_monto_min"] = float(_ref["inicial_monto_min"])
    modo = str(R["ordinarias_futuras"] or "incluir").strip().lower()
    return {
        "deuda_min": float(deuda_min), "cuota_min": float(cuota_min), "max_cuotas": int(max_cuotas),
        "inicial_pct": float(inicial_frac),              # fracción (0.20)
        "inicial_minima_bloquea": bool(R["inicial_minima_bloquea"]),
        "inicial_monto_min": float(R["cuota_inicial_monto_min"] or 0),
        "tipos_excluidos": set(_lista(R["tipos_no_fraccionables"])),
        "conceptos_excluidos": set(excl_c),
        "nombres_conceptos": nombres,
        "ordinarias_futuras": modo if modo in ("incluir", "opcional", "excluir") else "incluir",
        "vencidas_obligatorias": bool(R["ordinarias_vencidas_obligatorias"]),
        # Tanda 27: Acuerdo 007 — las deudas condonables NO entran al plan (se condonan al pagar la inicial).
        "_db": db, "_org": organization_id, "_cache_007": {},
    }


def _condonables_007(R: dict, colegiado_id: int):
    """Ids que el Acuerdo 007 condona para el colegiado (cacheado por colegiado). None si NO se pudo evaluar
    (el error queda en logs y la pantalla/servidor lo muestran como motivo: nunca en silencio)."""
    cache = R.setdefault("_cache_007", {})
    if colegiado_id in cache:
        return cache[colegiado_id]
    try:
        from app.services.servicio_condona_007 import ids_condonables
        cache[colegiado_id] = ids_condonables(R["_db"], colegiado_id, R.get("_org") or 1)
    except Exception as e:
        import logging
        logging.getLogger(__name__).error("[Acuerdo 007] no se pudo evaluar para el colegiado %s: %s", colegiado_id, e)
        R["error_007"] = "%s: %s" % (type(e).__name__, str(e).splitlines()[0][:200] if str(e) else "")
        cache[colegiado_id] = None
    return cache[colegiado_id]


def evaluar_deuda(debt, R: dict, hoy: date = None) -> dict:
    """Clasificación para la pantalla y el servidor. Mismas claves que clasificar_deuda_para_fraccionamiento
    (mostrar, preseleccionada, bloqueada, categoria) + fraccionable y motivo_no_fraccionable."""
    hoy = hoy or date.today()
    base = {"mostrar": True, "preseleccionada": True, "bloqueada": False, "categoria": "historica",
            "fraccionable": True, "motivo_no_fraccionable": None, "marcada": True}
    if (getattr(debt, "origen", None) or "") in _ORIGENES_INTERNOS:
        return base
    # Tanda 27: Acuerdo 007 (si hay base y la deuda es de un colegiado)
    if R.get("_db") is not None and getattr(debt, "colegiado_id", None) is not None and getattr(debt, "id", None) is not None:
        s7 = _condonables_007(R, debt.colegiado_id)
        if s7 is None:
            return dict(base, fraccionable=False, preseleccionada=False,
                        motivo_no_fraccionable="no se pudo evaluar el Acuerdo 007 (%s); avise a Soporte" % R.get("error_007", "error"))
        if debt.id in s7:
            return dict(base, fraccionable=False, mostrar=False, preseleccionada=False,
                        motivo_no_fraccionable="se condona por el Acuerdo 007 al pagar la cuota inicial")
    debt_type = getattr(debt, "debt_type", None) or ""
    if debt_type in R["tipos_excluidos"]:
        return dict(base, fraccionable=False, mostrar=False, preseleccionada=False,
                    motivo_no_fraccionable="tipo «%s» no fraccionable (Parámetros del Administrador)" % debt_type)
    cid = getattr(debt, "concepto_cobro_id", None)
    if cid is not None and int(cid) in R["conceptos_excluidos"]:
        nom = R["nombres_conceptos"].get(int(cid)) or getattr(debt, "concept", None) or "concepto %s" % cid
        return dict(base, fraccionable=False, mostrar=False, preseleccionada=False,
                    motivo_no_fraccionable="concepto «%s» no fraccionable (Parámetros del Administrador)" % nom)
    m = PATRON_MES.match(getattr(debt, "periodo", None) or "")
    if debt_type == "cuota_ordinaria" and m:
        anio, mes = int(m.group(1)), int(m.group(2))
        if anio == hoy.year:
            if mes < hoy.month:
                return dict(base, bloqueada=R["vencidas_obligatorias"], categoria="ordinaria_actual_vencida")
            if mes == hoy.month:
                return dict(base, categoria="ordinaria_actual_mes_en_curso")
            if R["ordinarias_futuras"] == "excluir":
                return dict(base, fraccionable=False, mostrar=False, preseleccionada=False, categoria="ordinaria_actual_futura",
                            motivo_no_fraccionable="cuota de un mes futuro (Parámetros: ordinarias futuras = excluir)")
            # mismas banderas que hoy (preseleccionada=False); «marcada» = cómo arranca el check en Caja
            return dict(base, mostrar=False, preseleccionada=False, categoria="ordinaria_actual_futura",
                        marcada=(R["ordinarias_futuras"] == "incluir"))
    return base


def inicial_minima(total: float, R: dict) -> float:
    """Inicial mínima/sugerida en soles enteros: la fórmula congelada (ceil(total × %)) y, si el Administrador
    fijó un piso absoluto, el mayor de los dos (nunca más que el total)."""
    from app.utils.cuotas_enteras import inicial_sugerida
    v = float(inicial_sugerida(total, R["inicial_pct"]))
    if R["inicial_monto_min"] > 0:
        import math
        v = max(v, float(math.ceil(R["inicial_monto_min"])))
    return min(v, float(total))


def no_fraccionables(deudas, R: dict, hoy: date = None) -> list:
    """[(deuda, motivo)] de las deudas que NO entran según las reglas."""
    out = []
    for d in deudas:
        e = evaluar_deuda(d, R, hoy)
        if not e["fraccionable"]:
            out.append((d, e["motivo_no_fraccionable"]))
    return out
