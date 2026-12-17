import io

from django.conf import settings
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.pdfgen import canvas

from .billing import _drawable
from .templatetags.bs_tags import bs


def _safe(s):
    return "".join(c if _drawable(c) else "?" for c in str(s))


def build_certificate(cert):
    e, buf = cert.enrollment, io.BytesIO()
    w, h = landscape(A4)
    c = canvas.Canvas(buf, pagesize=(w, h))
    c.setTitle(cert.number)
    c.setStrokeColor(colors.HexColor("#12335f"))
    c.setLineWidth(4)
    c.rect(28, 28, w - 56, h - 56)

    def line(y, text, size=13, font="Helvetica"):
        text = _safe(text)
        while c.stringWidth(text, font, size) > w - 120 and size > 8:
            size -= 1
        c.setFont(font, size)
        c.drawCentredString(w / 2, y, text)

    line(h - 100, settings.INSTITUTE_NAME, 24, "Helvetica-Bold")
    line(h - 122, settings.INSTITUTE_ADDRESS, 11)
    line(h - 180, "Certificate of Completion", 30, "Times-Bold")
    line(h - 225, "This is to certify that")
    line(h - 265, e.student.full_name, 28, "Times-BoldItalic")
    line(h - 300, "has successfully completed the course")
    line(h - 335, e.course.name, 20, "Helvetica-Bold")
    line(h - 370, f"Issued on {cert.issued_on:%d %B %Y} ({bs(cert.issued_on)} BS)", 12)
    for x, label in ((190, "Instructor"), (w - 190, "Director")):
        c.setLineWidth(0.8)
        c.line(x - 80, 105, x + 80, 105)
        c.setFont("Helvetica", 11)
        c.drawCentredString(x, 90, label)
    c.setFont("Helvetica", 9)
    c.drawCentredString(w / 2, 48, f"Certificate no. {cert.number}")
    c.showPage()
    c.save()
    return buf.getvalue()
