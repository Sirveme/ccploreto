"""
Condiciones vigentes del fraccionamiento, en lenguaje sencillo (tanda 14).
app/services/condiciones_fracc_service.py

Una sola fuente para el bloque «Condiciones vigentes» de Caja, Secretaría (crear y
refinanciar) y, más adelante, del portal del colegiado («¿Puedo fraccionar mi deuda?»).

Los valores salen SIEMPRE de `_resolver_parametros_fracc` (monto mínimo, inicial %,
cuota mínima, máximo de cuotas) y de `dia_vencimiento_plan` (día de vencimiento de los
planes nuevos): los mismos que usa la creación del plan. Si se cambia un Parámetro, el
bloque cambia solo. Aquí no hay cifras fijas.

«Cuotas en soles enteros» no es un parámetro: es la regla de cálculo vigente
(app/utils/cuotas_enteras.py) y se enuncia como tal.

Solo lectura. Nunca lanza: `_resolver_parametros_fracc` ya cae a sus valores de respaldo.
"""
from sqlalchemy.orm import Session


def _soles(v: float) -> str:
    """S/ 250 · S/ 250.50 (sin decimales cuando el monto es entero)."""
    v = round(float(v or 0), 2)
    return "S/ {:,.0f}".format(v) if abs(v - round(v)) < 0.005 else "S/ {:,.2f}".format(v)


def _pct(v: float) -> str:
    v = round(float(v or 0), 2)
    return ("%d" % round(v)) if abs(v - round(v)) < 0.005 else ("%s" % v)


def condiciones_vigentes(db: Session, organization_id: int = 1) -> dict:
    from app.services.fraccionamiento_service import _resolver_parametros_fracc, dia_vencimiento_plan

    deuda_min, cuota_min, max_cuotas, inicial_frac = _resolver_parametros_fracc(db, organization_id)
    dia = dia_vencimiento_plan(db, organization_id)
    inicial_pct = round(float(inicial_frac) * 100, 2)

    # Tanda 26: reglas de QUÉ se fracciona e inicial (desde Parámetros; defaults = comportamiento de hoy)
    from app.services.fraccionamiento_reglas import reglas as _t26_reglas
    R = _t26_reglas(db, organization_id)
    _ini = ("Inicial mínima %s %%" if R["inicial_minima_bloquea"] else "Inicial sugerida %s %% (libre)") % _pct(inicial_pct)
    if R["inicial_monto_min"] > 0:
        _ini += " y no menos de %s" % _soles(R["inicial_monto_min"])

    items = [
        {"clave": "monto_minimo", "texto": "Deuda mínima %s" % _soles(deuda_min)},
        {"clave": "inicial_pct", "texto": _ini},
        {"clave": "cuota_minima", "texto": "Cuota mínima %s" % _soles(cuota_min)},
        {"clave": "max_cuotas", "texto": "Hasta %d cuotas" % int(max_cuotas)},
        {"clave": "dia_vencimiento", "texto": "Vence el día %d de cada mes" % int(dia)},
        {"clave": "soles_enteros", "texto": "Cuotas en soles enteros"},
    ]
    # Tanda 26: qué deuda NO entra (solo si el Administrador excluyó algo) y cuotas del año
    _excl = sorted(R["tipos_excluidos"]) + [R["nombres_conceptos"].get(c, "concepto %s" % c) for c in sorted(R["conceptos_excluidos"])]
    reglas_items = [
        {"clave": "no_fraccionables", "texto": ("No se fracciona: " + ", ".join(_excl)) if _excl else "Se fracciona toda deuda pendiente"},
        {"clave": "ordinarias_futuras", "texto": {"incluir": "Cuotas futuras del año: incluidas (se pueden quitar)",
                                                   "opcional": "Cuotas futuras del año: opcionales",
                                                   "excluir": "Cuotas futuras del año: no se fraccionan"}[R["ordinarias_futuras"]]},
        {"clave": "ordinarias_vencidas_obligatorias",
         "texto": "Cuotas vencidas del año: obligatorias" if R["vencidas_obligatorias"] else "Cuotas vencidas del año: opcionales"},
    ]
    # Tanda 26: TODOS los parámetros de la sección, con quién y desde cuándo rigen (legible por los 6 roles)
    try:
        from app.services import parametros_service as PS
        parametros = [{k: p.get(k) for k in ("clave", "etiqueta", "valor", "unidad", "tipo", "vigente_desde",
                                             "cambiado_por", "cambiado_en", "descripcion")}
                      for p in PS.get_seccion_detalle(db, "fraccionamiento", org_id=organization_id)]
    except Exception:
        parametros = []
    return {
        "monto_minimo": float(deuda_min),
        "inicial_pct": inicial_pct,
        "cuota_minima": float(cuota_min),
        "max_cuotas": int(max_cuotas),
        "dia_vencimiento": int(dia),
        "items": items,
        "texto": " · ".join(i["texto"] for i in items),
        "monto_minimo_texto": _soles(deuda_min),
        # Tanda 26
        "inicial_minima_bloquea": R["inicial_minima_bloquea"],
        "reglas": reglas_items,
        "parametros": parametros,
        "edita": "Administrador (admin) y Soporte (sote), en Administración › Parámetros",
    }


def linea_minimo(condiciones: dict, deuda: float) -> str:
    """«Fraccionamiento disponible desde S/ 250; deuda actual S/ X.» (para cuando no llega)."""
    return "Fraccionamiento disponible desde %s; deuda actual %s." % (
        condiciones["monto_minimo_texto"], _soles(deuda))
