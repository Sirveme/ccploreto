"""
app/services/habilidad_revision.py — Tanda 51: revisión de habilidad del padrón (cada noche y a pedido).

Parámetro «habilidad › revision_nocturna» (texto): apagada | informe | aplicar. Sin la fila (sin el SQL de la tanda 51)
vale «informe».
  · informe  → NO escribe nada en los colegiados. Evalúa a cada hábil/inhábil con las reglas de la tanda 51 en dos
               escenarios (regla por vencimiento apagada y encendida) y deja UN registro en Auditoría
               («habilidad_revision_informe») con los números por motivo (sin nombres; solo ids).
  · aplicar  → sincroniza a cada colegiado (sincronizar_condicion: cada cambio queda en Auditoría con su motivo),
               commit por colegiado, y deja un resumen («habilidad_revision_aplicada»).
  · apagada  → no hace nada.
La regla por vencimiento la decide su propio parámetro (habilidad › regla_vencimiento).
"""
from __future__ import annotations

import json
import logging
from collections import Counter
from datetime import datetime, timezone

logger = logging.getLogger(__name__)

MODOS = ("apagada", "informe", "aplicar")
ACC_INFORME = "habilidad_revision_informe"
ACC_APLICADA = "habilidad_revision_aplicada"


def modo_revision(db) -> str:
    from app.services.evaluar_habilidad import leer_parametro
    m = str(leer_parametro("revision_nocturna", "informe", db) or "informe").strip().lower()
    return m if m in MODOS else "informe"


def _categoria(d: dict) -> str:
    if d["despues"] == "habil":
        return "plan activo al día" if d.get("tiene_plan") else "sin motivo de inhabilidad"
    m = (d.get("motivo") or "").lower()
    partes = []
    if "ordinaria" in m:
        partes.append("cuotas ordinarias vencidas")
    if "colegiatura" in m:
        partes.append("derecho de colegiatura")
    if "pérdida" in m or "perdida" in m:
        partes.append("saldo por pérdida de plan")
    if "fraccionamiento con" in m:
        partes.append("plan con cuotas atrasadas")
    if "multa" in m or "extraordinaria" in m:
        partes.append("multa/extraordinaria")
    return " + ".join(partes) or "otro"


def _bloqueo_cat(b: str) -> str:
    if not b:
        return ""
    if b.startswith("hábil hasta futuro"):
        return "hábil hasta futuro"
    if b.startswith("deuda pendiente"):
        return b
    return b


def _vacio():
    return {"a_inhabil": 0, "a_habil": 0, "por_motivo": Counter(), "bloqueados": Counter(),
            "ids_a_inhabil": [], "ids_a_habil": []}


def _sumar(acc, d, cid):
    if d["cambia"]:
        key = "a_inhabil" if d["despues"] == "inhabil" else "a_habil"
        acc[key] += 1
        acc["ids_" + key].append(cid)
        acc["por_motivo"]["%s → %s: %s" % (d["antes"], d["despues"], _categoria(d))] += 1
    elif d.get("bloqueo") and ((d["antes"] == "habil" and d.get("debe_inhabilitar"))
                               or (d["antes"] == "inhabil" and d.get("debe_inhabilitar") is False)):
        acc["bloqueados"]["%s se queda (%s)" % (d["antes"], _bloqueo_cat(d["bloqueo"]))] += 1


def _plano(acc):
    return {"a_inhabil": acc["a_inhabil"], "a_habil": acc["a_habil"],
            "por_motivo": dict(acc["por_motivo"].most_common()), "bloqueados": dict(acc["bloqueados"].most_common()),
            "ids_a_inhabil": acc["ids_a_inhabil"], "ids_a_habil": acc["ids_a_habil"]}


def informe(db, org_id: int = 1, hoy=None, limite: int = None) -> dict:
    """Evalúa el padrón SIN escribir (dos escenarios). Devuelve el resumen. No hace commit ni rollback."""
    from app.models import Colegiado
    from app.routers.pagos_publicos import calcular_deuda_total
    from app.services.evaluar_habilidad import decidir_condicion
    org = {"id": org_id, "config": {}}
    q = db.query(Colegiado).filter(Colegiado.organization_id == org_id,
                                   Colegiado.condicion.in_(["habil", "inhabil"])).order_by(Colegiado.id)
    cols = q.limit(limite).all() if limite else q.all()
    sin, con = _vacio(), _vacio()
    condiciones = Counter()
    errores = []
    pares = [(c.id, c.condicion) for c in cols]
    for cid, cond in pares:
        condiciones[cond] += 1
        col = db.get(Colegiado, cid)
        try:
            deuda = calcular_deuda_total(db, col.id)
            _sumar(sin, decidir_condicion(db, col, org, regla_vencimiento=False, deuda_info=deuda, hoy=hoy), cid)
            _sumar(con, decidir_condicion(db, col, org, regla_vencimiento=True, deuda_info=deuda, hoy=hoy), cid)
        except Exception as e:
            errores.append({"colegiado_id": cid, "error": str(e)[:200]})
            try:
                db.rollback()                 # una conexión caída no debe arruinar el resto (informe: no escribe nada)
            except Exception:
                pass
    return {"modo": "informe", "organizacion_id": org_id, "evaluados": len(cols), "condiciones_hoy": dict(condiciones),
            "regla_vencimiento_apagada": _plano(sin), "regla_vencimiento_encendida": _plano(con),
            "errores": errores}


def aplicar(db, org_id: int = 1, limite: int = None) -> dict:
    """Sincroniza el padrón (commit por colegiado). Cada cambio queda en Auditoría. `limite`: solo para pruebas."""
    from app.models import Colegiado
    from app.services.evaluar_habilidad import sincronizar_condicion
    org = {"id": org_id, "config": {}}
    q = db.query(Colegiado.id).filter(Colegiado.organization_id == org_id,
                                      Colegiado.condicion.in_(["habil", "inhabil"])).order_by(Colegiado.id)
    ids = [r[0] for r in (q.limit(limite).all() if limite else q.all())]
    res = Counter()
    errores = []
    for cid in ids:
        try:
            col = db.query(Colegiado).filter(Colegiado.id == cid).with_for_update().first()
            antes = col.condicion
            if sincronizar_condicion(db, col, org, origen="revision_nocturna"):
                res["%s → %s" % (antes, col.condicion)] += 1
            db.commit()
        except Exception as e:
            db.rollback()
            errores.append({"colegiado_id": cid, "error": str(e)[:200]})
    return {"modo": "aplicar", "organizacion_id": org_id, "evaluados": len(ids), "cambios": dict(res),
            "errores": errores}


def _registrar(db, org_id, accion, resumen):
    from app.models_audit_finanzas import AuditLogFinanzas
    from app.services.evaluar_habilidad import _actor_sistema
    actor = _actor_sistema(db, org_id)
    if actor is None:
        logger.error("[habilidad] sin usuario para registrar %s", accion)
        return
    db.add(AuditLogFinanzas(organization_id=org_id, accion=accion, actor_id=actor,
                            actor_nombre="Sistema (revisión de habilidad)", actor_rol="sistema",
                            entidad_tipo="organizacion", entidad_id=org_id, monto=None,
                            detalle=json.loads(json.dumps(resumen, default=str)), created_at=datetime.now(timezone.utc)))


def revision_nocturna(abrir_sesion=None) -> dict:
    """Programador de tareas (cada noche, 03:00 Lima). Según el parámetro: apagada / informe / aplicar."""
    from app.database import SessionLocal
    from sqlalchemy import text
    abrir = abrir_sesion or SessionLocal
    db = abrir()
    salida = {}
    try:
        modo = modo_revision(db)
        if modo == "apagada":
            return {"modo": modo}
        orgs = [r[0] for r in db.execute(text("SELECT DISTINCT organization_id FROM colegiados "
                                              "WHERE organization_id IS NOT NULL ORDER BY 1")).fetchall()]
        for org_id in orgs:
            if modo == "informe":
                r = informe(db, org_id)
                db.rollback()                         # nada de lo evaluado se escribe
                _registrar(db, org_id, ACC_INFORME, r)
                db.commit()
            else:
                r = aplicar(db, org_id)
                _registrar(db, org_id, ACC_APLICADA, r)
                db.commit()
            salida[org_id] = {k: v for k, v in r.items() if not k.startswith("ids")}
            logger.info("[habilidad] revisión %s org=%s: %s", modo, org_id, json.dumps(salida[org_id], default=str)[:500])
        return salida
    except Exception as e:
        db.rollback()
        logger.error("[habilidad] revisión nocturna falló: %s", e)
        return {"error": str(e)}
    finally:
        db.close()
