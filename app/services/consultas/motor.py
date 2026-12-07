"""app/services/consultas/motor.py — Motor común del Mega Módulo de Consultas (tanda 50, etapa 1).

100 % LECTURA. Ninguna función escribe.

Cada consulta declara:
  - filtros permitidos (lista blanca: clave, tipo, valores válidos, valor por defecto);
  - órdenes permitidos (lista blanca de claves; el SQL de cada orden lo pone la consulta);
  - columnas (clave, etiqueta, tipo de celda);
  - roles que pueden verla;
  - `ejecutar(db, org, filtros, orden, page, size)` -> {filas, total, totales...}
  - `opciones(db, org, filtros)` -> listas dinámicas para los filtros (desde la base).

El motor valida TODO lo que llega del navegador contra esas listas blancas antes de que la
consulta arme su SQL (siempre con parámetros enlazados). Un valor fuera de lista -> ValueError
(el router responde 400 sin ejecutar SQL). La paginación es en servidor: 25 filas por defecto.
"""
from dataclasses import dataclass, field
from typing import Callable, Optional

TAMANO_PAGINA = 25
TAMANO_MAXIMO = 100
TEXTO_MAXIMO = 80


@dataclass
class Filtro:
    clave: str
    etiqueta: str
    tipo: str                      # 'opcion' (uno de una lista) | 'multi' (varios de una lista) | 'texto'
    defecto: object = None
    # Para 'opcion'/'multi': función (db, org, filtros_parciales) -> lista de {valor, etiqueta, ...}.
    # La validación usa ESA lista (dinámica, desde la base): no hay valores fijos en el código.
    origen: Optional[Callable] = None
    # Para 'multi' con valores fijos de dominio (p. ej. estados): lista de {valor, etiqueta}.
    fijos: Optional[list] = None
    depende_de: Optional[str] = None   # la lista se recalcula al cambiar este filtro
    ayuda: str = ""


@dataclass
class Columna:
    clave: str
    etiqueta: str
    tipo: str = "texto"            # 'texto' | 'mono' | 'monto' | 'estado' | 'condicion'


@dataclass
class Consulta:
    clave: str
    titulo: str
    descripcion: str
    columnas: list
    filtros: list
    ordenes: dict                  # clave -> etiqueta (el SQL lo resuelve la consulta)
    orden_defecto: str
    roles_ver: tuple
    ejecutar: Callable             # (db, org, filtros, orden, page, size) -> dict
    criterio: Callable             # (filtros) -> str legible: "qué cuenta esta consulta"
    roles_exportar: tuple = field(default_factory=tuple)   # etapa 2-3 (aún sin uso)


REGISTRO: dict = {}


def registrar(consulta: Consulta) -> Consulta:
    if consulta.clave in REGISTRO:
        raise RuntimeError("Consulta duplicada: %s" % consulta.clave)
    REGISTRO[consulta.clave] = consulta
    return consulta


def obtener(clave: str) -> Optional[Consulta]:
    return REGISTRO.get(clave)


def puede_ver(consulta: Consulta, rol: Optional[str]) -> bool:
    return (rol or "") in consulta.roles_ver


def _lista_valores(f: Filtro, db, org, parciales: dict) -> list:
    if f.fijos is not None:
        return f.fijos
    return f.origen(db, org, parciales) if f.origen else []


def validar_filtros(consulta: Consulta, crudos: dict, db, org) -> dict:
    """Devuelve los filtros validados. Lanza ValueError ante cualquier valor no permitido.
    Los filtros se validan en el orden declarado: uno que `depende_de` otro ve el valor ya validado."""
    validos = {}
    conocidos = {f.clave for f in consulta.filtros} | {"page", "size", "orden"}
    extra = sorted(k for k in crudos if k not in conocidos)
    if extra:
        raise ValueError("Filtro no permitido: %s" % ", ".join(extra))
    for f in consulta.filtros:
        crudo = crudos.get(f.clave)
        if f.tipo == "texto":
            v = _uno(crudo) or ""
            v = " ".join(v.split())
            if len(v) > TEXTO_MAXIMO:
                raise ValueError("Búsqueda demasiado larga (máx. %d caracteres)" % TEXTO_MAXIMO)
            validos[f.clave] = v
            continue
        permitidos = {str(o["valor"]) for o in _lista_valores(f, db, org, validos)}
        if f.tipo == "opcion":
            v = _uno(crudo)
            v = str(v) if v not in (None, "") else ("" if f.defecto is None else str(f.defecto))
            if v not in permitidos:
                raise ValueError("Valor no permitido en «%s»: %s" % (f.etiqueta, v))
            validos[f.clave] = v
        elif f.tipo == "multi":
            if crudo in (None, "", []):
                vals = list(f.defecto or [])
            else:
                vals = crudo if isinstance(crudo, list) else str(crudo).split(",")
                vals = [str(x).strip() for x in vals if str(x).strip()]
            malos = [x for x in vals if x not in permitidos]
            if malos:
                raise ValueError("Valor no permitido en «%s»: %s" % (f.etiqueta, ", ".join(malos)))
            if not vals:
                raise ValueError("Elige al menos un valor en «%s»" % f.etiqueta)
            # orden estable y sin repetidos
            validos[f.clave] = sorted(set(vals))
        else:
            raise ValueError("Tipo de filtro desconocido: %s" % f.tipo)
    return validos


def _entero(v, defecto, minimo, maximo, nombre):
    if v in (None, ""):
        return defecto
    try:
        n = int(v)
    except (TypeError, ValueError):
        raise ValueError("«%s» debe ser un número" % nombre)
    return max(minimo, min(maximo, n))


def ejecutar(clave: str, db, org: int, crudos: dict) -> dict:
    """Valida y ejecuta una consulta. `crudos`: dict de parámetros (valores str o list[str])."""
    c = obtener(clave)
    if c is None:
        raise LookupError("Consulta inexistente: %s" % clave)
    filtros = validar_filtros(c, crudos, db, org)
    orden = crudos.get("orden")
    orden = (orden[0] if isinstance(orden, list) else orden) or c.orden_defecto
    if orden not in c.ordenes:
        raise ValueError("Orden no permitido: %s" % orden)
    size = _entero(_uno(crudos.get("size")), TAMANO_PAGINA, 1, TAMANO_MAXIMO, "size")
    page = _entero(_uno(crudos.get("page")), 1, 1, 10 ** 6, "page")
    res = c.ejecutar(db, org, filtros, orden, page, size)
    total = int(res.get("total") or 0)
    pages = max(1, (total + size - 1) // size)
    if page > pages:                       # página fuera de rango -> última página real
        page = pages
        res = c.ejecutar(db, org, filtros, orden, page, size)
    res["pagina"] = {"page": page, "size": size, "pages": pages, "total": total}
    res["filtros"] = filtros
    res["orden"] = orden
    res["criterio"] = c.criterio(filtros)
    return res


def _uno(v):
    return v[0] if isinstance(v, list) and v else v


def opciones(clave: str, db, org: int, crudos: dict) -> dict:
    """Definición de la consulta + listas dinámicas de sus filtros (para pintar la pantalla).
    Si llegan filtros (p. ej. concepto), las listas dependientes se calculan para ese valor."""
    c = obtener(clave)
    if c is None:
        raise LookupError("Consulta inexistente: %s" % clave)
    parciales = {}
    out = []
    for f in c.filtros:
        d = {"clave": f.clave, "etiqueta": f.etiqueta, "tipo": f.tipo, "defecto": f.defecto,
             "depende_de": f.depende_de, "ayuda": f.ayuda}
        if f.tipo in ("opcion", "multi"):
            lista = _lista_valores(f, db, org, parciales)
            d["opciones"] = lista
            crudo = _uno(crudos.get(f.clave)) if f.tipo == "opcion" else None
            valores = {str(o["valor"]) for o in lista}
            if f.tipo == "opcion":
                parciales[f.clave] = crudo if crudo in valores else (
                    str(f.defecto) if f.defecto is not None and str(f.defecto) in valores else None)
            else:
                parciales[f.clave] = list(f.defecto or [])
        out.append(d)
    return {
        "clave": c.clave, "titulo": c.titulo, "descripcion": c.descripcion,
        "columnas": [{"clave": x.clave, "etiqueta": x.etiqueta, "tipo": x.tipo} for x in c.columnas],
        "filtros": out,
        "ordenes": [{"valor": k, "etiqueta": v} for k, v in c.ordenes.items()],
        "orden_defecto": c.orden_defecto,
        "tamano_pagina": TAMANO_PAGINA,
    }
