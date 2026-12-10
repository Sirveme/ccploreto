"""
Endpoints para el Generador de Deudas
Agregar en app/routers/finanzas.py (o crear app/routers/api_generador.py)

Prefix: /api/finanzas
"""

from fastapi import APIRouter, Depends, Request, BackgroundTasks
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session
from datetime import date
from typing import Optional


from app.database import get_db
from app.routers.security import get_current_member

router = APIRouter(prefix="/api/finanzas", tags=["Generador Deudas"])

# ── Importar en el router de finanzas existente ──────────────
# from app.services.generador_deudas import (
#     generar_cuotas_ordinarias,
#     generar_cuotas_fraccionamiento,
#     resumen_fraccionamientos,
# )


# ── ENDPOINT: Resumen fraccionamientos (para Caja y Dashboard) ─
@router.get("/fraccionamientos/resumen")
async def resumen_fracc(
    db: Session = Depends(get_db),
    member = Depends(get_current_member),
):
    """Panel de control de fraccionamientos activos."""
    from app.services.generador_deudas import resumen_fraccionamientos
    data = resumen_fraccionamientos(db, member.organization_id)
    return JSONResponse(data)


# ── ENDPOINT: Generar deudas cuotas ordinarias ────────────────
@router.post("/generador/cuotas-ordinarias")
async def generar_ord(
    request: Request,
    db:      Session = Depends(get_db),
    member           = Depends(get_current_member),
):
    """
    Genera deudas de cuota ordinaria para el mes indicado.
    Body JSON: { "anio": 2026, "mes": 3, "motivo_no_ejecucion": null }
    """
    ROLES_PERMITIDOS = ("decano", "admin", "cajero", "tesorero", "sote", "superadmin")
    if member.role not in ROLES_PERMITIDOS:
        return JSONResponse({"error": "Sin permiso"}, status_code=403)

    data = await request.json()

    motivo_no = data.get("motivo_no_ejecucion", "").strip()
    if motivo_no:
        # Registrar que se decidió NO generar, con motivo
        return JSONResponse({
            "ok":     True,
            "accion": "no_ejecutado",
            "motivo": motivo_no,
            "mensaje": f"Generación omitida: {motivo_no}",
        })

    # Tanda 52 (E2): mes y año libres, con las reglas de generar_ordinarias_t52 (al final de este archivo).
    return JSONResponse(generar_ordinarias_t52(db, member, data.get("anio"), data.get("mes")))


# ── ENDPOINT: Generar deudas cuotas fraccionamiento ───────────
@router.post("/generador/cuotas-fraccionamiento")
async def generar_fracc(
    request: Request,
    db:      Session = Depends(get_db),
    member           = Depends(get_current_member),
):
    """
    Revisa fraccionamientos activos y genera deudas por cuotas vencidas.
    Body JSON: { "motivo_no_ejecucion": null }
    """
    ROLES_PERMITIDOS = ("decano", "admin", "cajero", "tesorero", "sote", "superadmin")
    if member.role not in ROLES_PERMITIDOS:
        return JSONResponse({"error": "Sin permiso"}, status_code=403)

    from app.services.generador_deudas import generar_cuotas_fraccionamiento
    data = await request.json()

    motivo_no = data.get("motivo_no_ejecucion", "").strip()
    if motivo_no:
        return JSONResponse({
            "ok":     True,
            "accion": "no_ejecutado",
            "motivo": motivo_no,
            "mensaje": f"Generación omitida: {motivo_no}",
        })

    resultado = generar_cuotas_fraccionamiento(
        db              = db,
        organization_id = member.organization_id,
        created_by      = member.user_id,
    )
    return JSONResponse({"ok": True, **resultado})


# ── ENDPOINT: Rollback de un lote ─────────────────────────────
@router.post("/generador/rollback")
async def rollback_lote(
    request:          Request,
    background_tasks: BackgroundTasks,
    db:               Session = Depends(get_db),
    member                    = Depends(get_current_member),
):
    """
    Revierte un lote de deudas generadas automáticamente.
    Solo borra deudas con status='pending' — no toca las que ya tienen pagos.
    Body JSON: { "lote_id": "GEN-ORD-202601-123456", "motivo": "..." }
    """
    ROLES_PERMITIDOS = ("decano", "admin", "cajero", "tesorero", "sote", "superadmin")
    if member.role not in ROLES_PERMITIDOS:
        return JSONResponse({"error": "Sin permiso"}, status_code=403)

    from app.models_debt_management import Debt
    data    = await request.json()
    lote_id = data.get("lote_id", "").strip()
    motivo  = data.get("motivo", "").strip()

    if not lote_id:
        return JSONResponse({"error": "lote_id requerido"}, status_code=400)
    if not lote_id.startswith("GEN-"):
        return JSONResponse(
            {"error": "Solo se puede revertir lotes generados automáticamente"},
            status_code=400,
        )

    # Contar antes de borrar
    total = db.query(Debt).filter(
        Debt.lote_migracion == lote_id,
    ).count()

    con_pagos = db.query(Debt).filter(
        Debt.lote_migracion == lote_id,
        Debt.status.in_(["partial", "paid"]),
    ).count()

    pendientes = db.query(Debt).filter(
        Debt.lote_migracion == lote_id,
        Debt.status         == "pending",
    ).count()

    if total == 0:
        return JSONResponse({"error": f"Lote '{lote_id}' no encontrado"}, status_code=404)

    # Borrar solo las pendientes
    db.query(Debt).filter(
        Debt.lote_migracion == lote_id,
        Debt.status         == "pending",
    ).delete(synchronize_session=False)

    db.commit()

    import logging
    logging.getLogger(__name__).info(
        f"[Rollback] lote={lote_id} borradas={pendientes} "
        f"preservadas={con_pagos} motivo={motivo} user={member.id}"
    )

    # Re-sincronizar condiciones en background
    background_tasks.add_task(_sincronizar_condiciones, member.organization_id)

    return JSONResponse({
        "ok":             True,
        "lote_id":        lote_id,
        "borradas":       pendientes,
        "preservadas":    con_pagos,
        "sincronizacion": "en_progreso",
        "mensaje":        f"Se revirtieron {pendientes} deuda(s). "
                          f"{con_pagos} preservada(s) por tener pagos asociados.",
    })


# =======================================================
# mostrar el resumen de condiciones en el panel Generador
# =======================================================

# ═══════════════════════════════════════════════════════════════
# PATCH 3: En app/routers/api_generador.py
# Endpoint resumen-padron — mostrar candidatos_retiro como alerta
# REEMPLAZAR el endpoint completo:
# ═══════════════════════════════════════════════════════════════
 
@router.get("/generador/resumen-padron")
async def resumen_padron(
    db:     Session = Depends(get_db),
    member          = Depends(get_current_member),
):
    """Resumen de colegiados por condición para el panel Generador."""
    from app.models import Colegiado
    from sqlalchemy import func
 
    rows = db.query(
        func.lower(Colegiado.condicion).label('condicion'),
        func.count(Colegiado.id).label('total')
    ).filter(
        Colegiado.organization_id == member.organization_id
    ).group_by(func.lower(Colegiado.condicion)).all()
 
    padron = [{"condicion": r.condicion, "total": r.total} for r in rows]
 
    # Contar candidatos a retiro específicamente para la alerta
    candidatos_retiro = next(
        (r["total"] for r in padron if r["condicion"] == "candidato_retiro"), 0
    )
 
    return JSONResponse({
        "padron":            padron,
        "candidatos_retiro": candidatos_retiro,
        "alerta_retiro":     candidatos_retiro > 0,
    })



# =========================================================================
# GENERADOR DE CUOTAS ORDINARIAS: EVALUA Y ACTUALIZA CONDICION DE HABILIDAD
# =========================================================================

# ── ENDPOINT: Generar deudas cuotas ordinarias ────────────────
@router.post("/generador/cuotas-ordinarias")
async def generar_ord(
    request:          Request,
    background_tasks: BackgroundTasks,
    db:               Session = Depends(get_db),
    member                    = Depends(get_current_member),
):
    ROLES_PERMITIDOS = ("decano", "admin", "cajero", "tesorero", "sote", "superadmin")
    if member.role not in ROLES_PERMITIDOS:
        return JSONResponse({"error": "Sin permiso"}, status_code=403)

    from app.services.generador_deudas import generar_cuotas_ordinarias
    data = await request.json()

    motivo_no = data.get("motivo_no_ejecucion", "").strip()
    if motivo_no:
        return JSONResponse({
            "ok": True, "accion": "no_ejecutado",
            "motivo": motivo_no,
            "mensaje": f"Generación omitida: {motivo_no}",
        })

    resultado = generar_ordinarias_t52(db, member, data.get("anio"), data.get("mes"))   # tanda 52
    if not resultado.get("ok"):
        return JSONResponse(resultado)

    # Sincronizar condiciones en background
    background_tasks.add_task(_sincronizar_condiciones, member.organization_id)

    return JSONResponse({**resultado, "sincronizacion": "en_progreso"})


def _hoy_lima():
    """Fecha de hoy en Lima (el servidor corre en UTC)."""
    from datetime import datetime
    from zoneinfo import ZoneInfo
    return datetime.now(ZoneInfo("America/Lima")).date()


def retiro_sincronizacion_habilitada(db, organization_id: int) -> bool:
    """Interruptor «Parámetros › Retiro › Marcar candidatos a retiro al generar cuotas».

    Por defecto NO (sin la fila en parametros_sistema, o ante cualquier error): el
    generador no marca ni desmarca candidatos a retiro. Se enciende solo cuando
    Limber dé su visto bueno al listado.
    """
    try:
        from app.services.parametros_service import get_param
        v = get_param(db, "retiro", "sincronizacion_habilitada",
                      org_id=organization_id, default=False)
        return v is True or str(v).strip().lower() in ("true", "1", "si", "sí", "yes")
    except Exception:
        return False


def evaluar_candidato_retiro(db, col, org_dict: dict, hoy=None) -> dict:
    """¿El colegiado es candidato a retiro? (tanda 29; solo lee, no escribe).

    Tres criterios:
      1. Umbral desde Condiciones: get_config_habilidad → cuotas_para_retiro
         (preset activo, «retiro_auto_meses»; 24 por defecto).
      2. Solo cuotas ORDINARIAS pendientes/parciales, VIGENTES o EN COBRANZA
         (no condonadas, anuladas, fraccionadas ni reemplazadas) y YA VENCIDAS:
         due_date antes de hoy (hora de Lima). Las históricas importadas no tienen
         due_date: cuentan como vencidas si su periodo empieza antes del mes actual
         (o no tiene periodo). Se cuenta por registro de deuda, como el motor.
      3. debe_retirar del motor de habilidad (evaluar_habilidad).
    Y no es candidato quien tiene plan de fraccionamiento activo (tabla de planes o
    marca del colegiado), ni quien tiene «hábil hasta» vigente (hoy o después).
    """
    from datetime import datetime, time
    from zoneinfo import ZoneInfo
    from sqlalchemy import and_, func, or_, text
    from app.models_debt_management import Debt
    from app.routers.pagos_publicos import calcular_deuda_total
    from app.services.evaluar_habilidad import evaluar_habilidad

    hoy = hoy or _hoy_lima()
    inicio_hoy = datetime.combine(hoy, time(0, 0), tzinfo=ZoneInfo("America/Lima"))
    mes_actual = hoy.strftime("%Y-%m")

    vencidas = db.query(Debt).filter(
        Debt.colegiado_id == col.id,
        Debt.debt_type == 'cuota_ordinaria',
        Debt.status.in_(['pending', 'partial']),
        Debt.estado_gestion.in_(['vigente', 'en_cobranza']),
        Debt.balance > 0,
        or_(
            Debt.due_date < inicio_hoy,
            and_(Debt.due_date.is_(None),
                 or_(Debt.periodo.is_(None), func.substr(Debt.periodo, 1, 7) < mes_actual)),
        ),
    ).count()

    plan_activo = db.execute(
        text("SELECT 1 FROM fraccionamientos WHERE colegiado_id = :c AND estado IN ('activo', 'vigente') LIMIT 1"),
        {"c": col.id},
    ).first() is not None

    deuda_info = dict(calcular_deuda_total(db, col.id) or {})
    res = evaluar_habilidad(deuda_info, org_dict, col, db=db)
    umbral = res.umbral_retiro

    hv = getattr(col, "habilidad_vence", None)
    hv_fecha = hv.date() if hasattr(hv, "date") else hv
    habil_vigente = hv_fecha is not None and hv_fecha >= hoy

    if res.tiene_fracc or plan_activo:
        excluido = "plan de fraccionamiento activo"
    elif habil_vigente:
        excluido = f"hábil hasta {hv_fecha.isoformat()}"
    else:
        excluido = None

    es_candidato = bool(res.debe_retirar) and vencidas >= umbral and excluido is None
    return {
        "es_candidato":     es_candidato,
        "vencidas":         vencidas,               # ordinarias vencidas y vigentes
        "pendientes_motor": res.cuotas_vencidas,    # lo que cuenta el motor (sin mirar fecha)
        "umbral":           umbral,
        "excluido":         excluido,
    }


def _sincronizar_condiciones(organization_id: int):
    """
    Tarea background: evalúa y actualiza condición de todos los colegiados.
    - Candidatos a retiro (tanda 29): SOLO si el parámetro «retiro ›
      sincronizacion_habilitada» = Sí (por defecto No). Regla en
      evaluar_candidato_retiro: umbral desde Condiciones, solo ordinarias vencidas
      y vigentes, debe_retirar del motor; nunca con plan activo ni hábil vigente.
    - Sincroniza hábil/inhábil para el resto (igual que antes).
    """
    print(f"[Sincronizar] INICIANDO org={organization_id}")
    from app.database import SessionLocal
    from app.services.evaluar_habilidad import sincronizar_condicion
    from app.models import Colegiado, Organization
    import logging
    logger = logging.getLogger(__name__)

    db = SessionLocal()
    try:
        org = db.query(Organization).filter(Organization.id == organization_id).first()
        org_dict = {"id": org.id, "config": {}} if org else {}
        retiro_on = retiro_sincronizacion_habilitada(db, organization_id)
        hoy = _hoy_lima()
        if not retiro_on:
            logger.info(f"[Sincronizar] org={organization_id}: candidatos a retiro APAGADO por parámetro")

        # Excluir condiciones permanentes — candidato_retiro se re-evalúa siempre
        colegiados = db.query(Colegiado).filter(
            Colegiado.organization_id == organization_id,
            Colegiado.condicion.notin_({'fallecido', 'retirado', 'vitalicio', 'baja', 'suspendido'}),
        ).all()

        cambios          = 0
        candidatos       = 0
        rehabilitados    = 0

        for col in colegiados:
            if retiro_on:
                # ── Detectar candidatos a retiro ──────────────────
                ev = evaluar_candidato_retiro(db, col, org_dict, hoy)
                if ev["es_candidato"]:
                    if col.condicion != 'candidato_retiro':
                        col.condicion          = 'candidato_retiro'
                        col.motivo_inhabilidad = (
                            f'{ev["vencidas"]} cuotas ordinarias vencidas — candidato a retiro '
                            f'(umbral {ev["umbral"]})'
                        )
                        cambios   += 1
                        candidatos += 1
                    continue  # No evaluar más condiciones para este colegiado

                # ── Si era candidato y ya no lo es → re-evaluar ──
                if col.condicion == 'candidato_retiro':
                    col.condicion          = 'inhabil'
                    col.motivo_inhabilidad = (
                        f'Reclasificado desde candidato_retiro ({ev["vencidas"]} cuotas vencidas'
                        + (f'; {ev["excluido"]}' if ev["excluido"] else '') + ')'
                    )
                    cambios += 1
            elif col.condicion == 'candidato_retiro':
                continue  # Interruptor apagado: no se toca a quien ya está marcado

            # ── Sincronizar hábil/inhábil normal ─────────────
            if sincronizar_condicion(db, col, org_dict):
                cambios += 1
                if col.condicion == 'habil':
                    rehabilitados += 1

        db.commit()
        logger.info(
            f"[Sincronizar] org={organization_id} → "
            f"{cambios} cambios | {candidatos} candidatos retiro | {rehabilitados} rehabilitados"
        )
        print(
            f"[Sincronizar] COMPLETADO org={organization_id} → "
            f"{cambios} cambios | {candidatos} candidatos retiro | {rehabilitados} rehabilitados"
        )

    except Exception as e:
        logger.error(f"[Sincronizar] Error: {e}")
        print(f"[Sincronizar] ERROR: {e}")
        db.rollback()
    finally:
        db.close()



# ══════════════════════════════════════════════════════════════
# AGREGAR en app/routers/api_generador.py
# ══════════════════════════════════════════════════════════════

@router.get("/generador/estado-mes")
async def estado_mes(
    anio:   int = date.today().year,
    mes:    int = date.today().month,
    db:     Session = Depends(get_db),
    member          = Depends(get_current_member),
):
    """
    Consulta el estado de generación de un mes específico.
    Retorna lotes existentes, cantidad de deudas y si es reversible.
    """
    from app.models_debt_management import Debt
    from sqlalchemy import func

    periodo = f"{anio}-{mes:02d}"

    lotes = db.query(
        Debt.lote_migracion,
        func.count(Debt.id).label('total'),
        func.count(Debt.id).filter(Debt.status == 'pending').label('pendientes'),
        func.count(Debt.id).filter(Debt.status.in_(['partial','paid'])).label('con_pagos'),
        func.min(Debt.created_at).label('fecha'),
    ).filter(
        Debt.organization_id == member.organization_id,
        Debt.periodo         == periodo,
        Debt.debt_type       == 'cuota_ordinaria',
        Debt.lote_migracion.like('GEN-ORD-%'),
    ).group_by(Debt.lote_migracion).order_by(func.min(Debt.created_at).desc()).all()

    # Tanda 52 (E2): lo que la pantalla debe decir ANTES de generar (bloqueo por la regla, año lejano, ya existentes).
    extra = revisar_periodo_t52(db, anio, mes)
    extra.pop("anio", None), extra.pop("mes", None)
    extra["existentes"] = _cuotas_existentes_t52(db, member.organization_id, periodo)

    if not lotes:
        return JSONResponse({
            "periodo":   periodo,
            "generado":  False,
            "lotes":     [],
            **extra,
        })

    lotes_data = [{
        "lote_id":    r.lote_migracion,
        "total":      r.total,
        "pendientes": r.pendientes,
        "con_pagos":  r.con_pagos,
        "reversible": r.pendientes > 0,
        "fecha":      r.fecha.strftime("%d/%m/%Y %H:%M") if r.fecha else None,
    } for r in lotes]

    return JSONResponse({
        "periodo":  periodo,
        "generado": True,
        "lotes":    lotes_data,
        **extra,
    })


# ══════════════════════════════════════════════════════════════════════════════════════════════════
# Tanda 52 (E2 «Pagar lo que sea»): Generador con mes y año libres
#   · Años posteriores al actual: solo con la regla de habilidad por vencimiento ENCENDIDA (Parámetros › Habilidad).
#     Apagada → no se genera y se explica por qué (respuesta normal con «bloqueado», no un error).
#   · Año lejano (más allá del siguiente): aviso, no bloqueo.
#   · Un mes que ya existe no se duplica: el servicio omite a quien ya tiene la cuota con el concepto CUOT-ORD; además
#     se quitan del lote, en el acto, las cuotas creadas a quien ya tenía ese mes con OTRO concepto (importadas del
#     Excel) o el año registrado como cuota anual (la base no tiene la restricción única de deudas).
#   · Auditoría: «generador_cuotas_ordinarias» (y «generador_bloqueado» si no se pudo).
# ══════════════════════════════════════════════════════════════════════════════════════════════════
GEN_ANIO_MIN = 2015
GEN_ANIOS_MAX_ADELANTE = 10
GEN_ANIOS_LEJANO = 1


def revisar_periodo_t52(db, anio, mes, hoy=None) -> dict:
    """{ok, anio, mes, bloqueado, mensaje, aviso, regla_vencimiento}. Sin efectos."""
    hoy = hoy or _hoy_lima()
    out = {"ok": True, "bloqueado": False, "mensaje": None, "aviso": None, "regla_vencimiento": None,
           "anio": None, "mes": None, "anio_actual": hoy.year}
    try:
        anio = int(anio if anio not in (None, "") else hoy.year)
        mes = int(mes if mes not in (None, "") else hoy.month)
    except (TypeError, ValueError):
        return {**out, "ok": False, "bloqueado": True, "mensaje": "Elija el mes y el año."}
    out["anio"], out["mes"] = anio, mes
    if not 1 <= mes <= 12:
        return {**out, "ok": False, "bloqueado": True, "mensaje": "El mes debe estar entre 1 y 12."}
    if anio < GEN_ANIO_MIN or anio > hoy.year + GEN_ANIOS_MAX_ADELANTE:
        return {**out, "ok": False, "bloqueado": True,
                "mensaje": "Elija un año entre %d y %d." % (GEN_ANIO_MIN, hoy.year + GEN_ANIOS_MAX_ADELANTE)}
    try:
        from app.services.evaluar_habilidad import regla_vencimiento_activa
        out["regla_vencimiento"] = bool(regla_vencimiento_activa(db))
    except Exception:
        out["regla_vencimiento"] = False
    if anio > hoy.year and not out["regla_vencimiento"]:
        return {**out, "ok": False, "bloqueado": True, "mensaje": (
            "Las cuotas de %d todavía no se pueden generar para todo el padrón: primero debe encenderse la regla de "
            "habilidad por vencimiento (Parámetros › Habilidad). Con la regla apagada, las cuotas de %d contarían "
            "como deuda desde hoy y dejarían inhábiles a colegiados que están al día. Mientras tanto, Caja puede "
            "cobrar meses de %d a quien quiera adelantar.") % (anio, anio, anio)}
    if anio > hoy.year + GEN_ANIOS_LEJANO:
        out["aviso"] = ("%d está a %d años: revise que el año sea el correcto. Las cuotas quedan pendientes para "
                        "todo el padrón hasta que se paguen." % (anio, anio - hoy.year))
    return out


def _cuotas_existentes_t52(db, organization_id: int, periodo: str) -> int:
    """Cuotas ordinarias de ese mes que ya existen (cualquier origen: Generador, Pronto Pago, Caja, Excel)."""
    from sqlalchemy import text
    return int(db.execute(text("""
        SELECT count(*) FROM debts WHERE organization_id = :o AND debt_type = 'cuota_ordinaria' AND periodo = :p
          AND COALESCE(status, '') NOT IN ('annulled', 'cancelled') AND COALESCE(estado_gestion, '') <> 'anulada'
    """), {"o": organization_id, "p": periodo}).scalar() or 0)


def _en_riesgo_duplicado_t52(db, organization_id: int, anio: int, mes: int) -> list:
    """Colegiados que ya tienen ese mes con OTRO concepto (o sin concepto), o el año como cuota anual: el servicio no
    los ve (solo mira el concepto CUOT-ORD) y les crearía la cuota otra vez."""
    from sqlalchemy import text
    return [r[0] for r in db.execute(text("""
        SELECT DISTINCT d.colegiado_id FROM debts d
        WHERE d.organization_id = :o AND d.debt_type = 'cuota_ordinaria'
          AND COALESCE(d.status, '') NOT IN ('annulled', 'cancelled') AND COALESCE(d.estado_gestion, '') <> 'anulada'
          AND ((d.periodo = :p AND d.concepto_cobro_id IS DISTINCT FROM
                  (SELECT id FROM conceptos_cobro WHERE organization_id = :o AND codigo = 'CUOT-ORD' AND activo LIMIT 1))
               OR (d.periodo = :a AND COALESCE(d.amount, 0) > 0))
    """), {"o": organization_id, "p": "%d-%02d" % (anio, mes), "a": str(anio)}).fetchall()]


def _quitar_duplicados_t52(db, organization_id: int, lote_id: str, colegiado_ids: list) -> list:
    """Borra del lote recién generado las cuotas (pendientes y sin pagos) de quienes ya tenían ese mes."""
    from sqlalchemy import text
    if not lote_id or not colegiado_ids:
        return []
    filas = db.execute(text("""
        DELETE FROM debts d WHERE d.lote_migracion = :l AND d.status = 'pending' AND d.colegiado_id = ANY(:c)
          AND NOT EXISTS (SELECT 1 FROM payment_debts pd WHERE pd.debt_id = d.id)
        RETURNING d.id, d.colegiado_id
    """), {"l": lote_id, "c": list(colegiado_ids)}).fetchall()
    return [{"deuda_id": r[0], "colegiado_id": r[1]} for r in filas]


def _auditar_generador_t52(db, member, accion: str, detalle: dict, monto=None):
    """audit_log_finanzas (pestaña Auditoría). Nunca lanza."""
    try:
        import json as _json
        from datetime import datetime as _dt, timezone as _tz
        from app.models_audit_finanzas import AuditLogFinanzas
        nombre = None
        try:
            from sqlalchemy import text
            nombre = db.execute(text("SELECT name FROM users WHERE id = :u"), {"u": member.user_id}).scalar()
        except Exception:
            pass
        db.add(AuditLogFinanzas(
            organization_id=member.organization_id, accion=accion, actor_id=member.user_id, actor_nombre=nombre,
            actor_rol=getattr(member, "role", None), entidad_tipo="organizacion", entidad_id=member.organization_id,
            monto=monto, detalle=_json.loads(_json.dumps(detalle or {}, default=str)), created_at=_dt.now(_tz.utc)))
        db.commit()
    except Exception as e:
        import logging
        logging.getLogger(__name__).error("[Generador] no se pudo registrar la auditoría %s: %s", accion, e)
        try:
            db.rollback()
        except Exception:
            pass


def generar_ordinarias_t52(db, member, anio, mes) -> dict:
    """Generación de cuotas ordinarias con las reglas de la tanda 52. Devuelve el dict para la pantalla."""
    from app.services.generador_deudas import generar_cuotas_ordinarias
    rev = revisar_periodo_t52(db, anio, mes)
    if not rev["ok"]:
        _auditar_generador_t52(db, member, "generador_bloqueado", {
            "anio": rev.get("anio") if rev.get("anio") is not None else anio,
            "mes": rev.get("mes") if rev.get("mes") is not None else mes,
            "motivo": rev["mensaje"], "regla_vencimiento": rev.get("regla_vencimiento")})
        return {"ok": False, "accion": "bloqueado", "bloqueado": True, "mensaje": rev["mensaje"], "error": None}
    anio, mes = rev["anio"], rev["mes"]
    periodo = "%d-%02d" % (anio, mes)
    existentes_antes = _cuotas_existentes_t52(db, member.organization_id, periodo)
    riesgo = _en_riesgo_duplicado_t52(db, member.organization_id, anio, mes)

    resultado = generar_cuotas_ordinarias(
        db=db, organization_id=member.organization_id,
        anio=anio, mes=mes, created_by=member.user_id,
    )
    if resultado.get("error"):
        _auditar_generador_t52(db, member, "generador_bloqueado", {"anio": anio, "mes": mes,
                                                                   "motivo": resultado["error"]})
        return {"ok": False, **resultado}

    quitadas = []
    if riesgo and resultado.get("lote_id"):
        try:
            quitadas = _quitar_duplicados_t52(db, member.organization_id, resultado["lote_id"], riesgo)
            if quitadas:
                # quien tenía esa cuota repetida vuelve a evaluarse sin ella
                from app.models import Colegiado
                from app.services.evaluar_habilidad import sincronizar_condicion
                org_dict = {"id": member.organization_id, "config": {}}
                for cid in {q["colegiado_id"] for q in quitadas}:
                    col = db.query(Colegiado).filter(Colegiado.id == cid).first()
                    if col is not None:
                        sincronizar_condicion(db, col, org_dict, origen="generador.duplicados")
            db.commit()
        except Exception as e:
            db.rollback()
            import logging
            logging.getLogger(__name__).error("[Generador] no se pudieron quitar duplicados del lote %s: %s",
                                              resultado.get("lote_id"), e)
        resultado["generadas"] = max(0, int(resultado.get("generadas") or 0) - len(quitadas))
        resultado["omitidas"] = int(resultado.get("omitidas") or 0) + len(quitadas)

    resultado.pop("detalle", None)      # la lista completa no hace falta en pantalla (sigue en el log del servicio)
    _auditar_generador_t52(db, member, "generador_cuotas_ordinarias", {
        "periodo": periodo, "lote_id": resultado.get("lote_id"), "generadas": resultado.get("generadas"),
        "omitidas": resultado.get("omitidas"), "errores": resultado.get("errores"),
        "cambios_condicion": resultado.get("cambios_condicion"), "ya_existian": existentes_antes,
        "duplicados_evitados": len(quitadas), "aviso": rev.get("aviso"),
        "regla_vencimiento": rev.get("regla_vencimiento"), "anio_futuro": anio > rev["anio_actual"]})
    return {"ok": True, **resultado, "aviso": rev.get("aviso"), "ya_existian": existentes_antes,
            "duplicados_evitados": len(quitadas)}
