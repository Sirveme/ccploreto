"""
app/services/pdf_declaratoria_perdida.py — Tanda 35: documento «Declaratoria de pérdida» de un plan de fraccionamiento.

Contenido: plan, colegiado, cuotas pagadas e impagas, saldo trasladado a la deuda «Saldo por pérdida…», fecha, motivo y
quién declara. Fuera de producción lleva la leyenda «SIMULADO — documento de prueba sin validez».
Solo lectura: no escribe nada.
"""
import io
import os
from datetime import timedelta, timezone

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
from sqlalchemy import text

TZ = timezone(timedelta(hours=-5))
AZUL = colors.HexColor("#1e293b")
GRIS = colors.HexColor("#f1f5f9")
BORDE = colors.HexColor("#cbd5e1")
ROJO = colors.HexColor("#b91c1c")


class SinDeclaratoria(Exception):
    pass


def es_simulado() -> bool:
    """Leyenda SIMULADO fuera de producción (sandbox, demo, local)."""
    return (os.getenv("ENVIRONMENT") or "").strip().lower() != "production"


def datos(db, fracc_id: int) -> dict:
    f = db.execute(text("""
        SELECT f.id, f.numero_solicitud, f.estado, f.fecha_solicitud, f.fecha_perdida, f.motivo_perdida, f.deuda_total_original,
               f.cuota_inicial, f.num_cuotas, f.organization_id, c.codigo_matricula, c.apellidos_nombres, c.dni
        FROM fraccionamientos f JOIN colegiados c ON c.id = f.colegiado_id WHERE f.id = :f"""), {"f": fracc_id}).fetchone()
    if not f:
        raise SinDeclaratoria("Plan no encontrado.")
    if (f.estado or "") != "perdido":
        raise SinDeclaratoria("El plan %s está %s: la declaratoria solo existe para planes perdidos." % (f.numero_solicitud, f.estado))
    cuotas = db.execute(text("""
        SELECT q.numero_cuota, q.monto, q.fecha_vencimiento, coalesce(q.pagada, FALSE) AS pagada, q.fecha_pago
        FROM fraccionamiento_cuotas q WHERE q.fraccionamiento_id = :f ORDER BY q.numero_cuota"""), {"f": fracc_id}).fetchall()
    deuda = db.execute(text("""SELECT id, concept, amount FROM debts
                               WHERE fraccionamiento_id_origen = :f AND debt_type = 'saldo_perdida_fraccionamiento'
                               ORDER BY id DESC LIMIT 1"""), {"f": fracc_id}).fetchone()
    accion = db.execute(text("""SELECT a.created_at, a.descripcion, u.name FROM debt_actions a LEFT JOIN users u ON u.id = a.created_by
                                WHERE a.fraccionamiento_id = :f AND a.tipo = 'perdida_fraccionamiento'
                                ORDER BY a.id DESC LIMIT 1"""), {"f": fracc_id}).fetchone()
    pagadas = [c for c in cuotas if c.pagada]
    impagas = [c for c in cuotas if not c.pagada]
    org = db.execute(text("SELECT name FROM organizations WHERE id = :o"), {"o": f.organization_id}).scalar()
    return {"f": f, "pagadas": pagadas, "impagas": impagas, "deuda": deuda, "accion": accion, "org": org or ""}


def _f(d):
    return d.strftime("%d/%m/%Y") if d else "—"


def _s(v):
    return "S/ {:,.2f}".format(float(v or 0))


def generar_pdf(db, fracc_id: int) -> tuple:
    d = datos(db, fracc_id)
    f, deuda, acc = d["f"], d["deuda"], d["accion"]
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm, topMargin=16 * mm, bottomMargin=16 * mm,
                            title="Declaratoria de pérdida %s" % f.numero_solicitud)
    st = getSampleStyleSheet()
    T = ParagraphStyle("t", parent=st["Title"], fontSize=15, textColor=AZUL, alignment=TA_CENTER, spaceAfter=2)
    SUB = ParagraphStyle("s", parent=st["Normal"], fontSize=10, alignment=TA_CENTER, textColor=AZUL)
    SEC = ParagraphStyle("sec", parent=st["Heading3"], fontSize=11, textColor=AZUL, spaceBefore=8, spaceAfter=4)
    N = ParagraphStyle("n", parent=st["Normal"], fontSize=9, leading=12)
    SIM = ParagraphStyle("sim", parent=st["Normal"], fontSize=11, alignment=TA_CENTER, textColor=ROJO, fontName="Helvetica-Bold")
    el = []
    if es_simulado():
        el.append(Paragraph("SIMULADO — documento de prueba (sandbox), sin validez", SIM))
        el.append(Spacer(1, 3 * mm))
    el += [Paragraph(d["org"], SUB), Paragraph("DECLARATORIA DE PÉRDIDA DE FRACCIONAMIENTO", T),
           Paragraph("Plan %s" % f.numero_solicitud, SUB), Spacer(1, 5 * mm)]

    def caja(filas, anchos, cab=False):
        t = Table(filas, colWidths=anchos)
        estilo = [("BOX", (0, 0), (-1, -1), 0.5, BORDE), ("INNERGRID", (0, 0), (-1, -1), 0.25, BORDE),
                  ("FONTSIZE", (0, 0), (-1, -1), 9), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                  ("LEFTPADDING", (0, 0), (-1, -1), 5), ("RIGHTPADDING", (0, 0), (-1, -1), 5)]
        if cab:
            estilo += [("BACKGROUND", (0, 0), (-1, 0), AZUL), ("TEXTCOLOR", (0, 0), (-1, 0), colors.white)]
        else:
            estilo += [("BACKGROUND", (0, 0), (0, -1), GRIS)]
        t.setStyle(TableStyle(estilo))
        return t

    fecha_decl = acc.created_at.astimezone(TZ) if acc and acc.created_at else f.fecha_perdida
    el.append(caja([
        ["Colegiado", "%s — Mat. %s — DNI %s" % (f.apellidos_nombres or "", f.codigo_matricula or "", f.dni or "")],
        ["Plan", "%s (solicitado el %s; %s cuotas + inicial)" % (f.numero_solicitud, _f(f.fecha_solicitud), f.num_cuotas)],
        ["Deuda original del plan", _s(f.deuda_total_original)],
        ["Fecha de la declaratoria", fecha_decl.strftime("%d/%m/%Y %H:%M") if fecha_decl else "—"],
        ["Declarada por", (acc.name if acc and acc.name else "—")],
        ["Motivo", Paragraph(f.motivo_perdida or "—", N)],
    ], [48 * mm, 126 * mm]))

    el.append(Paragraph("Cuotas pagadas (%d) — se mantienen, no se tocan" % len(d["pagadas"]), SEC))
    filas = [["Cuota", "Monto", "Vencimiento", "Pagada el"]]
    filas += [[("Inicial" if c.numero_cuota == 0 else str(c.numero_cuota)), _s(c.monto), _f(c.fecha_vencimiento), _f(c.fecha_pago)]
              for c in d["pagadas"]] or [["—", "", "", ""]]
    el.append(caja(filas, [30 * mm, 40 * mm, 50 * mm, 54 * mm], cab=True))
    el.append(Paragraph("Cuotas impagas (%d) — cerradas: su saldo pasa a la deuda única" % len(d["impagas"]), SEC))
    filas = [["Cuota", "Monto", "Vencimiento", ""]]
    filas += [[("Inicial" if c.numero_cuota == 0 else str(c.numero_cuota)), _s(c.monto), _f(c.fecha_vencimiento), ""]
              for c in d["impagas"]] or [["—", "", "", ""]]
    el.append(caja(filas, [30 * mm, 40 * mm, 50 * mm, 54 * mm], cab=True))
    el.append(Paragraph("Saldo trasladado", SEC))
    el.append(caja([
        ["Deuda nueva", (deuda.concept if deuda else "—")],
        ["Monto trasladado", _s(deuda.amount if deuda else 0)],
    ], [48 * mm, 126 * mm]))
    el += [Spacer(1, 6 * mm), Paragraph("Lo ya pagado al plan no se modifica. Las deudas originales y las cuotas impagas quedan "
                                         "cerradas e incluidas en el saldo por pérdida %s." % f.numero_solicitud, N)]
    doc.build(el)
    return buf.getvalue(), "declaratoria_perdida_%s.pdf" % f.numero_solicitud
