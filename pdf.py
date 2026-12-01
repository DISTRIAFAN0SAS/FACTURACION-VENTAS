"""Generación de PDF de factura / cotización."""
from io import BytesIO
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import cm
from reportlab.platypus import SimpleDocTemplate, Paragraph, Table, TableStyle, Spacer


def cop(v):
    return "$ {:,.0f}".format(v or 0).replace(",", ".")


def num(v):
    return ("{:,.2f}".format(v or 0)).rstrip("0").rstrip(".")


def generar_pdf(d, cfg):
    buf = BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=letter, leftMargin=1.8 * cm, rightMargin=1.8 * cm,
                            topMargin=1.5 * cm, bottomMargin=1.5 * cm)
    ss = getSampleStyleSheet()
    small = ParagraphStyle("s", parent=ss["Normal"], fontSize=8.5, leading=11)
    norm = ParagraphStyle("n", parent=ss["Normal"], fontSize=9.5, leading=12)
    h = ParagraphStyle("h", parent=ss["Title"], fontSize=18, alignment=2, spaceAfter=2)
    azul = colors.HexColor("#1f3a5f")

    emp = f"<b>{cfg.get('empresa','')}</b><br/>NIT: {cfg.get('nit','')}<br/>{cfg.get('direccion','')}<br/>Tel: {cfg.get('telefono','')}"
    cab = Table(
        [[Paragraph(emp, norm), Paragraph(
            f"{d['tipo'].upper()}<br/><font size=12>{d['numero']}</font>"
            f"<br/><font size=9>Orden: {d.get('orden') or '-'}</font>", h)]],
        colWidths=[9 * cm, 8.4 * cm],
    )
    cab.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP")]))

    cli = Paragraph(
        f"<b>Cliente:</b> {escape(d.get('cliente') or '-')}<br/><b>NIT/CC:</b> {d.get('cliente_doc') or '-'}<br/>"
        f"<b>Tel:</b> {d.get('cliente_tel') or '-'} &nbsp; <b>Dir:</b> {d.get('cliente_dir') or '-'}<br/>"
        f"<b>Fecha:</b> {d['fecha']}"
        + (f" &nbsp; <b>Estado:</b> {d['estado_prod']}" if d.get("estado_prod") else ""),
        norm,
    )

    filas = [["Descripción", "Medidas", "Cant.", "Und.", "Vr. unitario", "Total"]]
    for i in d["items"]:
        med = ""
        if (i["unidad"] or "").upper() == "M2" and i["ancho"] and i["alto"]:
            med = f"{num(i['ancho'])} x {num(i['alto'])} m"
        elif (i["unidad"] or "").upper() == "CM" and i["alto"]:
            med = f"Altura {num(i['alto'])} cm"
        filas.append([Paragraph(escape(i["descripcion"] or ""), small), med, num(i["cantidad"]), i["unidad"] or "",
                      cop(i["precio"]), cop(i["total"])])
    t = Table(filas, colWidths=[7.0 * cm, 2.6 * cm, 1.4 * cm, 1.8 * cm, 2.5 * cm, 2.6 * cm], repeatRows=1)
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), azul), ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTSIZE", (0, 0), (-1, -1), 8.5), ("ALIGN", (2, 0), (-1, -1), "RIGHT"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f2f5f9")]),
        ("LINEBELOW", (0, 0), (-1, -1), 0.25, colors.HexColor("#cfd6df")),
    ]))

    tot = [["Subtotal", cop(d["subtotal"])]]
    if d["descuento"]:
        tot.append(["Descuento", "- " + cop(d["descuento"])])
    if d["aplica_iva"]:
        tot.append([f"IVA ({cfg.get('iva_pct','19')}%)", cop(d["iva"])])
    tot.append(["TOTAL", cop(d["total"])])
    if d["tipo"] == "Factura":
        tot.append(["Pagado", cop(d["pagado"])])
        tot.append(["Saldo", cop(d["saldo"])])
    idx_total = next(i for i, r in enumerate(tot) if r[0] == "TOTAL")
    tt = Table(tot, colWidths=[4 * cm, 3.4 * cm], hAlign="RIGHT")
    tt.setStyle(TableStyle([("ALIGN", (1, 0), (1, -1), "RIGHT"), ("FONTSIZE", (0, 0), (-1, -1), 9.5),
                            ("FONTNAME", (0, idx_total), (-1, idx_total), "Helvetica-Bold")]))

    els = [cab, Spacer(1, 10), cli, Spacer(1, 10), t, Spacer(1, 8), tt]
    if d.get("notas"):
        els += [Spacer(1, 10), Paragraph(f"<b>Notas:</b> {escape(d['notas'])}", small)]
    if d["tipo"] == "Factura" and d.get("pagos"):
        fp = [["Pago", "Método", "Fecha", "Monto"]] + [
            [p.get("tipo") or "Pago", p["metodo"], p["fecha"], cop(p["monto"])] for p in d["pagos"]]
        pt = Table(fp, colWidths=[3 * cm, 3.5 * cm, 3 * cm, 3 * cm], hAlign="LEFT")
        pt.setStyle(TableStyle([("FONTSIZE", (0, 0), (-1, -1), 8.5), ("ALIGN", (3, 0), (3, -1), "RIGHT"),
                                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e6ebf2")),
                                ("LINEBELOW", (0, 0), (-1, -1), 0.25, colors.HexColor("#cfd6df"))]))
        els += [Spacer(1, 10), pt]
    if d["tipo"] == "Cotización":
        els += [Spacer(1, 6), Paragraph("Precios sujetos a cambio. Cotización válida por 15 días.", small)]
    doc.build(els)
    return buf.getvalue()
