"""
app/services/evaluar_habilidad.py
===================================
Motor de evaluación de habilidad colegiada.

Reglas configurables por organización (config JSONB → finanzas → habilidad):

  X  cuotas_para_inhabilitar    int     default 3
     Cuotas ordinarias vencidas >= X  →  INHÁBIL

  Y  monto_otras_para_inhabilitar  float | None   default None
     Deuda por conceptos distintos a cuotas ordinarias >= Y  →  INHÁBIL
     None = regla desactivada

  Fraccionamiento activo:
     Siempre HÁBIL temporal (ya manejado por aprobar_pago / politicas_financieras).
     Este servicio NO lo revierte.

Uso:
    from app.services.evaluar_habilidad import evaluar_habilidad, debe_inhabilitar

    resultado = evaluar_habilidad(deuda_info, org_config, colegiado)
    if resultado.debe_inhabilitar:
        colegiado.condicion = "inhabil"
        colegiado.motivo_inhabilidad = resultado.motivo


Motor de evaluación de habilidad colegiada.

Reglas según Estatuto CCPL 2018 (Art. 18°) y Reglamento 2019 (Art. 114°),
más Acuerdo interno de fraccionamiento:

  1. >= X cuotas ordinarias impagas          → INHÁBIL   (X configurable, default 3)
  2. >= 1 cuota extraordinaria impaga        → INHÁBIL   (configurable, default 1)
  3. >= 1 multa impaga (cualquier tipo)      → INHÁBIL   (configurable, default 1)
  4. >= 3 cuotas de fraccionamiento atrasadas → INHÁBIL  (configurable, default 3)
  5. >= 24 cuotas ordinarias impagas         → RETIRADO  (Art. 114° Reglamento)

  Fraccionamiento activo y al día: PROTEGIDO (no se inhabilita por cuotas ordinarias).
  Fraccionamiento activo pero con >= umbral_fracc_atrasadas: INHÁBIL (regla 4).

Para otras organizaciones SaaS, las reglas 2, 3 y 4 son configurables
por organización en organizations.config JSONB → finanzas → habilidad.        
"""

from dataclasses import dataclass, field
from typing import Optional
import logging

logger = logging.getLogger(__name__)


# ── Defaults SaaS (usados si la org no configura nada) ────────────────────────
DEFAULTS_HABILIDAD = {
    "cuotas_para_inhabilitar":            3,    # X: cuotas ordinarias vencidas
    "extraordinarias_para_inhabilitar":   1,    # 1 cuota extraordinaria = inhábil
    "multas_para_inhabilitar":            1,    # 1 multa = inhábil
    "fracc_cuotas_para_inhabilitar":      3,    # 3 cuotas fracc atrasadas = inhábil
    "cuotas_para_retiro":                24,    # Art. 114° Reglamento
}


dataclass
@dataclass
class ResultadoHabilidad:
    debe_inhabilitar:   bool
    debe_retirar:       bool                    # Art. 114°: >= 24 cuotas impagas
    motivo:             Optional[str]
    # Detalles para UI
    cuotas_vencidas:    int
    tiene_multa:        bool
    tiene_extraordinaria: bool
    tiene_fracc:        bool
    fracc_atrasadas:    int
    # Config efectiva aplicada
    umbral_cuotas:      int
    umbral_extraordinarias: int
    umbral_multas:      int
    umbral_fracc_atrasadas: int
    umbral_retiro:      int
    # Tanda 51 (con valores por defecto: no cambia a quien construya el resultado sin ellos)
    cuotas_pendientes_total: int = 0      # todas las ordinarias pendientes (vencidas o no)
    cuotas_no_vencidas: int = 0           # pendientes cuyo vencimiento aún no pasó
    regla_vencimiento: bool = False       # True = solo contaron las vencidas
    bloqueos_rehabilitar: list = field(default_factory=list)   # multas / extraordinarias (no inhabilitan en la sincronización)
    tiene_plan_real: bool = False         # plan de fraccionamiento activo según la tabla (no la marca del colegiado)


# ══════════════════════════════════════════════════════════════════════════════════════════════════════════════════
# Tanda 51 — Regla por vencimiento (decisión de Duilio, 10-dic-2026)
#   Una cuota ordinaria solo cuenta para inhabilitar si su vencimiento ya pasó (hoy, hora de Lima). Las cuotas sin
#   fecha (migración) cuentan como vencidas. Interruptor: Parámetros › habilidad › regla_vencimiento (Sí/No).
#   Sin la fila (sin el SQL de la tanda 51) vale No → el motor cuenta TODAS las pendientes, como siempre.
# ══════════════════════════════════════════════════════════════════════════════════════════════════════════════════
SECCION_PARAM = "habilidad"
_CACHE_PARAM = {}          # clave → (valor, instante)
_TTL_PARAM = 60            # segundos


def _hoy_lima():
    from datetime import datetime, timedelta, timezone
    return datetime.now(timezone(timedelta(hours=-5))).date()


def leer_parametro(clave, default=None, db=None):
    """Parámetro de la sección «habilidad» con caché corta. Nunca lanza: ante cualquier fallo, `default`.
    Si no se pasa `db`, abre una sesión propia (para los llamadores que evalúan sin base, p. ej. el portal)."""
    import time as _t
    ahora = _t.time()
    c = _CACHE_PARAM.get(clave)
    if c and ahora - c[1] < _TTL_PARAM:
        return c[0]
    valor, propia = default, None
    try:
        from app.services.parametros_service import get_param
        if db is None:
            from app.database import SessionLocal
            db = propia = SessionLocal()
        valor = get_param(db, SECCION_PARAM, clave, default=default)
    except Exception as e:
        logger.warning("[habilidad] no se pudo leer el parámetro %s: %s", clave, e)
        valor = default
    finally:
        if propia is not None:
            try:
                propia.close()
            except Exception:
                pass
    _CACHE_PARAM[clave] = (valor, ahora)
    return valor


def regla_vencimiento_activa(db=None) -> bool:
    return bool(leer_parametro("regla_vencimiento", False, db))


def _items_cuotas(deuda_info: dict):
    """Las cuotas ordinarias pendientes con su vencimiento, en cualquiera de los dos formatos de deuda_info
    (deuda_cuotas_service: cuotas.periodos_pendientes · pagos_publicos: detalle con tipo 'cuota_ordinaria').
    None si el llamador no trae el detalle (entonces se usa el conteo de siempre)."""
    pp = (deuda_info.get("cuotas") or {}).get("periodos_pendientes") if isinstance(deuda_info.get("cuotas"), dict) else None
    if pp is not None:
        return list(pp)
    det = deuda_info.get("detalle")
    if det is not None:
        return [o for o in det if o.get("tipo") == "cuota_ordinaria"]
    return None


def _vencida(item, hoy) -> bool:
    """Vencida si su vencimiento (día) es anterior a hoy. Sin fecha (o ilegible) = vencida."""
    from datetime import date
    v = item.get("vencimiento")
    if not v:
        return True
    try:
        d = v if isinstance(v, date) else date.fromisoformat(str(v)[:10])
    except Exception:
        return True
    return d < hoy


def _bloqueos(deuda_info: dict) -> list:
    """Multas y cuotas extraordinarias con saldo, en cualquiera de los dos formatos. En la sincronización solo
    BLOQUEAN la rehabilitación (decisión 1, 10-dic-2026); no inhabilitan por sí solas."""
    items = list(deuda_info.get("obligaciones") or []) + list(deuda_info.get("detalle") or [])
    vistos, out = set(), []
    for o in items:
        tipo = o.get("categoria") or o.get("tipo")
        if tipo not in ("multa", "cuota_extraordinaria"):
            continue
        saldo = o.get("balance") if o.get("balance") is not None else o.get("saldo", 0)
        try:
            saldo = float(saldo or 0)
        except (TypeError, ValueError):
            saldo = 0
        if saldo <= 0.005:
            continue
        clave = o.get("id") or (tipo, o.get("concepto"), o.get("periodo"))
        if clave in vistos:
            continue
        vistos.add(clave)
        out.append({"tipo": tipo, "concepto": o.get("concepto"), "saldo": round(saldo, 2)})
    return out


def get_config_habilidad(org: dict, db=None) -> dict:
    """
    Lee la configuración de habilidad de la organización.
    org puede ser dict (request.state.org) o modelo Organization.

    Fuente de los 5 umbrales (en orden de precedencia):
      preset activo (condiciones_service, si se pasa `db`) → org.config → DEFAULTS_HABILIDAD.
    `db` es opcional: sin él (o si el preset falla) se conserva EXACTAMENTE el
    comportamiento histórico (org.config → DEFAULTS). Red de seguridad.
    """
    finanzas = {}
    if isinstance(org, dict):
        config = org.get("config", {}) or {}
        if isinstance(config, str):
            import json
            try:
                config = json.loads(config)
            except Exception:
                config = {}
        finanzas = config.get("finanzas", {}) or {}

    habilidad = finanzas.get("habilidad", {}) or {}

    def _int(key):
        val = habilidad.get(key, DEFAULTS_HABILIDAD[key])
        try:
            return max(1, int(val))
        except (TypeError, ValueError):
            return DEFAULTS_HABILIDAD[key]

    cfg = {
        "cuotas_para_inhabilitar":          _int("cuotas_para_inhabilitar"),
        "extraordinarias_para_inhabilitar": _int("extraordinarias_para_inhabilitar"),
        "multas_para_inhabilitar":          _int("multas_para_inhabilitar"),
        "fracc_cuotas_para_inhabilitar":    _int("fracc_cuotas_para_inhabilitar"),
        "cuotas_para_retiro":               _int("cuotas_para_retiro"),
    }

    # Overlay del PRESET activo (fuente única). Solo si hay db y org con id; ante
    # cualquier fallo se queda con cfg (org.config/DEFAULTS). NO cambia la evaluación,
    # solo de dónde salen los 5 umbrales.
    org_id = org.get("id") if isinstance(org, dict) else getattr(org, "id", None)
    if db is not None and org_id is not None:
        try:
            from app.services.condiciones_service import get_condiciones
            cond = get_condiciones(db, org_id)
            cfg["cuotas_para_inhabilitar"]          = max(1, int(cond["inhab_cuotas_ordinarias"]))
            cfg["extraordinarias_para_inhabilitar"] = max(1, int(cond["inhab_extraordinaria"]))
            cfg["multas_para_inhabilitar"]          = max(1, int(cond["inhab_multa"]))
            cfg["fracc_cuotas_para_inhabilitar"]    = max(1, int(cond["inhab_fracc_cuotas"]))
            cfg["cuotas_para_retiro"]               = max(1, int(cond["retiro_auto_meses"]))
        except Exception:
            pass

    return cfg


def evaluar_habilidad(
    deuda_info: dict,
    org: dict,
    colegiado=None,
    db=None,
    regla_vencimiento=None,
) -> ResultadoHabilidad:
    """
    Evalúa si un colegiado debe ser INHÁBIL o RETIRADO.

    Args:
        deuda_info: resultado de calcular_deuda_total()
        org:        dict de organización (request.state.org)
        colegiado:  objeto SQLAlchemy Colegiado (opcional)
    Returns:
        ResultadoHabilidad
    """
    cfg = get_config_habilidad(org, db)

    umbral_cuotas      = cfg["cuotas_para_inhabilitar"]
    umbral_extras      = cfg["extraordinarias_para_inhabilitar"]
    umbral_multas      = cfg["multas_para_inhabilitar"]
    umbral_fracc_atr   = cfg["fracc_cuotas_para_inhabilitar"]
    umbral_retiro      = cfg["cuotas_para_retiro"]

    # ── Leer datos de deuda_info ───────────────────────────────────────────
    cuotas_vencidas = int(
        deuda_info.get("cantidad_cuotas") or
        deuda_info.get("resumen", {}).get("cuotas_pendientes", 0)
    )
    # Tanda 51: con la regla por vencimiento, solo cuentan las cuotas cuyo vencimiento ya pasó.
    # `regla_vencimiento` (True/False) fuerza la regla (revisión en modo informe); None = el parámetro.
    cuotas_total = cuotas_vencidas
    usar_regla = regla_vencimiento_activa(db) if regla_vencimiento is None else bool(regla_vencimiento)
    no_vencidas = 0
    if usar_regla:
        items = _items_cuotas(deuda_info)
        if items is not None:
            hoy = _hoy_lima()
            cuotas_total = len(items)
            cuotas_vencidas = sum(1 for it in items if _vencida(it, hoy))
            no_vencidas = cuotas_total - cuotas_vencidas
        else:
            usar_regla = False      # el llamador no trae detalle: conteo de siempre

    # Obligaciones por tipo — leer de la lista 'obligaciones'
    obligaciones = deuda_info.get("obligaciones", [])

    tiene_multa = any(
        float(o.get("balance", 0)) > 0 and o.get("categoria") == "multa"
        for o in obligaciones
    )
    tiene_extraordinaria = any(
        float(o.get("balance", 0)) > 0 and o.get("categoria") == "cuota_extraordinaria"
        for o in obligaciones
    )

    # ── Fraccionamiento ────────────────────────────────────────────────────
    fracc_info      = deuda_info.get("fraccionamiento") or {}
    tiene_fracc     = fracc_info.get("estado") in ("activo", "vigente") if fracc_info else False
    fracc_atrasadas = int(fracc_info.get("cuotas_atrasadas", 0) or 0) if fracc_info else 0
    plan_real       = tiene_fracc

    # Si el colegiado tiene atributo directo, tiene prioridad
    if colegiado is not None:
        _tf = getattr(colegiado, "tiene_fraccionamiento", None)
        if _tf is not None:
            tiene_fracc = bool(_tf)
    # Tanda 51 (decisión 5): la marca del colegiado está desactualizada en producción; un plan ACTIVO real
    # (tabla fraccionamientos, vía deuda_info) también cuenta como plan.
    tiene_fracc = tiene_fracc or plan_real

    # ── Evaluación reglas ─────────────────────────────────────────────────
    motivos = []

    # Regla 1: multas (prioridad alta — cualquier multa inhabilita)
    if tiene_multa:
        n_multas = sum(
            1 for o in obligaciones
            if float(o.get("balance", 0)) > 0 and o.get("categoria") == "multa"
        )
        if n_multas >= umbral_multas:
            motivos.append(
                f"{n_multas} multa{'s' if n_multas > 1 else ''} impaga{'s' if n_multas > 1 else ''}"
            )

    # Regla 2: cuotas extraordinarias
    if tiene_extraordinaria:
        n_extras = sum(
            1 for o in obligaciones
            if float(o.get("balance", 0)) > 0 and o.get("categoria") == "cuota_extraordinaria"
        )
        if n_extras >= umbral_extras:
            motivos.append(
                f"{n_extras} cuota{'s' if n_extras > 1 else ''} extraordinaria{'s' if n_extras > 1 else ''} impaga{'s' if n_extras > 1 else ''}"
            )

    # Regla DER-COL (CAMBIO H — OK explícito de Duilio, ACOTADA a colegiatura):
    # Derecho de Colegiatura con saldo > 0 (pending/partial) → INHÁBIL hasta el 100%.
    # Lee tanto 'obligaciones' (categoria/balance) como 'detalle' (tipo/saldo): el shape
    # de deuda_info varía según el llamador (deuda_cuotas_service vs pagos_publicos, que
    # es el que usa sincronizar_condicion). Acotada por concepto 'colegiatura' para NO
    # afectar otros derechos (DER-AUD/DER-SOC) de colegiados existentes.
    _items_dercol = list(deuda_info.get("obligaciones") or []) + list(deuda_info.get("detalle") or [])
    tiene_dercol_pendiente = any(
        float((o.get("balance") if o.get("balance") is not None else o.get("saldo", 0)) or 0) > 0
        and (o.get("categoria") == "derecho" or o.get("tipo") == "derecho")
        and "colegiatura" in (o.get("concepto") or "").lower()
        for o in _items_dercol
    )
    if tiene_dercol_pendiente:
        motivos.append("Derecho de colegiatura pendiente (saldo > 0)")

    # Regla PÉRDIDA (tanda 12 — parche mínimo autorizado por Duilio el 22-nov-2026):
    # la deuda única que nace al declarar perdido un plan ("Saldo por pérdida de
    # fraccionamiento FRACC-…", debt_type 'saldo_perdida_fraccionamiento') con saldo > 0
    # → INHÁBIL. Lee los dos formatos (como DER-COL) para que valga por cualquier vía.
    tiene_saldo_perdida = any(
        float((o.get("balance") if o.get("balance") is not None else o.get("saldo", 0)) or 0) > 0
        and (o.get("categoria") == "saldo_perdida_fraccionamiento" or o.get("tipo") == "saldo_perdida_fraccionamiento")
        for o in _items_dercol
    )
    if tiene_saldo_perdida:
        motivos.append("Saldo por pérdida de fraccionamiento impago")

    # Regla 3: fraccionamiento con cuotas atrasadas
    if tiene_fracc and fracc_atrasadas >= umbral_fracc_atr:
        motivos.append(
            f"Fraccionamiento con {fracc_atrasadas} cuota{'s' if fracc_atrasadas > 1 else ''} atrasada{'s' if fracc_atrasadas > 1 else ''} "
            f"(límite: {umbral_fracc_atr})"
        )

    # Regla 4: cuotas ordinarias
    # Solo aplica si NO tiene fraccionamiento activo y al día
    fracc_al_dia = tiene_fracc and fracc_atrasadas < umbral_fracc_atr
    if not fracc_al_dia and cuotas_vencidas >= umbral_cuotas:
        motivos.append(
            f"{cuotas_vencidas} cuota{'s' if cuotas_vencidas > 1 else ''} "
            f"ordinaria{'s' if cuotas_vencidas > 1 else ''} vencida{'s' if cuotas_vencidas > 1 else ''} "
            f"(límite: {umbral_cuotas})"
        )

    # Regla 5: retiro automático (Art. 114° Reglamento)
    debe_retirar = cuotas_vencidas >= umbral_retiro

    debe_inhabilitar = len(motivos) > 0

    motivo = " | ".join(motivos) if motivos else None

    if debe_inhabilitar:
        logger.debug(
            f"evaluar_habilidad: INHÁBIL — {motivo} "
            f"(fracc={tiene_fracc}, fracc_atrasadas={fracc_atrasadas})"
        )
    if debe_retirar:
        logger.warning(
            f"evaluar_habilidad: RETIRO — {cuotas_vencidas} cuotas vencidas "
            f"(umbral retiro: {umbral_retiro})"
        )

    return ResultadoHabilidad(
        debe_inhabilitar      = debe_inhabilitar,
        debe_retirar          = debe_retirar,
        motivo                = motivo,
        cuotas_vencidas       = cuotas_vencidas,
        tiene_multa           = tiene_multa,
        tiene_extraordinaria  = tiene_extraordinaria,
        tiene_fracc           = tiene_fracc,
        fracc_atrasadas       = fracc_atrasadas,
        umbral_cuotas         = umbral_cuotas,
        umbral_extraordinarias = umbral_extras,
        umbral_multas         = umbral_multas,
        umbral_fracc_atrasadas = umbral_fracc_atr,
        umbral_retiro         = umbral_retiro,
        cuotas_pendientes_total = cuotas_total,
        cuotas_no_vencidas    = no_vencidas,
        regla_vencimiento     = usar_regla,
        bloqueos_rehabilitar  = _bloqueos(deuda_info),
        tiene_plan_real       = plan_real,
    )


def debe_mostrar_portal_inactivo(
    deuda_info: dict,
    org: dict,
    colegiado=None,
) -> bool:
    """
    Atajo: ¿debe redirigirse al colegiado al portal_inactivo?
    Equivale a evaluar_habilidad().debe_inhabilitar.
    """
    return evaluar_habilidad(deuda_info, org, colegiado).debe_inhabilitar


#print(EVALUAR_HABILIDAD_NUEVO)


# ══════════════════════════════════════════════════════════════════════════════════════════════════════════════════
# Sincronización de la condición — tanda 51 (decisiones de Duilio, 10-dic-2026)
#   · Inhabilita (hábil → inhábil) solo si: el motor dice inhabilitar, NO tiene plan activo (marca o plan real) y su
#     «hábil hasta» no está en el futuro (decisión 4: un «hábil hasta» futuro manda sobre la deuda vencida).
#   · Rehabilita (inhábil → hábil) solo si: el motor no ve motivo, NO tiene multas ni cuotas extraordinarias
#     pendientes (decisión 1: solo bloquean) y NO tiene la marca «inhabilitación manual» (decisión 2). Un plan activo
#     y al día rehabilita (decisión 5). «Hábil hasta» al rehabilitar: función única (app/utils/habilidad_hasta.py),
#     nunca menos que el 31/12 del año en curso (lo de siempre) y nunca acorta.
#   · Cada cambio queda en Auditoría (audit_log_finanzas, acción «habilidad_cambio») con su motivo y origen.
#   · decidir_condicion() decide SIN escribir (revisión en modo informe); sincronizar_condicion() aplica.
# ══════════════════════════════════════════════════════════════════════════════════════════════════════════════════
ACCION_CAMBIO = "habilidad_cambio"
_CACHE_MARCA = {}


def tabla_marca_manual_existe(db) -> bool:
    """¿Existe la tabla de marcas «inhabilitación manual» (SQL de la tanda 51)? to_regclass nunca falla."""
    import time as _t
    c = _CACHE_MARCA.get("existe")
    if c and _t.time() - c[1] < _TTL_PARAM:
        return c[0]
    try:
        from sqlalchemy import text as _text
        ok = db.execute(_text("SELECT to_regclass('public.habilidad_marca_manual') IS NOT NULL")).scalar()
    except Exception:
        ok = False
    _CACHE_MARCA["existe"] = (bool(ok), _t.time())
    return bool(ok)


# Frases que escribe el propio sistema en motivo_inhabilidad (lo demás se considera escrito a mano).
def motivo_es_del_sistema(motivo) -> bool:
    m = (motivo or "").strip().lower()
    return (not m) or any(f in m for f in ("ordinaria", "impaga", "derecho de colegiatura pendiente",
                                           "saldo por pérdida", "atrasada", "candidato a retiro",
                                           "reclasificado desde candidato_retiro"))


def tiene_marca_manual(db, colegiado) -> bool:
    """Decisión 2: marca «inhabilitación manual». Sin la tabla (sin el SQL) se usa el criterio conservador: un motivo
    escrito que no es del sistema cuenta como manual."""
    if tabla_marca_manual_existe(db):
        from sqlalchemy import text as _text
        return db.execute(_text("SELECT 1 FROM habilidad_marca_manual WHERE colegiado_id = :c AND activa"),
                          {"c": colegiado.id}).first() is not None
    return not motivo_es_del_sistema(getattr(colegiado, "motivo_inhabilidad", None))


def poner_marca_manual(db, colegiado, *, motivo, actor_user_id=None):
    """Secretaría inhabilita a mano → marca. No hace commit. Sin la tabla no hace nada (rige el criterio del motivo)."""
    if not tabla_marca_manual_existe(db):
        return False
    from sqlalchemy import text as _text
    db.execute(_text("""INSERT INTO habilidad_marca_manual (colegiado_id, activa, motivo, puesta_por, puesta_at)
        VALUES (:c, TRUE, :m, :u, NOW())
        ON CONFLICT (colegiado_id) DO UPDATE SET activa = TRUE, motivo = EXCLUDED.motivo,
            puesta_por = EXCLUDED.puesta_por, puesta_at = NOW(), quitada_por = NULL, quitada_at = NULL"""),
               {"c": colegiado.id, "m": (motivo or "")[:500], "u": actor_user_id})
    return True


def quitar_marca_manual(db, colegiado, *, actor_user_id=None):
    """Secretaría habilita a mano → se quita la marca. No hace commit."""
    if not tabla_marca_manual_existe(db):
        return False
    from sqlalchemy import text as _text
    db.execute(_text("""UPDATE habilidad_marca_manual SET activa = FALSE, quitada_por = :u, quitada_at = NOW()
        WHERE colegiado_id = :c AND activa"""), {"c": colegiado.id, "u": actor_user_id})
    return True


def _actor_sistema(db, org_id):
    """audit_log_finanzas.actor_id es obligatorio: se registra al primer administrador de la organización con el
    nombre «Sistema (revisión de habilidad)» (mismo criterio que el barrido del pronto pago)."""
    c = _CACHE_MARCA.get(("actor", org_id))
    if c:
        return c
    from sqlalchemy import text as _text
    uid = db.execute(_text("""SELECT user_id FROM members WHERE organization_id = :o AND role = 'admin'
        AND user_id IS NOT NULL ORDER BY id LIMIT 1"""), {"o": org_id}).scalar()
    if uid is None:
        uid = db.execute(_text("SELECT user_id FROM members WHERE user_id IS NOT NULL ORDER BY id LIMIT 1")).scalar()
    _CACHE_MARCA[("actor", org_id)] = uid
    return uid


def _origen_llamador(profundidad=2):
    import sys as _s
    try:
        f = _s._getframe(profundidad)
        return "%s.%s" % (f.f_globals.get("__name__", "?").replace("app.", ""), f.f_code.co_name)
    except Exception:
        return "desconocido"


def auditar_cambio(db, colegiado, decision: dict, origen: str):
    """Registra el cambio de condición en Auditoría. No hace commit. Nunca lanza."""
    try:
        import json as _json
        from datetime import datetime, timezone
        from app.models_audit_finanzas import AuditLogFinanzas
        org_id = getattr(colegiado, "organization_id", None) or 1
        actor = _actor_sistema(db, org_id)
        if actor is None:
            logger.error("[habilidad] sin usuario para la auditoría del colegiado %s", colegiado.id)
            return
        det = {"colegiado_id": colegiado.id, "matricula": getattr(colegiado, "codigo_matricula", None),
               "antes": decision.get("antes"), "despues": decision.get("despues"), "motivo": decision.get("motivo"),
               "origen": origen, "regla_vencimiento": decision.get("regla_vencimiento"),
               "cuotas_pendientes": decision.get("cuotas_pendientes"), "cuotas_vencidas": decision.get("cuotas_vencidas"),
               "habil_hasta_antes": decision.get("habil_hasta_antes"), "habil_hasta_despues": decision.get("habil_hasta_despues")}
        db.add(AuditLogFinanzas(
            organization_id=org_id, accion=ACCION_CAMBIO, actor_id=actor,
            actor_nombre="Sistema (revisión de habilidad)", actor_rol="sistema",
            entidad_tipo="colegiado", entidad_id=colegiado.id, monto=None,
            detalle=_json.loads(_json.dumps(det, default=str)), created_at=datetime.now(timezone.utc)))
    except Exception as e:
        logger.error("[habilidad] no se pudo auditar el cambio del colegiado %s: %s", getattr(colegiado, "id", None), e)


def decidir_condicion(db, colegiado, org: dict, *, regla_vencimiento=None, deuda_info=None,
                      solo_rehabilitar: bool = False, hoy=None) -> dict:
    """Qué haría la sincronización, SIN escribir nada. Devuelve un dict:
    cambia, antes, despues, motivo, bloqueo (por qué no cambia, si correspondía), regla_vencimiento, cuotas…"""
    from app.utils.habilidad_fecha import fecha_habilidad
    hoy = hoy or _hoy_lima()
    antes = getattr(colegiado, "condicion", None) or "inhabil"
    hv = fecha_habilidad(getattr(colegiado, "habilidad_vence", None))
    out = {"cambia": False, "antes": antes, "despues": antes, "motivo": None, "bloqueo": None,
           "habil_hasta_antes": hv.isoformat() if hv else None, "habil_hasta_despues": None}
    if antes not in ("habil", "inhabil"):          # vitalicio, fallecido, retirado, suspendido, candidato_retiro…
        out["bloqueo"] = "condición «%s»: la sincronización no la toca" % antes
        return out
    if deuda_info is None:
        from app.routers.pagos_publicos import calcular_deuda_total
        deuda_info = calcular_deuda_total(db, colegiado.id)
    r = evaluar_habilidad(deuda_info, org, colegiado, db=db, regla_vencimiento=regla_vencimiento)
    out.update({"regla_vencimiento": r.regla_vencimiento, "cuotas_pendientes": r.cuotas_pendientes_total,
                "cuotas_vencidas": r.cuotas_vencidas, "tiene_plan": r.tiene_fracc,
                "bloqueos_deuda": r.bloqueos_rehabilitar, "motivo_motor": r.motivo, "debe_inhabilitar": r.debe_inhabilitar})
    if antes == "habil" and r.debe_inhabilitar:
        if r.tiene_fracc:
            out["bloqueo"] = "plan de fraccionamiento activo"
        elif hv is not None and hv >= hoy:
            out["bloqueo"] = "hábil hasta futuro (%s)" % hv.isoformat()
        elif solo_rehabilitar:
            out["bloqueo"] = "este evento solo puede rehabilitar (cobro en Caja)"
        else:
            out.update({"cambia": True, "despues": "inhabil", "motivo": r.motivo})
    elif antes == "inhabil" and not r.debe_inhabilitar:
        if tiene_marca_manual(db, colegiado):
            out["bloqueo"] = "inhabilitación manual"
        elif r.bloqueos_rehabilitar:
            tipos = sorted({b["tipo"] for b in r.bloqueos_rehabilitar})
            out["bloqueo"] = "deuda pendiente: " + ", ".join("multa" if t == "multa" else "cuota extraordinaria" for t in tipos)
        elif r.tiene_fracc:
            # Plan activo y al día: «hábil hasta» por la regla del plan (congelada): fin del mes en curso o lo ya
            # ganado con cuotas del plan pagadas, lo mayor. Nunca el 31/12.
            from app.utils.habilidad_fecha import fin_de_mes
            nueva = fin_de_mes(hoy)
            try:
                from sqlalchemy import text as _text
                hh = db.execute(_text("""SELECT max(fc.habilidad_hasta) FROM fraccionamiento_cuotas fc
                    JOIN fraccionamientos f ON f.id = fc.fraccionamiento_id
                    WHERE f.colegiado_id = :c AND f.estado = 'activo' AND fc.pagada"""), {"c": colegiado.id}).scalar()
                if hh is not None:
                    hh = hh.date() if hasattr(hh, "date") and not isinstance(hh, type(hoy)) else hh
                    if hh > nueva:
                        nueva = hh
            except Exception as e:
                logger.warning("[habilidad] hábil hasta del plan no leído para %s: %s", colegiado.id, e)
            if hv and hv > nueva:                            # nunca acorta
                nueva = hv
            out.update({"cambia": True, "despues": "habil", "motivo": "sin motivo de inhabilidad (plan activo al día)",
                        "habil_hasta_despues": nueva.isoformat()})
        else:
            from datetime import date
            nueva = date(hoy.year, 12, 31)                  # lo de siempre
            try:
                from app.utils.habilidad_hasta import calcular as _calc_hasta
                calc, _regla = _calc_hasta(db, colegiado, hoy)
                if calc and calc > nueva:
                    nueva = calc
            except Exception as e:
                logger.warning("[habilidad] hábil hasta no calculado para %s: %s", colegiado.id, e)
            if hv and hv > nueva:                            # nunca acorta
                nueva = hv
            out.update({"cambia": True, "despues": "habil", "motivo": "sin motivo de inhabilidad",
                        "habil_hasta_despues": nueva.isoformat()})
    return out


def sincronizar_condicion(db, colegiado, org: dict, *, solo_rehabilitar: bool = False, origen: str = None) -> bool:
    """
    Evalúa la deuda actual y actualiza colegiado.condicion si corresponde (reglas de la tanda 51, arriba).
    Retorna True si se cambió la condición. NO llama a db.commit() — el llamador debe hacerlo.
    `solo_rehabilitar`: el evento solo puede mejorar la condición (cobro en Caja). `origen`: para la Auditoría.
    """
    from datetime import datetime, timezone
    from app.utils.habilidad_fecha import vence_hasta

    # Si es VITALICIO, nunca inhabilitar
    if getattr(colegiado, "condicion", "") == "vitalicio":
        return False

    # Tanda 51: la sesión de la app no hace autoflush; sin esto, tras un cobro el motor leía las cuotas recién
    # pagadas como pendientes.
    try:
        db.flush()
    except Exception as e:
        logger.warning("[habilidad] flush previo falló para %s: %s", getattr(colegiado, "id", None), e)

    origen = origen or _origen_llamador()
    # OpenPay / voucher (aprobar_pago.py, intocable) revierte a hábil si esta función inhabilita («un pago solo
    # mejora»): se trata como «solo rehabilitar» para que la Auditoría no registre un cambio que no ocurre.
    if origen.startswith("services.aprobar_pago"):
        solo_rehabilitar = True
    d = decidir_condicion(db, colegiado, org or {}, solo_rehabilitar=solo_rehabilitar)
    if not d["cambia"]:
        return False
    if d["despues"] == "inhabil":
        colegiado.condicion = "inhabil"
        colegiado.motivo_inhabilidad = d["motivo"]
        logger.info(f"sincronizar_condicion: #{colegiado.id} → INHÁBIL | {d['motivo']}")
    else:
        from datetime import date
        colegiado.condicion = "habil"
        colegiado.motivo_inhabilidad = None
        colegiado.habilidad_vence = vence_hasta(date.fromisoformat(d["habil_hasta_despues"]))
        logger.info(f"sincronizar_condicion: #{colegiado.id} → HÁBIL (deuda normalizada) hasta {d['habil_hasta_despues']}")
    try:
        colegiado.fecha_actualizacion_condicion = datetime.now(timezone.utc)
    except Exception:
        pass
    auditar_cambio(db, colegiado, d, origen)
    return True
