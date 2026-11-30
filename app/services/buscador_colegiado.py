"""Buscador ÚNICO de colegiados (tanda 30): matrícula, DNI y nombre, búsqueda parcial.

Lo usan Caja, Secretaría, Pagos externos, Aportes, Asamblea y SOTE: el mismo código en todas.

Matrícula (formato NN-NNNN, alguna con letra final: 10-0136A). Acepta cualquier prefijo:
  "10", "10-", "10-1", "10-17", "10-01", "10 152", "10152"?, "0152", "152", "10-0136a".
  · Serie + número ("10-17", "10 152", "10-"): misma serie y el número empieza por lo tecleado,
    con o sin ceros a la izquierda ("10 152" → 10-0152; "10-01" → 10-01xx).
  · Solo dígitos ("0152", "152", "1017"): número que empieza por lo tecleado (con o sin ceros),
    o serie+número pegados que empiezan por lo tecleado ("100152" → 10-0152), o DNI que lo contiene.
DNI: parcial (contiene). Nombre: todas las palabras deben aparecer (en cualquier orden).
Con ceros tecleados ("10-01", "0152") el prefijo es literal; sin ceros ("10-17", "152") también
vale el número sin ceros (10-0017, 10-0152).
Orden: coincidencia exacta (matrícula o DNI) primero; luego el prefijo literal; luego el resto;
dentro de cada grupo por matrícula (búsquedas numéricas) o por apellidos (búsquedas de texto).
"""
import re

from sqlalchemy import and_, case, false, func, or_

from app.models import Colegiado

# serie (1-2 dígitos) + separador (guion y/o espacios) + número (0-5 dígitos) + letra opcional
_RE_SERIE_NUMERO = re.compile(r"^(\d{1,2})\s*(?:-|\s)\s*(\d{0,5})([A-Za-z]?)$")


def _esc(s: str) -> str:
    """Escapa los comodines de LIKE (\\, %, _)."""
    return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def normalizar(q) -> str:
    return " ".join((q or "").split())


def condicion_y_orden(q):
    """(condición SQLAlchemy, lista order_by) para el texto buscado; (None, None) si es muy corto."""
    q = normalizar(q)
    if len(q) < 2:
        return None, None

    mat = Colegiado.codigo_matricula
    serie = func.split_part(mat, "-", 1)
    numero = func.split_part(mat, "-", 2)
    numero_sin_ceros = func.ltrim(numero, "0")
    exactos = []
    prefijos = []

    m = _RE_SERIE_NUMERO.match(q)
    if m:
        s, n, letra = m.group(1), m.group(2), m.group(3).upper()
        if not n and not letra:
            cond = serie == s
        else:
            literal = numero.ilike(_esc(n + letra) + "%", escape="\\")
            alternativas = [literal]
            # Sin ceros tecleados ("10-17", "10 152"): también 10-0017…, 10-0152. Con ceros ("10-01"): literal.
            if n and not n.startswith("0"):
                alternativas.append(numero_sin_ceros.ilike(_esc(n + letra) + "%", escape="\\"))
            cond = and_(serie == s, or_(*alternativas))
            if n:
                exactos.append(func.upper(mat) == "%s-%s%s" % (s, n.zfill(4), letra))
            prefijos.append(literal)
        orden_texto = False
    elif q.isdigit():
        e = _esc(q)
        literal = or_(numero.like(e + "%", escape="\\"), func.concat(serie, numero).like(e + "%", escape="\\"))
        alternativas = [Colegiado.dni.like("%" + e + "%", escape="\\"), literal]
        # Sin ceros tecleados ("152"): también el número sin ceros (10-0152). Con ceros ("0152"): literal.
        if not q.startswith("0"):
            alternativas.append(numero_sin_ceros.like(e + "%", escape="\\"))
        cond = or_(*alternativas)
        exactos.append(Colegiado.dni == q)
        if len(q) <= 4:
            exactos.append(numero_sin_ceros == q.lstrip("0"))
        prefijos.append(literal)
        orden_texto = False
    else:
        palabras = [p for p in q.split(" ") if p]
        por_nombre = and_(*[Colegiado.apellidos_nombres.ilike("%" + _esc(p) + "%", escape="\\") for p in palabras])
        cond = or_(
            por_nombre,
            mat.ilike("%" + _esc(q) + "%", escape="\\"),
            Colegiado.dni.ilike("%" + _esc(q) + "%", escape="\\"),
        )
        exactos.append(func.upper(mat) == q.upper())
        orden_texto = True

    ramas = []
    if exactos:
        ramas.append((or_(*exactos), 0))
    if prefijos:
        ramas.append((or_(*prefijos), 1))
    rango = case(*ramas, else_=2) if ramas else case((false(), 0), else_=2)
    orden = [rango] + ([Colegiado.apellidos_nombres, mat] if orden_texto else [mat, Colegiado.apellidos_nombres])
    return cond, orden


def query_buscar(db, q, organization_id=None):
    """Query de colegiados para el texto buscado (sin limit). None si el texto es muy corto."""
    cond, orden = condicion_y_orden(q)
    if cond is None:
        return None
    query = db.query(Colegiado).filter(cond)
    if organization_id is not None:
        query = query.filter(Colegiado.organization_id == organization_id)
    return query.order_by(*orden)


def buscar_colegiados(db, q, organization_id=None, limit=20):
    """Lista de Colegiado (máx. `limit`) para el texto buscado; [] si es muy corto."""
    query = query_buscar(db, q, organization_id)
    return query.limit(limit).all() if query is not None else []


def ids_buscar(db, q, organization_id=None, limit=20):
    """Solo los ids, en el orden del buscador (para pantallas que arman su propia consulta SQL)."""
    query = query_buscar(db, q, organization_id)
    if query is None:
        return []
    return [r[0] for r in query.with_entities(Colegiado.id).limit(limit).all()]
