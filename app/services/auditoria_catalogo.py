"""
Tanda 46 — Auditoría con antes y después de los cambios del Catálogo (/admin/catalogo) y de los productos de la
tienda del editor de la web (/admin/cms). Escribe en la tabla existente audit_log_finanzas (sin SQL nuevo).

Reglas:
  · El registro se agrega en la MISMA transacción que el cambio (antes del commit del router).
  · Va dentro de un SAVEPOINT: si la auditoría falla, el cambio se guarda igual y el error queda en el log
    (no se le niega al Administrador un cambio de precio por un fallo de la bitácora).
  · Si una edición no cambia nada, no se registra.
  · No cambia permisos ni comportamiento de los endpoints.
"""
import logging
from datetime import datetime, timezone, timedelta
from decimal import Decimal

logger = logging.getLogger(__name__)
TZ_LIMA = timezone(timedelta(hours=-5))

# Campos de conceptos_cobro que se fotografían (los que no existan en el modelo se omiten).
CAMPOS = (
    "codigo", "nombre", "nombre_corto", "descripcion", "categoria", "periodicidad",
    "monto_base", "monto_minimo", "monto_maximo", "monto_colegiado", "monto_publico", "monto_administrativo",
    "permite_monto_libre", "afecto_igv", "tipo_afectacion_igv", "genera_comprobante", "tipo_comprobante_default",
    "requiere_colegiado", "aplica_a_publico", "genera_deuda", "requiere_aprobacion", "es_cuota_mensual",
    "dia_vencimiento", "meses_aplicables", "maneja_stock", "stock_actual", "stock_minimo", "imagen_url",
    "activo", "orden",
)


def _valor(v):
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, float):
        return round(v, 2)
    return v


def foto(c) -> dict:
    """Valores actuales del concepto (para comparar antes/después)."""
    out = {}
    for k in CAMPOS:
        if hasattr(type(c), k) or hasattr(c, k):
            try:
                out[k] = _valor(getattr(c, k))
            except Exception:
                pass
    return out


def diferencias(antes: dict, despues: dict) -> dict:
    """{campo: {antes, despues}} solo de los campos que cambiaron."""
    cambios = {}
    for k in despues:
        a, d = antes.get(k), despues.get(k)
        if isinstance(a, (int, float)) and isinstance(d, (int, float)) and not isinstance(a, bool) \
                and not isinstance(d, bool):
            if abs(float(a) - float(d)) < 0.005:
                continue
        elif a == d:
            continue
        cambios[k] = {"antes": a, "despues": d}
    return cambios


def _actor(member):
    actor_id = getattr(member, "user_id", None) or getattr(member, "id", None)
    nombre = None
    user = getattr(member, "user", None)
    if user is not None:
        nombre = getattr(user, "name", None) or getattr(user, "public_id", None)
    return actor_id, nombre or (str(actor_id) if actor_id is not None else "desconocido"), \
        getattr(member, "role", None) or "desconocido"


def registrar(db, *, accion: str, concepto, member, origen: str, cambios: dict = None, foto_antes: dict = None,
              request=None) -> bool:
    """Agrega el registro de Auditoría (no hace commit). Devuelve True si quedó registrado.

    origen: 'catalogo' | 'editor_web'.  Hace flush del cambio ANTES del savepoint: un error del cambio en sí
    (p. ej. un dato inválido) sigue saliendo como antes; solo los errores de la auditoría se absorben."""
    db.flush()
    try:
        from app.models_audit_finanzas import AuditLogFinanzas
        actor_id, actor_nombre, actor_rol = _actor(member)
        ip = ua = None
        if request is not None:
            try:
                ip = (request.headers.get("CF-Connecting-IP")
                      or (request.headers.get("X-Forwarded-For") or "").split(",")[0].strip()
                      or (request.client.host if request.client else None))
                ua = (request.headers.get("user-agent") or "")[:500] or None
            except Exception:
                pass
        detalle = {
            "codigo": getattr(concepto, "codigo", None),
            "nombre": getattr(concepto, "nombre", None),
            "categoria": getattr(concepto, "categoria", None),
            "origen": origen,
            "cambios": cambios or {},
        }
        if foto_antes is not None:
            detalle["foto_antes"] = foto_antes
        monto = getattr(concepto, "monto_base", None)
        with db.begin_nested():
            db.add(AuditLogFinanzas(
                organization_id=getattr(concepto, "organization_id", None), accion=accion,
                actor_id=actor_id, actor_nombre=actor_nombre, actor_rol=actor_rol,
                ip_address=ip, user_agent=ua,
                entidad_tipo="conceptos_cobro", entidad_id=getattr(concepto, "id", None),
                monto=float(monto) if monto is not None else None,
                detalle=detalle, created_at=datetime.now(TZ_LIMA)))
        return True
    except Exception as e:
        logger.error("[auditoría catálogo] no se pudo registrar %s del concepto %s: %s",
                     accion, getattr(concepto, "codigo", "?"), e)
        return False
