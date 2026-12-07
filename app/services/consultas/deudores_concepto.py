"""app/services/consultas/deudores_concepto.py — Consulta «Deudores por concepto» (tanda 50, etapa 1).

100 % LECTURA. Una sola fuente SQL parametrizada (no llama al motor de habilidad: el motor no
trabaja por concepto).

Criterio por defecto (decidido por Duilio, 7-dic-2026):
  - deudor = deuda 'pending' o 'partial' con SALDO > 0, en gestión 'vigente', 'en_cobranza' o
    'fraccionada' (el estado de gestión se puede cambiar en pantalla);
  - monto adeudado = saldo real (debts.balance);
  - una fila por DEUDA (un colegiado con varias deudas del concepto aparece en varias filas);
    "deudores" = colegiados distintos.

Concepto: la lista sale de la base (conceptos del catálogo que tienen deudas vivas) + el concepto
VIRTUAL «Sin concepto (sin catálogo)» = deudas con concepto_cobro_id NULL. Los datos NO se corrigen:
el catálogo se muestra tal cual (p. ej. CUOT-EXT se llama «… Bingazo» y guarda extraordinarias
2020–2025; por eso cada concepto lleva su rango real de periodos en la etiqueta).

Año: left(periodo, 4) cuando el periodo empieza con 4 dígitos; «Sin periodo» para el resto.
"""
from sqlalchemy import bindparam, text

from app.services.consultas.motor import Columna, Consulta, Filtro, registrar

CLAVE = "deudores-concepto"

ESTADOS = [
    {"valor": "pending", "etiqueta": "Pendiente"},
    {"valor": "partial", "etiqueta": "Parcial"},
]
ESTADOS_DEFECTO = ["partial", "pending"]

GESTION_ETIQUETAS = {
    "vigente": "Vigente", "en_cobranza": "En cobranza", "fraccionada": "Fraccionada",
    "condonada": "Condonada", "exonerada": "Exonerada", "compensada": "Compensada",
    "justificada": "Justificada", "anulada": "Anulada",
}
GESTION_DEFECTO = ["en_cobranza", "fraccionada", "vigente"]

CONDICION_ETIQUETAS = {
    "habil": "Hábil", "inhabil": "Inhábil", "vitalicio": "Vitalicio",
    "fallecido": "Fallecido", "retirado": "Retirado", "suspendido": "Suspendido",
}

SIN_CONCEPTO = "sin"
SIN_PERIODO = "sin"
TODOS = "todos"

_RE_ANIO = "^[0-9]{4}"


# ── Listas dinámicas (desde la base) ─────────────────────────────────────────────────
def lista_conceptos(db, org, _filtros=None) -> list:
    """Conceptos del catálogo con deudas vivas (pending/partial con saldo) + el virtual
    «Sin concepto». Etiqueta: código · nombre · periodos min–max [· inactivo] · N deudas vivas."""
    filas = db.execute(text("""
        SELECT d.concepto_cobro_id AS cid, cc.codigo, cc.nombre, cc.activo,
               count(*) AS vivas,
               min(CASE WHEN d.periodo ~ :re THEN left(d.periodo, 4) END) AS desde,
               max(CASE WHEN d.periodo ~ :re THEN left(d.periodo, 4) END) AS hasta
        FROM debts d
        LEFT JOIN conceptos_cobro cc ON cc.id = d.concepto_cobro_id
        WHERE d.organization_id = :org
          AND d.status IN ('pending', 'partial') AND d.balance > 0.005
        GROUP BY d.concepto_cobro_id, cc.codigo, cc.nombre, cc.activo
    """), {"org": org, "re": _RE_ANIO}).fetchall()
    out = [{"valor": TODOS, "etiqueta": "Todos los conceptos"}]
    sin = None
    catalogo = []
    for f in filas:
        rango = ""
        if f.desde:
            rango = f.desde if f.desde == f.hasta else "%s–%s" % (f.desde, f.hasta)
        if f.cid is None:
            sin = {"valor": SIN_CONCEPTO, "etiqueta": "Sin concepto (sin catálogo) · %s deudas vivas" % _miles(f.vivas),
                   "vivas": int(f.vivas), "virtual": True}
            continue
        partes = [p for p in (f.codigo, f.nombre) if p] or ["Concepto %s" % f.cid]
        if rango:
            partes.append("periodos " + rango)
        if f.activo is False:
            partes.append("inactivo")
        partes.append("%s deudas vivas" % _miles(f.vivas))
        catalogo.append({"valor": str(f.cid), "etiqueta": " · ".join(partes), "vivas": int(f.vivas),
                         "activo": f.activo is not False, "codigo": f.codigo or ""})
    catalogo.sort(key=lambda o: (o["codigo"] or "~", o["valor"]))
    out.extend(catalogo)
    if sin:
        out.append(sin)
    return out


def lista_anios(db, org, filtros=None) -> list:
    """Años con deudas vivas para el concepto elegido (o para todos), del más reciente al más antiguo."""
    filtros = filtros or {}
    where, params = _where_concepto(filtros.get("concepto"), org)
    filas = db.execute(text("""
        SELECT CASE WHEN d.periodo ~ :re THEN left(d.periodo, 4) END AS anio, count(*) AS n
        FROM debts d
        WHERE d.organization_id = :org AND d.status IN ('pending', 'partial') AND d.balance > 0.005
        """ + where + """
        GROUP BY 1
    """), dict(params, re=_RE_ANIO)).fetchall()
    anios = sorted((f for f in filas if f.anio), key=lambda f: f.anio, reverse=True)
    out = [{"valor": TODOS, "etiqueta": "Todos los años"}]
    out += [{"valor": f.anio, "etiqueta": "%s · %s deudas" % (f.anio, _miles(f.n))} for f in anios]
    sinp = [f for f in filas if not f.anio]
    if sinp:
        out.append({"valor": SIN_PERIODO, "etiqueta": "Sin periodo · %s deudas" % _miles(sinp[0].n)})
    return out


def lista_condiciones(db, org, _filtros=None) -> list:
    filas = db.execute(text("""
        SELECT DISTINCT condicion FROM colegiados
        WHERE organization_id = :org AND condicion IS NOT NULL ORDER BY condicion
    """), {"org": org}).fetchall()
    out = [{"valor": TODOS, "etiqueta": "Todas las condiciones"}]
    out += [{"valor": f.condicion, "etiqueta": CONDICION_ETIQUETAS.get(f.condicion, f.condicion)} for f in filas]
    return out


def lista_gestiones(db, org, _filtros=None) -> list:
    """Estados de gestión presentes en deudas vivas + los del criterio por defecto (aunque hoy no haya)."""
    filas = db.execute(text("""
        SELECT DISTINCT estado_gestion FROM debts
        WHERE organization_id = :org AND status IN ('pending', 'partial') AND estado_gestion IS NOT NULL
    """), {"org": org}).fetchall()
    valores = set(GESTION_DEFECTO) | {f.estado_gestion for f in filas}
    orden = list(GESTION_ETIQUETAS)
    return [{"valor": v, "etiqueta": GESTION_ETIQUETAS.get(v, v)}
            for v in sorted(valores, key=lambda v: (orden.index(v) if v in orden else 99, v))]


# ── SQL de la fuente ─────────────────────────────────────────────────────────────────
def _where_concepto(concepto, org):
    if concepto in (None, "", TODOS):
        return "", {"org": org}
    if concepto == SIN_CONCEPTO:
        return " AND d.concepto_cobro_id IS NULL", {"org": org}
    return " AND d.concepto_cobro_id = :cid", {"org": org, "cid": int(concepto)}


def _armar_where(org, f):
    where, params = _where_concepto(f.get("concepto"), org)
    anio = f.get("anio")
    if anio == SIN_PERIODO:
        where += " AND (d.periodo IS NULL OR d.periodo !~ :re)"
        params["re"] = _RE_ANIO
    elif anio not in (None, "", TODOS):
        where += " AND d.periodo ~ :re AND left(d.periodo, 4) = :anio"
        params["re"] = _RE_ANIO
        params["anio"] = anio
    cond = f.get("condicion")
    if cond not in (None, "", TODOS):
        where += " AND c.condicion = :cond"
        params["cond"] = cond
    q = (f.get("q") or "").strip()
    if q:
        patron = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        where += " AND (c.apellidos_nombres ILIKE :q OR c.codigo_matricula ILIKE :q)"
        params["q"] = patron
    params["estados"] = list(f.get("estado") or ESTADOS_DEFECTO)
    params["gestiones"] = list(f.get("gestion") or GESTION_DEFECTO)
    return where, params


_BASE = """
    FROM debts d
    JOIN colegiados c ON c.id = d.colegiado_id AND c.organization_id = :org
    WHERE d.organization_id = :org
      AND d.status IN :estados
      AND d.estado_gestion IN :gestiones
      AND d.balance > 0.005
"""

_ORDEN_SQL = {
    "nombre": "c.apellidos_nombres ASC NULLS LAST, c.codigo_matricula ASC, d.periodo ASC NULLS LAST, d.id ASC",
    "monto_desc": "d.balance DESC, c.apellidos_nombres ASC NULLS LAST, d.id ASC",
    "monto_asc": "d.balance ASC, c.apellidos_nombres ASC NULLS LAST, d.id ASC",
}


def _txt(sql):
    return text(sql).bindparams(bindparam("estados", expanding=True), bindparam("gestiones", expanding=True))


def ejecutar(db, org, filtros, orden, page, size) -> dict:
    where, params = _armar_where(org, filtros)
    tot = db.execute(_txt("""
        SELECT count(*) AS deudas, count(DISTINCT d.colegiado_id) AS deudores, coalesce(sum(d.balance), 0) AS monto
    """ + _BASE + where), params).fetchone()
    grupos = db.execute(_txt("""
        SELECT d.estado_gestion AS gestion, d.status AS estado,
               count(*) AS deudas, count(DISTINCT d.colegiado_id) AS deudores, coalesce(sum(d.balance), 0) AS monto
    """ + _BASE + where + """
        GROUP BY d.estado_gestion, d.status
    """), params).fetchall()
    filas = db.execute(_txt("""
        SELECT d.id, c.codigo_matricula, c.apellidos_nombres, c.condicion, d.concept, d.periodo,
               d.balance, d.status, d.estado_gestion, cc.nombre AS concepto_catalogo
    """ + _BASE.replace("WHERE d.organization_id", "LEFT JOIN conceptos_cobro cc ON cc.id = d.concepto_cobro_id\n    WHERE d.organization_id")
        + where + " ORDER BY " + _ORDEN_SQL[orden] + " LIMIT :lim OFFSET :off"),
        dict(params, lim=size, off=(page - 1) * size)).fetchall()

    orden_g = list(GESTION_ETIQUETAS)
    por_estado = sorted(
        ({"gestion": g.gestion, "estado": g.estado, "etiqueta": _etiqueta_estado(g.estado, g.gestion),
          "deudores": int(g.deudores), "deudas": int(g.deudas), "monto": _r2(g.monto)} for g in grupos),
        key=lambda x: (orden_g.index(x["gestion"]) if x["gestion"] in orden_g else 99, x["estado"]))
    return {
        "total": int(tot.deudas),
        "totales": {"deudores": int(tot.deudores), "deudas": int(tot.deudas), "monto": _r2(tot.monto),
                    "por_estado": por_estado,
                    "nota": "Un colegiado con deudas en varios estados cuenta en cada uno: "
                            "la suma de deudores por estado puede ser mayor que el total."},
        "filas": [{
            "matricula": f.codigo_matricula or "—",
            "apellidos_nombres": f.apellidos_nombres or "",
            "condicion": CONDICION_ETIQUETAS.get(f.condicion, f.condicion or "—"),
            "condicion_clave": f.condicion or "",
            "concepto": (f.concept or f.concepto_catalogo or "—").strip(),
            "periodo": f.periodo or "—",
            "monto": _r2(f.balance),
            "estado": _etiqueta_estado(f.status, f.estado_gestion),
            "estado_clave": f.status,
        } for f in filas],
    }


def criterio(f) -> str:
    est = " o ".join(e["etiqueta"].lower() for e in ESTADOS if e["valor"] in (f.get("estado") or ESTADOS_DEFECTO))
    ges = ", ".join(GESTION_ETIQUETAS.get(g, g).lower() for g in (f.get("gestion") or GESTION_DEFECTO))
    return ("Deudor = deuda %s con saldo mayor a cero, en gestión %s. Monto adeudado = saldo real. "
            "Una fila por deuda; «deudores» = colegiados distintos." % (est, ges))


def _etiqueta_estado(status, gestion):
    st = {"pending": "Pendiente", "partial": "Parcial"}.get(status, status or "—")
    return "%s · %s" % (st, GESTION_ETIQUETAS.get(gestion, gestion or "—"))


def _r2(x):
    return round(float(x or 0), 2)


def _miles(n):
    return "{:,}".format(int(n or 0))


CONSULTA = registrar(Consulta(
    clave=CLAVE,
    titulo="Deudores por concepto",
    descripcion="Quién debe qué: deudas vivas por concepto, año, condición y estado.",
    columnas=[
        Columna("matricula", "Matrícula", "mono"),
        Columna("apellidos_nombres", "Apellidos y nombres"),
        Columna("condicion", "Condición", "condicion"),
        Columna("concepto", "Concepto"),
        Columna("periodo", "Período", "mono"),
        Columna("monto", "Monto adeudado", "monto"),
        Columna("estado", "Estado", "estado"),
    ],
    filtros=[
        Filtro("concepto", "Concepto", "opcion", defecto=TODOS, origen=lista_conceptos),
        Filtro("anio", "Año / período", "opcion", defecto=TODOS, origen=lista_anios, depende_de="concepto"),
        Filtro("condicion", "Condición", "opcion", defecto=TODOS, origen=lista_condiciones),
        Filtro("estado", "Estado de la deuda", "multi", defecto=ESTADOS_DEFECTO, fijos=ESTADOS),
        Filtro("gestion", "Estado de gestión", "multi", defecto=GESTION_DEFECTO, origen=lista_gestiones,
               ayuda="Por defecto: vigente, en cobranza y fraccionada."),
        Filtro("q", "Buscar (nombre o matrícula)", "texto", defecto=""),
    ],
    ordenes={"nombre": "Apellidos y nombres (A-Z)", "monto_desc": "Monto (mayor a menor)",
             "monto_asc": "Monto (menor a mayor)"},
    orden_defecto="nombre",
    # Etapa 1: ver. Decisión de Duilio (7-dic): admin, secretaría, tesorero, decano, sote = ver y exportar;
    # caja (cajero) = solo ver. La exportación llega en las etapas 2 y 3.
    roles_ver=("admin", "secretaria", "tesorero", "decano", "sote", "cajero"),
    roles_exportar=("admin", "secretaria", "tesorero", "decano", "sote"),
    ejecutar=ejecutar,
    criterio=criterio,
))
