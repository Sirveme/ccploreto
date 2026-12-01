"""
app/routers/parametros_admin.py — API del Módulo de Parámetros del Sistema.

- LECTURA reutilizable: GET /api/admin/parametros/{seccion}  (cualquier autenticado)
    ?solo_valores=1 → {clave: valor} plano (drop-in para JS de front, p.ej. caja.js)
    sin flag        → {seccion, etiqueta, parametros:[...metadata...]} para el panel
- ESCRITURA (solo rol admin): POST /api/admin/parametros  → versiona vía set_param()
- HISTORIAL (solo rol admin): GET /api/admin/parametros/{seccion}/{clave}/historial

Fase CCPL: los parámetros se editan sobre la fila GLOBAL (organizacion_id NULL).
Override por organización = función futura.
"""
from fastapi import APIRouter, Depends, HTTPException, Body, Query
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import Member
from app.routers.dashboard import get_current_member
from app.services import parametros_service as PS

router = APIRouter(prefix="/api/admin/parametros", tags=["parametros"])

# Lectura resuelve override→global usando este org; escritura va a la fila global (None).
ORG_ID_LECTURA = 1

# Secciones que existen en la base pero que NINGÚN código lee: se ocultan del panel
# para que nadie edite un valor creyendo que cambia algo. Sus filas no se borran.
# Tanda 37: «refinanciamiento» vuelve a verse, pero SOLO con sus claves nuevas (las filas viejas, copia de
# Fraccionamiento, siguen ocultas e ignoradas).
SECCIONES_OCULTAS = {}
NOTA_REFINANCIAMIENTO = ("El refinanciamiento usa los parámetros de Fraccionamiento, salvo estos. "
                         "La inicial propia vacía = usa la de Fraccionamiento.")


def _t37_validar_refinanciamiento(clave, valor):
    """Tanda 37: valida y normaliza un parámetro de la sección «refinanciamiento». Lanza HTTPException."""
    from app.services.fraccionamiento_refinanciar_service import CLAVES, NIVELES, TIPOS_PLAN, MODOS_MIGRADO
    if clave not in CLAVES:
        raise HTTPException(400, NOTA_REFINANCIAMIENTO + " Edita los demás valores en la sección Fraccionamiento.")
    if clave == "migrado_saldo_incierto":                       # tanda 43
        v = str(valor or "").strip().lower()
        if v not in MODOS_MIGRADO:
            raise HTTPException(400, "Elija: bloquear, advertir o permitir.")
        return v
    if clave == "nivel_aprobacion":
        v = str(valor or "").strip().lower()
        if v not in NIVELES:
            raise HTTPException(400, "Elija: ninguna, previa o por umbral.")
        return v
    if clave == "que_se_puede":
        lst = [x.strip() for x in str(valor or "").split(",") if x.strip()]
        if not lst or any(x not in TIPOS_PLAN for x in lst):
            raise HTTPException(400, "Marque al menos un tipo de plan.")
        return ",".join(t for t in TIPOS_PLAN if t in lst)
    if clave in ("inicial_pct", "inicial_monto_min") and (valor is None or str(valor).strip() == ""):
        return None            # vacío = usa el de Fraccionamiento
    try:
        f = float(valor)
    except (TypeError, ValueError):
        raise HTTPException(400, "Escriba un número entero (sin decimales).")
    if f != int(f) or f < 0:
        raise HTTPException(400, "Escriba un número entero de 0 o más.")
    if clave == "inicial_pct" and f > 100:
        raise HTTPException(400, "El porcentaje va de 0 a 100.")
    if clave == "migrado_cuotas_refuerzo" and f < 1:            # tanda 43
        raise HTTPException(400, "Escriba un número entero de 1 o más.")
    return int(f)


def require_admin(current_member: Member = Depends(get_current_member)) -> Member:
    """Gate de escritura/historial. TEMPORAL durante el desarrollo del módulo:
    incluye 'sote' (soporte/mantenedor) con el mismo acceso que 'admin'.
    Al cerrar el desarrollo, revertir a solo 'admin' (SOTE queda en solo consulta)."""
    if current_member.role not in ("admin", "sote"):
        raise HTTPException(403, "Acceso restringido a administración")
    return current_member


@router.get("")
def listar_secciones(
    member: Member = Depends(get_current_member),
    db: Session = Depends(get_db),
):
    """Catálogo de secciones (para poblar el selector del panel)."""
    return {"secciones": PS.get_secciones(db, solo_activas=True)}


@router.get("/{seccion}")
def leer_seccion(
    seccion: str,
    solo_valores: bool = Query(False),
    member: Member = Depends(get_current_member),   # cualquier autenticado
    db: Session = Depends(get_db),
):
    """Parámetros vigentes de una sección. Reutilizable por el panel y por el front."""
    if solo_valores:
        # {clave: valor} — mismo shape que consumiría un lector JS.
        vals = PS.get_seccion(db, seccion, org_id=ORG_ID_LECTURA)
        if seccion == "fraccionamiento" and isinstance(vals, dict):
            # Tanda 13 (aditivo): umbral de pérdida desde el preset de Condiciones (fuente única),
            # para que las pantallas armen la línea «N cuotas impagas consecutivas: pérdida del plan»
            # junto con perdida_habilitada (si la pérdida está apagada, no se muestra).
            try:
                from app.services.condiciones_service import get_condiciones
                vals = dict(vals)
                vals["perdida_cuotas_consecutivas"] = int(get_condiciones(db, ORG_ID_LECTURA)["perdida_fracc_consecutivas"])
            except Exception:
                pass
        return vals

    secs = {s["seccion"]: s for s in PS.get_secciones(db, solo_activas=False)}
    etiqueta = secs.get(seccion, {}).get("etiqueta", seccion)
    if seccion in SECCIONES_OCULTAS:
        # Los datos siguen en la base; solo no se muestran ni se editan desde el panel.
        return {"seccion": seccion, "etiqueta": etiqueta, "parametros": [],
                "oculta": True, "nota": SECCIONES_OCULTAS[seccion]}
    detalle = PS.get_seccion_detalle(db, seccion, org_id=ORG_ID_LECTURA)
    nota = None
    if seccion == "refinanciamiento":
        from app.services.fraccionamiento_refinanciar_service import CLAVES as _t37_claves
        detalle = [p for p in detalle if p.get("clave") in _t37_claves]
        nota = NOTA_REFINANCIAMIENTO if detalle else (
            "El refinanciamiento usa los parámetros de Fraccionamiento (aún no se cargaron sus parámetros propios).")
    if seccion == "fraccionamiento":
        # Los umbrales de PÉRDIDA se gestionan en el preset de Condiciones (fuente única).
        # Se ocultan aquí para no mostrar valores editables-pero-ignorados por el lector.
        # inicial_minima_bloquea quedó OBSOLETO: la cuota inicial es de monto LIBRE
        # (el % es solo sugerencia, nunca bloquea). Se oculta para que no se toque por caso.
        # Tanda 26: inicial_minima_bloquea VUELVE a verse y a regir (inicial < mínima → se rechaza si = sí).
        _ocultar = {"cuotas_impagas_perdida", "perdida_automatica",
                    # Tanda 9: no hacen nada hoy (interés 0 sin uso; no se pide autorización a
                    # Finanzas). Ocultos de la pantalla; sus filas siguen en la base.
                    "interes_mensual_pct", "requiere_autorizacion",
                    # Tanda 10: ningún código los lee. Ocultos; sus filas siguen en la base.
                    "documentar_acuerdo", "habilidad_temporal"}
        detalle = [p for p in detalle if p.get("clave") not in _ocultar]
        nota = ("Lo que se aplica y se muestra al fraccionar sale de estos parámetros. "
                "«Bloquear si inicial < mínimo» = Sí: la inicial menor a la mínima se rechaza. "
                "Los umbrales de pérdida se configuran en «Condiciones y Exoneraciones».")
    return {
        "seccion": seccion,
        "etiqueta": etiqueta,
        "parametros": detalle,
        "nota": nota,
    }


@router.post("")
def guardar_parametro(
    payload: dict = Body(...),
    member: Member = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Versiona un parámetro (cierra la fila vigente, inserta la nueva origen='admin').

    Validaciones las hace set_param: editable, rango (min/max) y existencia de fila
    vigente → ValueError → HTTP 400. created_by = member.user_id (la persona real).
    """
    seccion = (payload.get("seccion") or "").strip()
    clave = (payload.get("clave") or "").strip()
    motivo = (payload.get("motivo") or "").strip() or None
    valor = payload.get("valor")

    if not seccion or not clave:
        raise HTTPException(400, "Faltan 'seccion' o 'clave'")
    if seccion in SECCIONES_OCULTAS:
        raise HTTPException(400, SECCIONES_OCULTAS[seccion] + " Edita esos valores en la sección Fraccionamiento.")

    if seccion == "refinanciamiento":
        valor = _t37_validar_refinanciamiento(clave, valor)

    # Tanda 26 (Duilio, 29-nov): LIBERTAD TOTAL del Administrador. El código no impone pisos: solo exige
    # número ENTERO POSITIVO (desde 1). La inicial mínima en soles admite además 0 = sin piso en soles.
    if seccion in ("fraccionamiento", "refinanciamiento") and clave in (
            "monto_minimo", "cuota_minima", "max_cuotas", "cuota_inicial_monto_min"):
        try:
            _f = float(valor)
        except (TypeError, ValueError):
            raise HTTPException(400, "Escriba un número entero (sin decimales).")
        _piso = 0 if clave == "cuota_inicial_monto_min" else 1
        if _f != int(_f) or _f < _piso:
            raise HTTPException(400, "Escriba un número entero %s." % ("de 0 o más (0 = sin piso en soles)" if _piso == 0
                                                                       else "positivo (desde 1)"))
        valor = int(_f)

    # Tanda 27: Acuerdo 007 — vigencia en fecha AAAA-MM-DD; tope de multas = año entero.
    if seccion == "acuerdo_007":
        from datetime import date as _t27_date
        if clave in ("vigencia_desde", "vigencia_hasta"):
            try:
                valor = _t27_date.fromisoformat(str(valor).strip()[:10]).isoformat()
            except Exception:
                raise HTTPException(400, "Escriba la fecha como AAAA-MM-DD (por ejemplo 2027-12-31).")
        elif clave == "tope_multas_anio":
            try:
                _a = float(valor)
            except (TypeError, ValueError):
                raise HTTPException(400, "Escriba un año (por ejemplo 2019).")
            if _a != int(_a) or not (1900 <= _a <= 2100):
                raise HTTPException(400, "Escriba un año entero (por ejemplo 2019).")
            valor = int(_a)

    # Tanda 32: Vitalicio — criterio de la lista, años, aportaciones y cotización. «Condonar deuda posterior» no se
    # puede poner en Sí (sin lógica de condonación). La declaración sigue siendo manual.
    if seccion == "vitalicio":
        from app.services.vitalicio_service import validar_parametro as _t32_validar
        try:
            valor = _t32_validar(clave, valor)
        except ValueError as e:
            raise HTTPException(400, str(e))

    # Conciliación de deuda: firmas 1/2/3 y roles válidos (nunca sote), coherentes entre sí.
    if seccion == "conciliacion":
        from app.services.conciliacion_deuda_service import validar_parametro
        try:
            valor = validar_parametro(db, clave, valor, org_id=ORG_ID_LECTURA)
        except ValueError as e:
            raise HTTPException(400, str(e))

    try:
        nuevo_id = PS.set_param(
            db, seccion, clave, valor,
            org_id=None,                 # fila global (Fase CCPL)
            usuario_id=member.user_id,   # la persona real
            motivo=motivo,
        )
    except ValueError as e:
        raise HTTPException(400, str(e))

    # perdida_automatica: editable, pero el ejecutor aún no existe (aviso, no bloqueo).
    advertencia = None
    if seccion == "fraccionamiento" and clave == "perdida_automatica" and bool(valor):
        advertencia = (
            "Pérdida automática ACTIVADA, pero el ejecutor de pérdida automática aún "
            "no existe: no tendrá efecto hasta construirlo (hoy la pérdida es manual)."
        )

    return {"ok": True, "nuevo_id": nuevo_id, "valor": valor, "advertencia": advertencia}


@router.get("/{seccion}/{clave}/historial")
def historial_parametro(
    seccion: str,
    clave: str,
    member: Member = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Todas las versiones de un parámetro (auditoría: quién cambió qué y cuándo)."""
    versiones = PS.historial(db, seccion, clave, org_id=None)
    out = []
    for v in versiones:
        out.append({
            "valor": v["valor"],
            "vigencia_desde": v["vigencia_desde"].isoformat() if v["vigencia_desde"] else None,
            "vigencia_hasta": v["vigencia_hasta"].isoformat() if v["vigencia_hasta"] else None,
            "origen": v["origen"],
            "motivo": v["motivo"],
            # nombre si resuelve; user_id CRUDO si el join falla; None solo si created_by NULL.
            "cambio": PS.nombre_usuario(db, v["created_by"]),
            "created_at": v["created_at"].isoformat() if v["created_at"] else None,
        })
    return {"seccion": seccion, "clave": clave, "versiones": out}
