"""Fee bill / statement as a PDF: total fee, paid so far and the amount still due to clear the fee."""
from datetime import date
from decimal import Decimal
from io import BytesIO
from xml.sax.saxutils import escape

from django.conf import settings
from reportlab.lib import colors
from reportlab.lib.enums import TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import HRFlowable, KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from .services import ZERO, due_status

NAVY, BLUE, GREY = colors.HexColor("#0e2747"), colors.HexColor("#1c5fd1"), colors.HexColor("#5b6678")
LINE, PALE = colors.HexColor("#dfe4ec"), colors.HexColor("#f3f5f9")
RED, REDBG = colors.HexColor("#b42318"), colors.HexColor("#fde8e6")
from .templatetags.bs_tags import bs

GREEN, GREENBG = colors.HexColor("#067647"), colors.HexColor("#e6f4ec")

def _drawable(ch):
    """Characters the built-in PDF font can print (Latin letters, digits, common punctuation)."""
    try:
        ch.encode("cp1252")
        return True
    except UnicodeEncodeError:
        return False


def t(value):
    """Text that is safe inside a Paragraph. Characters the PDF font cannot draw (for example
    Devanagari) become '?', so a name is never printed wrongly."""
    s = "" if value is None else str(value)
    return escape("".join(c if _drawable(c) else "?" for c in s))


def rs(x):
    x = Decimal(x)
    return f"Rs. {x:,.0f}" if x == x.to_integral() else f"Rs. {x:,.2f}"


def _styles():
    base = dict(fontName="Helvetica", fontSize=9.5, leading=13, textColor=colors.HexColor("#101828"))

    def style(name, **over):
        return ParagraphStyle(name, **{**base, **over})

    bold = {"fontName": "Helvetica-Bold"}
    big = {"fontName": "Helvetica-Bold", "fontSize": 13, "leading": 17}
    bigr = {"fontName": "Helvetica-Bold", "fontSize": 17, "leading": 21, "alignment": TA_RIGHT}
    small = {"fontSize": 8.5, "leading": 11.5, "textColor": GREY}
    return {
        "n": style("n"), "b": style("b", **bold), "right": style("right", alignment=TA_RIGHT),
        "rightb": style("rightb", alignment=TA_RIGHT, **bold),
        "small": style("small", **small), "smallr": style("smallr", alignment=TA_RIGHT, **small),
        "h": style("h", fontName="Helvetica-Bold", fontSize=11.5, leading=15, textColor=NAVY),
        "inst": style("inst", fontName="Helvetica-Bold", fontSize=16, leading=20, textColor=NAVY),
        "title": style("title", fontName="Helvetica-Bold", fontSize=20, leading=24, textColor=BLUE, alignment=TA_RIGHT),
        "big": style("big", **big), "bigr": style("bigr", **bigr),
        "bigred": style("bigred", textColor=RED, **big), "bigredr": style("bigredr", textColor=RED, **bigr),
        "biggreen": style("biggreen", textColor=GREEN, **big), "biggreenr": style("biggreenr", textColor=GREEN, **bigr),
    }


def _installment_rows(e, paid, today, st):
    rows, cum = [], ZERO
    for i in e.installments.all():
        before, cum = cum, cum + i.amount
        if paid >= cum:
            status = "Paid"
        elif paid > before:
            status = f"Part paid, {rs(cum - paid)} left" + (" (overdue)" if i.due_date < today else "")
        elif i.due_date < today:
            status = "Overdue"
        else:
            status = "Due today" if i.due_date == today else "Upcoming"
        rows.append((i.label or "Installment", i.due_date, i.amount, status))
    return rows


def _enrollment_block(e, S, today, width):
    paid = e.paid_db if hasattr(e, "paid_db") else e.paid
    net = e.net_fee
    balance = net - paid
    st = due_status(e, today, paid=paid)
    parts = []
    info = [f"Enrolled: {e.enrolled_on:%d %b %Y} ({bs(e.enrolled_on)} BS)"]
    if e.batch:
        info.insert(0, f"Batch: {t(e.batch.schedule or e.batch.name)}")
    head = f'<b>{t(e.course.name)}</b>'
    if e.status == "DROPPED":
        head += ' <font color="#b42318">(enrolment dropped)</font>'
    parts.append(Paragraph(head, S["h"]))
    parts.append(Paragraph(" · ".join(info), S["small"]))
    parts.append(Spacer(1, 3 * mm))

    rows = [[Paragraph("Total course fee", S["n"]), Paragraph(rs(e.total_fee), S["right"])]]
    if e.discount > 0:
        rows.append([Paragraph("Discount", S["n"]), Paragraph("- " + rs(e.discount), S["right"])])
        rows.append([Paragraph("Fee payable after discount", S["b"]), Paragraph(rs(net), S["rightb"])])
    rows.append([Paragraph("Fee paid so far", S["n"]), Paragraph(rs(paid), S["right"])])
    label = "Balance due for clearance" if balance > 0 else "Balance"
    value = rs(balance) if balance > 0 else "Fully paid"
    tone = "red" if balance > 0 else "green"
    rows.append([Paragraph(label, S["big" + tone]), Paragraph(value, S["big" + tone + "r"])])
    tbl = Table(rows, colWidths=[width * 0.62, width * 0.38])
    last = len(rows) - 1
    tbl.setStyle(TableStyle([
        ("LINEBELOW", (0, 0), (-1, last - 1), 0.4, LINE), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("BACKGROUND", (0, last), (-1, last), REDBG if balance > 0 else GREENBG),
        ("TEXTCOLOR", (0, last), (-1, last), RED if balance > 0 else GREEN),
        ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ("LEFTPADDING", (0, 0), (-1, -1), 8), ("RIGHTPADDING", (0, 0), (-1, -1), 8),
        ("BOX", (0, 0), (-1, -1), 0.6, LINE)]))
    parts.append(tbl)

    pays = list(e.payments.filter(is_void=False).order_by("date", "id"))
    if pays:
        parts.append(Spacer(1, 3 * mm))
        parts.append(Paragraph("Payments received", S["b"]))
        data = [[Paragraph(h, S["smallr"] if h == "Amount" else S["small"]) for h in ("Receipt no.", "Date", "Method", "Amount")]]
        for p in pays:
            data.append([Paragraph(t(p.receipt_no), S["n"]), Paragraph(f"{p.date:%d %b %Y} ({bs(p.date)} BS)", S["n"]),
                         Paragraph(t(p.get_method_display()), S["n"]), Paragraph(rs(p.amount), S["right"])])
        pt = Table(data, colWidths=[width * 0.28, width * 0.24, width * 0.28, width * 0.20], repeatRows=1)
        pt.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), PALE), ("LINEBELOW", (0, 0), (-1, -1), 0.3, LINE),
                                ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3)]))
        parts.append(pt)

    inst = _installment_rows(e, paid, today, st)
    if inst:
        parts.append(Spacer(1, 3 * mm))
        parts.append(Paragraph("Installment plan", S["b"]))
        data = [[Paragraph(h, S["smallr"] if h == "Amount" else S["small"]) for h in ("Installment", "Due date", "Amount", "Status")]]
        for label, due, amount, status in inst:
            colour = "#b42318" if ("verdue" in status or status == "Due today") else ("#067647" if status == "Paid" else "#101828")
            data.append([Paragraph(t(label), S["n"]), Paragraph(f"{due:%d %b %Y} ({bs(due)} BS)", S["n"]), Paragraph(rs(amount), S["right"]),
                         Paragraph(f'<font color="{colour}">{t(status)}</font>', S["n"])])
        it = Table(data, colWidths=[width * 0.28, width * 0.24, width * 0.20, width * 0.28], repeatRows=1)
        it.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), PALE), ("LINEBELOW", (0, 0), (-1, -1), 0.3, LINE),
                                ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3)]))
        parts.append(it)
    return parts, net, paid, balance, st


def build_bill(student, enrollments, bill_no, today=None):
    """PDF bytes for one or several enrolments of one student."""
    today = today or date.today()
    S = _styles()
    buf = BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=16 * mm, rightMargin=16 * mm, topMargin=14 * mm,
                            bottomMargin=16 * mm, title=f"Fee bill {bill_no}", author=settings.INSTITUTE_NAME)
    width = A4[0] - 32 * mm
    story = []

    contact = " · ".join(x for x in (settings.INSTITUTE_PHONE, settings.INSTITUTE_EMAIL, settings.INSTITUTE_WEBSITE) if x)
    left = [Paragraph(t(settings.INSTITUTE_NAME), S["inst"]), Paragraph(t(settings.INSTITUTE_ADDRESS), S["small"]),
            Paragraph(f"PAN: {t(settings.INSTITUTE_PAN)}" + (f" · {t(contact)}" if contact else ""), S["small"])]
    right = [Paragraph("FEE BILL", S["title"]), Paragraph(f"Bill no: {t(bill_no)}", S["right"]),
             Paragraph(f"Date: {today:%d %b %Y} ({bs(today)} BS)", S["right"])]
    head = Table([[left, right]], colWidths=[width * 0.6, width * 0.4])
    head.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0),
                              ("RIGHTPADDING", (0, 0), (-1, -1), 0)]))
    story += [head, Spacer(1, 3 * mm), HRFlowable(width="100%", thickness=1.2, color=NAVY), Spacer(1, 4 * mm)]
    story += [Paragraph("Billed to", S["small"]), Paragraph(f"<b>{t(student.full_name)}</b>", S["big"]), Spacer(1, 5 * mm)]

    total_net = total_paid = total_due = ZERO
    overdue_total, next_due = ZERO, None
    for n, e in enumerate(enrollments):
        parts, net, paid, balance, st = _enrollment_block(e, S, today, width)
        story.append(KeepTogether(parts[:4]))
        story += parts[4:]
        story.append(Spacer(1, 6 * mm))
        if e.status != "DROPPED":
            total_net += net
            total_paid += paid
            if balance > 0:
                total_due += balance
                overdue_total += st.due_now
                if st.due_date and (next_due is None or st.due_date < next_due[0]):
                    next_due = (st.due_date, st.outstanding, e.course.name)

    summary = []
    if len(enrollments) > 1:
        rows = [[Paragraph("Total fee payable (all courses)", S["n"]), Paragraph(rs(total_net), S["right"])],
                [Paragraph("Total paid", S["n"]), Paragraph(rs(total_paid), S["right"])]]
        s = Table(rows, colWidths=[width * 0.62, width * 0.38])
        s.setStyle(TableStyle([("LINEBELOW", (0, 0), (-1, -1), 0.4, LINE), ("BOX", (0, 0), (-1, -1), 0.6, LINE),
                               ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                               ("LEFTPADDING", (0, 0), (-1, -1), 8), ("RIGHTPADDING", (0, 0), (-1, -1), 8)]))
        summary += [s, Spacer(1, 3 * mm)]

    if total_due > 0:
        lines = [Paragraph("AMOUNT TO PAY TO CLEAR YOUR FEE", S["bigred"])]
        sub = []
        if overdue_total > 0:
            sub.append(f"Due now: {rs(overdue_total)}")
        if next_due:
            sub.append(f"Next due: {rs(next_due[1])} on {next_due[0]:%d %b %Y} ({bs(next_due[0])} BS)" + (f" ({t(next_due[2])})" if len(enrollments) > 1 else ""))
        if sub:
            lines.append(Paragraph(" · ".join(sub), S["small"]))
        box = Table([[lines, Paragraph(rs(total_due), S["bigredr"])]], colWidths=[width * 0.62, width * 0.38])
        fg, bg = RED, REDBG
    else:
        box = Table([[Paragraph("NO DUES: YOUR FEE IS FULLY PAID", S["biggreen"]), Paragraph("Rs. 0", S["biggreenr"])]],
                    colWidths=[width * 0.62, width * 0.38])
        fg, bg = GREEN, GREENBG
    box.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), bg), ("BOX", (0, 0), (-1, -1), 1.2, fg),
                             ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("TOPPADDING", (0, 0), (-1, -1), 9),
                             ("BOTTOMPADDING", (0, 0), (-1, -1), 9), ("LEFTPADDING", (0, 0), (-1, -1), 10),
                             ("RIGHTPADDING", (0, 0), (-1, -1), 10)]))
    summary.append(box)

    info = [x.strip() for x in settings.INSTITUTE_PAYMENT_INFO.replace("\\n", "|").split("|") if x.strip()]
    if total_due > 0 and info:
        summary += [Spacer(1, 4 * mm), Paragraph("How to pay", S["b"])] + [Paragraph(t(x), S["n"]) for x in info]
    summary += [Spacer(1, 6 * mm), Paragraph(
        "This is a computer-generated bill and does not need a signature. Amounts are in Nepalese rupees. "
        "Please keep your receipt numbers for reference.", S["small"])]
    story.append(KeepTogether(summary))

    def footer(canvas, d):
        canvas.saveState()
        canvas.setFont("Helvetica", 8)
        canvas.setFillColor(GREY)
        canvas.drawString(16 * mm, 9 * mm, f"{settings.INSTITUTE_NAME} · {bill_no}")
        canvas.drawRightString(A4[0] - 16 * mm, 9 * mm, f"Page {d.page}")
        canvas.restoreState()

    doc.build(story, onFirstPage=footer, onLaterPages=footer)
    return buf.getvalue()
