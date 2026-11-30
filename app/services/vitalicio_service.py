"""
app/services/vitalicio_service.py — Tanda 32: VITALICIO configurable por la gestión (solo consulta).

Qué hace:
  · Parámetros editables (Parámetros › Vitalicio; admin y sote; versionado con quién y cuándo en parametros_sistema):
      criterio · anios_requeridos · aportaciones_minimas · exige_cotizacion_efectiva · condonar_deuda_posterior.
  · Lista «Posibles vitalicios» según el criterio activo (o el que se elija para comparar), con años, aportaciones y deuda.

Qué NO hace (decisión de Duilio, 30-nov-2026):
  · NO declara vitalicio a nadie: la declaración sigue siendo MANUAL (Secretaría / lote). Ningún proceso automático.
  · NO condona nada: «Condonar deuda posterior» queda en No y no tiene lógica detrás (el panel no deja ponerlo en Sí).
  · NO cambia condiciones, deudas ni la generación de cuotas.

Sin el SQL (sql/zClaude-t32-parametros-vitalicio.sql) todo funciona con los valores por defecto (los de hoy).
"""
import re
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import text
from sqlalchemy.orm import Session

TZ_PERU = timezone(timedelta(hours=-5))
SECCION = "vitalicio"

CRITERIOS = {
    "anios_colegiatura": "Años desde la fecha de colegiatura",
    "aportaciones": "Mínimo de aportaciones pagadas",
    "anios_sin_deuda": "Años de colegiatura y sin deuda pendiente al cumplirlos",
}
DEFAULTS = {
    "criterio": "anios_colegiatura",
    "anios_requeridos": 30,
    "aportaciones_minimas": 360,
    "exige_cotizacion_efectiva": False,
    "condonar_deuda_posterior": False,
}
AVISO_HISTORIAL = ("El conteo de aportaciones depende de un historial de pagos completo. Hoy el sistema solo tiene los pagos "
                   "registrados desde la migración (casi ninguno antes de 2010): con el criterio de aportaciones la lista "
                   "puede salir vacía o corta aunque la persona haya pagado toda su vida.")


def hoy_peru() -> date:
    return datetime.now(TZ_PERU).date()


def _bool(v):
    return v is True or str(v).strip().lower() in ("true", "1", "si", "sí", "yes")


def get_config(db: Session, org_id: int = 1) -> dict:
    """Parámetros vigentes (defaults si no existe la sección) + quién y cuándo los cambió."""
    from app.services import parametros_service as PS
    cfg = dict(DEFAULTS)
    detalle = []
    try:
        sec = PS.get_seccion(db, SECCION, org_id=org_id) or {}
        detalle = PS.get_seccion_detalle(db, SECCION, org_id=org_id) or []
    except Exception:
        sec = {}
    if sec.get("criterio") in CRITERIOS:
        cfg["criterio"] = sec["criterio"]
    for k, lo, hi in (("anios_requeridos", 1, 60), ("aportaciones_minimas", 1, 1200)):
        try:
            v = int(float(sec[k]))
            if lo <= v <= hi:
                cfg[k] = v
        except (KeyError, TypeError, ValueError):
            pass
    if "exige_cotizacion_efectiva" in sec:
        cfg["exige_cotizacion_efectiva"] = _bool(sec["exige_cotizacion_efectiva"])
    cfg["condonar_deuda_posterior"] = False          # sin lógica de condonación (tanda 32): siempre No
    cfg["sql_listo"] = bool(sec)
    cfg["registro"] = [{"clave": d["clave"], "etiqueta": d.get("etiqueta"), "valor": d.get("valor"),
                        "cambiado_por": d.get("cambiado_por"), "cambiado_en": d.get("cambiado_en"),
                        "motivo": d.get("motivo")} for d in detalle]
    return cfg


def validar_parametro(clave: str, valor):
    """Valida un cambio de la sección 'vitalicio' ANTES de guardarlo (panel de Parámetros). Devuelve el valor limpio."""
    if clave == "criterio":
        v = str(valor or "").strip()
        if v not in CRITERIOS:
            raise ValueError("Criterio inválido. Valores: %s." % ", ".join(
                "%s (%s)" % (k, t.lower()) for k, t in CRITERIOS.items()))
        return v
    if clave in ("anios_requeridos", "aportaciones_minimas"):
        lo, hi = (1, 60) if clave == "anios_requeridos" else (1, 1200)
        try:
            f = float(valor)
        except (TypeError, ValueError):
            raise ValueError("Escriba un número entero.")
        if f != int(f) or not (lo <= f <= hi):
            raise ValueError("Escriba un número entero entre %d y %d." % (lo, hi))
        return int(f)
    if clave == "exige_cotizacion_efectiva":
        return _bool(valor)
    if clave == "condonar_deuda_posterior":
        if _bool(valor):
            raise ValueError("La condonación de la deuda posterior aún no está implementada ni aprobada: este valor queda en No.")
        return False
    raise ValueError("Parámetro de vitalicio desconocido: %s" % clave)


def meses_periodo(periodo) -> int:
    """Meses que cubre un registro según su periodo: '2018' → 12, '2026-05' → 1, '1996-09:12' → 4, '2009-01:03,08:12' → 8."""
    p = (periodo or "").strip()
    if re.fullmatch(r"\d{4}", p):
        return 12
    m = re.fullmatch(r"\d{4}-(.+)", p)
    if not m:
        return 1
    n = 0
    for parte in m.group(1).split(","):
        ab = re.split(r"[:\-]", parte.strip())
        try:
            n += (int(ab[-1]) - int(ab[0]) + 1) if len(ab) >= 2 else 1
        except ValueError:
            n += 1
    return max(n, 1)


def _inicio_periodo(per, due):
    m = re.match(r"^(\d{4})(?:-(\d{2}))?", (per or "").strip())
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2) or 1), 1)
        except ValueError:
            return None
    if due is not None:
        return due.date() if hasattr(due, "date") else due
    return None


def _cumple_anios(fc: date, anios: int) -> date:
    try:
        return fc.replace(year=fc.year + anios)
    except ValueError:                       # 29 de febrero
        return fc.replace(year=fc.year + anios, day=28)


def posibles_vitalicios(db: Session, org_id: int = 1, criterio: str = None, hoy: date = None) -> dict:
    """Colegiados que NO son vitalicios y cumplen el criterio (el activo, o `criterio` para comparar). Solo lectura."""
    cfg = get_config(db, org_id)
    crit = criterio if criterio in CRITERIOS else cfg["criterio"]
    hoy = hoy or hoy_peru()
    N, M = cfg["anios_requeridos"], cfg["aportaciones_minimas"]

    cols = db.execute(text("""
        SELECT id, codigo_matricula, apellidos_nombres, condicion, fecha_colegiatura
        FROM colegiados
        WHERE organization_id = :o AND fecha_colegiatura IS NOT NULL
          AND coalesce(condicion, '') NOT IN ('vitalicio', 'fallecido', 'retirado', 'baja')"""), {"o": org_id}).fetchall()
    aport = defaultdict(int)
    for cid, per in db.execute(text("""
            SELECT d.colegiado_id, d.periodo FROM debts d
            WHERE d.organization_id = :o AND d.debt_type = 'cuota_ordinaria' AND d.status IN ('paid', 'pagado')"""),
            {"o": org_id}).fetchall():
        aport[cid] += meses_periodo(per)
    deudas = defaultdict(list)
    for cid, per, bal, due in db.execute(text("""
            SELECT d.colegiado_id, d.periodo, d.balance, d.due_date FROM debts d
            WHERE d.organization_id = :o AND d.status IN ('pending', 'partial')
              AND d.estado_gestion IN ('vigente', 'en_cobranza') AND d.balance > 0"""), {"o": org_id}).fetchall():
        deudas[cid].append((per, float(bal or 0), due))
    planes = {}
    for cid, saldo, desde in db.execute(text("""
            SELECT f.colegiado_id, sum(f.saldo_pendiente),
                   min((SELECT min(coalesce(substring(d.periodo from '^[0-9]{4}(?:-[0-9]{2})?'), to_char(d.due_date, 'YYYY-MM')))
                        FROM debts d
                        WHERE d.fraccionamiento_id_origen = f.id
                           OR (d.fraccionamiento_id = f.id AND coalesce(d.debt_type, '') <> 'fraccionamiento'
                               AND d.estado_gestion = 'fraccionada')))
            FROM fraccionamientos f WHERE f.organization_id = :o AND f.estado = 'activo' GROUP BY f.colegiado_id"""),
            {"o": org_id}).fetchall():
        planes[cid] = (float(saldo or 0), desde)

    filas = []
    for c in cols:
        fc = c.fecha_colegiatura.date() if hasattr(c.fecha_colegiatura, "date") else c.fecha_colegiatura
        anios = hoy.year - fc.year - ((hoy.month, hoy.day) < (fc.month, fc.day))
        fcum = _cumple_anios(fc, N)
        antes = despues = 0.0
        for per, bal, due in deudas[c.id]:
            ini = _inicio_periodo(per, due)
            if ini is None or ini < fcum:       # sin fecha: cuenta como anterior (conservador)
                antes += bal
            else:
                despues += bal
        saldo_plan, plan_desde = planes.get(c.id, (0.0, None))
        if saldo_plan > 0.005:
            ini = _inicio_periodo(plan_desde, None) if plan_desde else None
            if ini is None or ini < fcum:
                antes += saldo_plan
            else:
                despues += saldo_plan
        total = round(antes + despues, 2)
        a = aport.get(c.id, 0)
        cumple = {
            "anios_colegiatura": anios >= N,
            "aportaciones": a >= M,
            "anios_sin_deuda": anios >= N and antes <= 0.005,
        }[crit]
        if not cumple:
            continue
        filas.append({
            "colegiado_id": c.id, "matricula": c.codigo_matricula, "nombre": c.apellidos_nombres, "condicion": c.condicion,
            "fecha_colegiatura": fc.isoformat(), "anios": anios, "cumple_el": fcum.isoformat() if anios >= N else None,
            "aportaciones": a, "deuda_total": total, "deuda_antes": round(antes, 2), "deuda_despues": round(despues, 2),
            "saldo_plan": round(saldo_plan, 2),
            "cumple_cotizacion": (total <= 0.005) if cfg["exige_cotizacion_efectiva"] else None,
        })
    filas.sort(key=lambda f: (f["matricula"] or ""))
    con = [f for f in filas if f["deuda_total"] > 0.005]
    return {
        "criterio": crit, "criterio_texto": CRITERIOS[crit], "criterio_activo": cfg["criterio"],
        "anios_requeridos": N, "aportaciones_minimas": M,
        "exige_cotizacion_efectiva": cfg["exige_cotizacion_efectiva"], "condonar_deuda_posterior": False,
        "hoy": hoy.isoformat(), "filas": filas,
        "resumen": {"cumplen": len(filas), "con_deuda": len(con), "monto_deuda": round(sum(f["deuda_total"] for f in con), 2),
                    "deuda_posterior": round(sum(f["deuda_despues"] for f in filas), 2)},
        "aviso_historial": AVISO_HISTORIAL, "registro": cfg["registro"], "sql_listo": cfg["sql_listo"],
        "declaracion": "manual",
    }


def csv_posibles(datos: dict) -> str:
    """CSV (separador ';', decimales con coma) para abrir en Excel."""
    def esc(v):
        s = "" if v is None else str(v)
        return '"' + s.replace('"', '""') + '"' if any(ch in s for ch in ';"\n') else s
    def sol(x):
        return ("%.2f" % float(x or 0)).replace(".", ",")
    cab = ["matricula", "apellidos_nombres", "condicion", "fecha_colegiatura", "anios", "cumple_el", "aportaciones_registradas",
           "deuda_total", "deuda_antes_de_cumplir", "deuda_despues_de_cumplir", "saldo_plan_activo"]
    if datos.get("exige_cotizacion_efectiva"):
        cab.append("cumple_cotizacion")
    out = [";".join(cab)]
    for f in datos["filas"]:
        fila = [f["matricula"], f["nombre"], f["condicion"], f["fecha_colegiatura"], f["anios"], f["cumple_el"], f["aportaciones"],
                sol(f["deuda_total"]), sol(f["deuda_antes"]), sol(f["deuda_despues"]), sol(f["saldo_plan"])]
        if datos.get("exige_cotizacion_efectiva"):
            fila.append("Sí" if f["cumple_cotizacion"] else "No")
        out.append(";".join(esc(x) for x in fila))
    return "\r\n".join(out) + "\r\n"
