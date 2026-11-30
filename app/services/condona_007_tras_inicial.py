"""
app/services/condona_007_tras_inicial.py
Acuerdo 007 — condonación DESPUÉS de pagar la cuota inicial, DESACOPLADA del cobro (tanda 27).

No toca ningún archivo de pagos: no se engancha en el cobro. Detecta los planes con la inicial pagada y condona
en su PROPIA transacción (si falla, el cobro ya quedó firme y no se toca).

«Inicial pagada» = fraccionamientos.cuota_inicial_pagada = true  O  la deuda espejo de la cuota 0 está pagada
(así entra también el pago en línea, que no marca el plan).

Se dispara por:
  1. el botón «Aplicar Acuerdo 007» de la ficha del colegiado (admin, tesorero, sote);
  2. el barrido del programador de tareas (cada 5 minutos) SOLO si el parámetro acuerdo_007.barrido_activo = Sí
     (por defecto NO; se enciende en el sandbox para probar).
Idempotente: la condonación queda en debt_actions con el plan (tipo 'condonacion'); no se repite.
Cada FALLO queda en logs (logger.error) y en debt_actions (tipo 'condonacion_fallida', con el motivo) y se muestra
en la ficha y en la lista «Acuerdo 007: pendientes y fallidos». Nunca en silencio.
Si la inicial se anula con Nota de Crédito (el plan pasa a 'anulado'): la condonación NO se revierte; la lista
lo muestra como «Inicial anulada con condonación aplicada».
"""
import logging
from datetime import datetime, timezone

from sqlalchemy import text

from app.services import servicio_condona_007 as S7

logger = logging.getLogger(__name__)
ORG = 1
TIPO_OK = "condonacion"
TIPO_FALLO = "condonacion_fallida"

_SQL_INICIAL_PAGADA = """(
    f.cuota_inicial_pagada = true
    OR EXISTS (SELECT 1 FROM fraccionamiento_cuotas q JOIN debts dq ON dq.id = q.debt_id
               WHERE q.fraccionamiento_id = f.id AND q.numero_cuota = 0 AND dq.status IN ('paid', 'pagado')))"""


def _abrir_sesion():
    from app.database import SessionLocal
    return SessionLocal()


def _aplicados(db, fracc_id):
    return db.execute(text("""SELECT count(*), coalesce(sum(monto_afectado), 0), max(created_at)
                              FROM debt_actions WHERE fraccionamiento_id = :f AND tipo = :t"""),
                      {"f": fracc_id, "t": TIPO_OK}).fetchone()


def _ultimo_fallo(db, fracc_id):
    return db.execute(text("""SELECT descripcion, created_at FROM debt_actions
                              WHERE fraccionamiento_id = :f AND tipo = :t ORDER BY created_at DESC LIMIT 1"""),
                      {"f": fracc_id, "t": TIPO_FALLO}).fetchone()


def _registrar_fallo(fracc_id, colegiado_id, usuario_id, motivo, debt_id=None, abrir_sesion=None):
    """Deja el fallo en debt_actions en una sesión APARTE (la del intento se deshizo). Nunca lanza."""
    logger.error("[Acuerdo 007] FALLÓ la condonación del plan %s (colegiado %s): %s", fracc_id, colegiado_id, motivo)
    s = (abrir_sesion or _abrir_sesion)()
    try:
        if debt_id is None:
            debt_id = s.execute(text("""SELECT coalesce(
                    (SELECT q.debt_id FROM fraccionamiento_cuotas q WHERE q.fraccionamiento_id = :f AND q.numero_cuota = 0),
                    (SELECT d.id FROM debts d WHERE d.fraccionamiento_id = :f ORDER BY d.id LIMIT 1))"""),
                                {"f": fracc_id}).scalar()
        if debt_id is None or usuario_id is None:
            logger.error("[Acuerdo 007] el fallo del plan %s no se pudo registrar en debt_actions (sin deuda o sin usuario)", fracc_id)
            return
        ahora = datetime.now(timezone.utc)
        s.execute(text("""INSERT INTO debt_actions (organization_id, debt_id, fraccionamiento_id, tipo, descripcion,
                              monto_afectado, created_by, created_at)
                          VALUES (:org, :d, :f, :t, :desc, 0, :por, :now)"""),
                  {"org": ORG, "d": debt_id, "f": fracc_id, "t": TIPO_FALLO, "desc": ("Acuerdo 007: " + str(motivo))[:1000],
                   "por": usuario_id, "now": ahora})
        s.commit()
    except Exception as e:
        s.rollback()
        logger.error("[Acuerdo 007] no se pudo registrar el fallo del plan %s: %s", fracc_id, e)
    finally:
        s.close()


def aplicar_plan(db, fracc_id: int, usuario_id: int, origen: str = "boton", abrir_sesion=None) -> dict:
    """Condona lo que el Acuerdo indica para el colegiado del plan. Transacción propia. Nunca falla en silencio."""
    col_id = None
    try:
        plan = db.execute(text("""SELECT f.id, f.colegiado_id, f.estado, f.numero_solicitud, f.created_by,
                                         """ + _SQL_INICIAL_PAGADA + """ AS inicial_pagada
                                  FROM fraccionamientos f WHERE f.id = :f FOR UPDATE OF f SKIP LOCKED"""),
                          {"f": fracc_id}).fetchone()
        if plan is None:
            db.rollback()
            return {"ok": False, "estado": "ocupado_o_inexistente",
                    "mensaje": "El plan no existe o se está procesando en este momento. Intente de nuevo."}
        col_id = plan.colegiado_id
        if plan.estado != "activo":
            db.rollback()
            return {"ok": False, "estado": "no_activo", "mensaje": "El plan está %s: no se aplica el Acuerdo." % plan.estado}
        if not plan.inicial_pagada:
            db.rollback()
            return {"ok": False, "estado": "sin_inicial", "mensaje": "La cuota inicial aún no está pagada."}
        r = S7.condonar_deudas(db, plan.colegiado_id, plan.id, usuario_id, org_id=ORG, commit=False)
        if r.filas_condonadas:
            # Tanda 34: la condonación del Acuerdo 007 queda en Auditoría (quién, cuándo, motivo).
            from app.services.fraccionamiento_propuesta import auditar
            auditar(db, accion="condonacion_acuerdo_007", entidad_tipo="fraccionamientos", entidad_id=plan.id,
                    colegiado_id=plan.colegiado_id, monto=float(r.monto_condonado or 0), actor_id=usuario_id, org_id=ORG,
                    actor_respaldo=plan.created_by,
                    motivo="Acuerdo 007 al pagarse la cuota inicial del plan %s (%s): %s"
                           % (plan.numero_solicitud, origen, r.mensaje),
                    cambios={"deudas_condonadas": {"antes": 0, "despues": r.filas_condonadas}})
        db.commit()
        if r.filas_condonadas:
            logger.info("[Acuerdo 007] plan %s (%s): %s — origen %s", plan.id, plan.numero_solicitud, r.mensaje, origen)
        return {"ok": True, "estado": "aplicado" if r.aplicado else ("fuera_vigencia" if r.fuera_vigencia else "nada"),
                "mensaje": r.mensaje, "condonadas": r.detalle, "monto": r.monto_condonado}
    except Exception as e:
        try:
            db.rollback()   # después de esto NO se usa `db`: el fallo se registra en una sesión aparte
        except Exception:
            pass
        _registrar_fallo(fracc_id, col_id, usuario_id, "%s: %s" % (type(e).__name__, str(e).splitlines()[0][:300]),
                         abrir_sesion=abrir_sesion)
        return {"ok": False, "estado": "fallido", "mensaje": "No se pudo aplicar el Acuerdo 007: %s" % str(e).splitlines()[0][:300]}


def listar(db, org_id: int = ORG) -> dict:
    """Pendientes (inicial pagada, con condonables, sin aplicar), fallidos y «inicial anulada con condonación aplicada».
    UNA sola consulta (mismo criterio que servicio_condona_007: WHERE_CONDONABLE)."""
    cfg = S7.configuracion(db, org_id)
    vigente = cfg["vigencia_desde"] <= S7.hoy_peru() <= cfg["vigencia_hasta"]
    filas = db.execute(text("""
        SELECT f.id, f.numero_solicitud, f.estado, f.colegiado_id, c.codigo_matricula, c.apellidos_nombres,
               """ + _SQL_INICIAL_PAGADA + """ AS inicial_pagada,
               cnd.n AS n_cond, cnd.monto AS monto_cond,
               ok.n AS n_ok, ok.monto AS monto_ok,
               fa.descripcion AS fallo, fa.created_at AS fallo_en
        FROM fraccionamientos f
        JOIN colegiados c ON c.id = f.colegiado_id
        LEFT JOIN LATERAL (SELECT count(*) AS n, coalesce(sum(d.balance), 0) AS monto
                           FROM debts d LEFT JOIN conceptos_cobro cc ON cc.id = d.concepto_cobro_id
                           WHERE d.organization_id = f.organization_id AND d.colegiado_id = f.colegiado_id
                             AND """ + S7.WHERE_CONDONABLE + """) cnd ON true
        LEFT JOIN LATERAL (SELECT count(*) AS n, coalesce(sum(a.monto_afectado), 0) AS monto
                           FROM debt_actions a WHERE a.fraccionamiento_id = f.id AND a.tipo = :t_ok) ok ON true
        LEFT JOIN LATERAL (SELECT a.descripcion, a.created_at FROM debt_actions a
                           WHERE a.fraccionamiento_id = f.id AND a.tipo = :t_fallo ORDER BY a.created_at DESC LIMIT 1) fa ON true
        WHERE f.organization_id = :org AND f.estado IN ('activo', 'anulado')
        ORDER BY f.id"""), dict(S7.params_condonable(db, org_id), org=org_id, t_ok=TIPO_OK, t_fallo=TIPO_FALLO)).fetchall()
    pendientes, fallidos, anuladas = [], [], []
    for p in filas:
        base = {"fraccionamiento_id": p.id, "plan": p.numero_solicitud, "matricula": p.codigo_matricula,
                "nombre": p.apellidos_nombres, "colegiado_id": p.colegiado_id}
        if p.estado == "anulado":
            if p.n_ok:
                anuladas.append(dict(base, estado="Inicial anulada con condonación aplicada",
                                     condonado=float(p.monto_ok), deudas=int(p.n_ok)))
            continue
        if not (vigente and p.inicial_pagada and p.n_cond):
            continue
        fila = dict(base, deudas=int(p.n_cond), monto=float(p.monto_cond))
        if p.fallo is not None:
            fallidos.append(dict(fila, estado="Fallido", motivo=p.fallo, cuando=p.fallo_en.isoformat()))
        else:
            pendientes.append(dict(fila, estado="Pendiente"))
    return {"pendientes": pendientes, "fallidos": fallidos, "inicial_anulada_con_condonacion": anuladas,
            "barrido_activo": cfg["barrido_activo"]}


def estado_colegiado(db, colegiado_id: int, org_id: int = ORG) -> dict:
    """Para la ficha: plan activo, inicial pagada, qué se condona, si ya se aplicó y el último fallo."""
    cfg = S7.configuracion(db, org_id)
    plan = db.execute(text("""SELECT f.id, f.numero_solicitud, f.estado, """ + _SQL_INICIAL_PAGADA + """ AS inicial_pagada
                              FROM fraccionamientos f WHERE f.colegiado_id = :c AND f.estado = 'activo'
                              ORDER BY f.id DESC LIMIT 1"""), {"c": colegiado_id}).fetchone()
    prev = S7.previsualizar_condona(db, colegiado_id, [], org_id)
    out = {"vigente": prev["vigente"], "sustento": cfg["sustento"], "tope_multas_anio": cfg["tope_multas_anio"],
           "condonables": prev["condonables"], "total": prev["total_condonado"], "plan": None}
    if plan is not None:
        n_ok, monto_ok, cuando = _aplicados(db, plan.id)
        f = _ultimo_fallo(db, plan.id)
        out["plan"] = {"id": plan.id, "codigo": plan.numero_solicitud, "inicial_pagada": bool(plan.inicial_pagada),
                       "aplicado": {"deudas": int(n_ok), "monto": float(monto_ok), "cuando": cuando.isoformat() if cuando else None} if n_ok else None,
                       "ultimo_fallo": {"motivo": f.descripcion, "cuando": f.created_at.isoformat()} if f else None}
        out["puede_aplicar"] = bool(plan.inicial_pagada) and bool(prev["condonables"]) and prev["vigente"]
    else:
        out["puede_aplicar"] = False
    return out


def barrido(abrir_sesion=None, limite: int = 200) -> dict:
    """Programador de tareas: aplica a los pendientes SOLO si acuerdo_007.barrido_activo = Sí. Autor = quien creó el plan."""
    abrir = abrir_sesion or _abrir_sesion
    db = abrir()
    try:
        if not S7.configuracion(db, ORG)["barrido_activo"]:
            return {"activo": False, "procesados": 0}
        L = listar(db, ORG)
        ids = [(x["fraccionamiento_id"]) for x in (L["pendientes"] + L["fallidos"])][:limite]
        autores = {r.id: r.created_by for r in db.execute(text(
            "SELECT id, created_by FROM fraccionamientos WHERE id = ANY(:ids)"), {"ids": ids or [0]}).fetchall()}
        db.rollback()
        res = []
        for fid in ids:
            res.append({"fraccionamiento_id": fid, **aplicar_plan(db, fid, autores.get(fid), origen="barrido",
                                                                  abrir_sesion=abrir)})
        return {"activo": True, "procesados": len(res), "resultados": res}
    except Exception as e:
        logger.error("[Acuerdo 007] el barrido falló: %s", e)
        return {"activo": True, "error": str(e)}
    finally:
        db.close()
