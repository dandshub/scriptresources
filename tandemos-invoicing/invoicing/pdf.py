"""Render a stored invoice dict to PDF bytes, in Tandem OS branding.

Brand rules (from the website): ink wordmark, amber only on the logo's overlap,
Newsreader for headings, Archivo for text, JetBrains Mono for labels and figures.
"""
from io import BytesIO
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.lib.colors import HexColor
from reportlab.lib.enums import TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Flowable, KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table

from .invoice import fmt_date, money

ASSETS = Path(__file__).parent / "assets"
SANS, SANS_BOLD, SERIF, MONO, MONO_BOLD = FONTS = (
    "Archivo-Regular", "Archivo-SemiBold", "Newsreader-Medium",
    "JetBrainsMono-Regular", "JetBrainsMono-SemiBold")
for _font in FONTS:
    pdfmetrics.registerFont(TTFont(_font, str(ASSETS / f"{_font}.ttf")))

INK, TEAL, AMBER, MUTED, SUBTLE, RULE, PANEL = map(HexColor, (
    "#0C1B23", "#12595F", "#C8713C", "#46555A", "#69787C", "#DCDED4", "#EDEEEA"))

BODY = ParagraphStyle("body", fontName=SANS, fontSize=9.5, leading=14, textColor=INK)
ADDRESS = ParagraphStyle("address", BODY, rightIndent=12)
FIGURE = ParagraphStyle("figure", BODY, fontName=MONO, fontSize=9, alignment=TA_RIGHT)
SMALL = ParagraphStyle("small", BODY, textColor=SUBTLE, fontSize=8.5)
TITLE = ParagraphStyle("title", BODY, fontName=SERIF, fontSize=28, leading=30, alignment=TA_RIGHT)
TOTAL = ParagraphStyle("total", BODY, fontName=SANS_BOLD, fontSize=11, leading=16)
TOTAL_FIGURE = ParagraphStyle("total_figure", TOTAL, fontName=MONO_BOLD, fontSize=13,
                              textColor=TEAL, alignment=TA_RIGHT)


class Label(Flowable):
    """The website's "eyebrow": small, spaced, upper-case teal mono."""

    def __init__(self, text, right=False):
        super().__init__()
        self.text, self.right = text.upper(), right

    def wrap(self, width, _height):
        self.width = width
        return width, 12

    def draw(self):
        size, spacing = 7, 1
        x = 0
        if self.right:
            x = self.width - pdfmetrics.stringWidth(self.text, MONO_BOLD, size) \
                - spacing * (len(self.text) - 1)
        t = self.canv.beginText(x, 3)
        t.setFont(MONO_BOLD, size)
        t.setCharSpace(spacing)
        t.setFillColor(TEAL)
        t.textOut(self.text)
        t.setCharSpace(0)
        self.canv.drawText(t)


class Brand(Flowable):
    """Logo mark and wordmark, from the website's inline SVG."""
    MARK = ((8.5, 6, 6.4, 20, TEAL), (8.5, 6, 13.5, 6.4, TEAL), (15.6, 12.4, 6.4, 5.6, AMBER))

    def wrap(self, width, _height):
        return width, 30

    def draw(self):
        c = self.canv
        c.saveState()
        c.translate(-8.5 * 1.3, 0)  # align the mark itself, not its margin, to the text
        c.scale(1.3, 1.3)
        for x, y, w, h, colour in self.MARK:  # SVG y runs downwards
            c.setFillColor(colour)
            c.roundRect(x, 27 - y - h, w, h, 1.4, stroke=0, fill=1)
        c.restoreState()
        size, x = 21, 27
        for text, font, colour in (("Tandem", SANS_BOLD, INK), ("OS", SANS, SUBTLE)):
            t = c.beginText(x, 7)
            t.setFont(font, size)
            t.setCharSpace(-0.03 * size)
            t.setFillColor(colour)
            t.textOut(text)
            t.setCharSpace(0)
            c.drawText(t)
            x += pdfmetrics.stringWidth(text, font, size) - 0.03 * size * len(text) + 0.28 * size


def _p(text, style=BODY):
    return Paragraph(escape(str(text)), style)


def _block(items, style=BODY):
    return Paragraph("<br/>".join(escape(str(i)) for i in items if i), style)


def render(inv: dict, sample: bool = False) -> bytes:
    out = BytesIO()
    doc = SimpleDocTemplate(
        out, pagesize=A4, leftMargin=20 * mm, rightMargin=20 * mm,
        topMargin=18 * mm, bottomMargin=26 * mm,
        title=f"Invoice {inv['number']}", author=inv["business"]["name"],
    )
    w = doc.width - 12  # the page frame pads 6pt each side
    b, c = inv["business"], inv["client"]
    vat = bool(b["vat_number"])
    flush = [("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
             ("VALIGN", (0, 0), (-1, -1), "TOP")]

    details = [("Invoice no.", inv["number"]), ("Invoice date", fmt_date(inv["issued"])),
               ("Payment due", fmt_date(inv["due"]))]
    if c["purchase_order"]:
        details.append(("Your reference", c["purchase_order"]))
    details = Table([[_p(k, SMALL), _p(v, FIGURE)] for k, v in details],
                    colWidths=[w * 0.13, w * 0.25],
                    style=flush + [("TOPPADDING", (0, 0), (-1, -1), 0),
                                   ("BOTTOMPADDING", (0, 0), (-1, -1), 1)])

    items = [[Label("Description"), Label("Qty", True), Label("Unit price", True),
              Label("Amount", True)]]
    for line in inv["lines"]:
        items.append([_p(line["description"]), _p(line["quantity"], FIGURE),
                      _p(money(line["unit_price"]), FIGURE), _p(money(line["amount"]), FIGURE)])

    totals = []
    if vat:
        totals = [[_p("Subtotal excluding VAT"), _p(money(inv["net"]), FIGURE)],
                  [_p(f"VAT at {inv['vat_rate']}%"), _p(money(inv["vat"]), FIGURE)]]
    totals.append([_p("Total due", TOTAL), _p(money(inv["total"]), TOTAL_FIGURE)])

    legal = [b["name"]]
    if b["company_number"]:
        legal.append(f"Company number {b['company_number']}")
    if vat:
        legal.append(f"VAT number {b['vat_number']}")
    legal.append(b["contact_email"])
    footer = _p("   ·   ".join(legal), SMALL)

    def draw_footer(canvas, _doc):
        x, y = doc.leftMargin + 6, 17 * mm
        canvas.setStrokeColor(RULE)
        canvas.line(x, y, x + w, y)
        _, height = footer.wrap(w, 20 * mm)
        footer.drawOn(canvas, x, y - 5 - height)

    title = "Sample, not an invoice" if sample else "VAT invoice" if vat else "Invoice"
    title_style = ParagraphStyle("sample", TITLE, fontSize=18) if sample else TITLE
    payment = [("Account name", b["bank_name"]), ("Sort code", b["sort_code"]),
               ("Account number", b["account_number"]), ("Reference", inv["number"])]
    doc.build([
        Table([[Brand(), _p(title, title_style)]], colWidths=[w / 2, w / 2], style=flush),
        Spacer(1, 12 * mm),
        Table([[Label("From"), Label("Bill to"), Label("Details")],
               [_block([b["name"], *b["address"]], ADDRESS),
                _block([c["name"], *c["address"]], ADDRESS), details]],
              colWidths=[w * 0.31, w * 0.31, w * 0.38], style=flush),
        Spacer(1, 12 * mm),
        Table(items, colWidths=[w * 0.52, w * 0.1, w * 0.19, w * 0.19], repeatRows=1,
              style=flush + [("LINEBELOW", (0, 0), (-1, 0), 1, TEAL),
                             ("LINEBELOW", (0, 1), (-1, -1), 0.5, RULE),
                             ("TOPPADDING", (0, 1), (-1, -1), 8),
                             ("BOTTOMPADDING", (0, 1), (-1, -1), 8)]),
        Spacer(1, 6 * mm),
        KeepTogether([
            Table(totals, colWidths=[w * 0.27, w * 0.23], hAlign="RIGHT",
                  style=[("BACKGROUND", (0, 0), (-1, -1), PANEL),
                         ("ROUNDEDCORNERS", [6, 6, 6, 6]),
                         ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                         ("LEFTPADDING", (0, 0), (-1, -1), 12),
                         ("RIGHTPADDING", (0, 0), (-1, -1), 12),
                         ("TOPPADDING", (0, 0), (-1, -1), 8),
                         ("BOTTOMPADDING", (0, 0), (-1, -1), 8)]),
            Spacer(1, 12 * mm),
            Label("How to pay"),
            Spacer(1, 1 * mm),
            _p(f"Please pay by bank transfer by {fmt_date(inv['due'])}."),
            Spacer(1, 2 * mm),
            Table([[_p(k, SMALL), _p(v)] for k, v in payment],
                  colWidths=[w * 0.18, w * 0.5], hAlign="LEFT",
                  style=flush + [("TOPPADDING", (0, 0), (-1, -1), 0),
                                 ("BOTTOMPADDING", (0, 0), (-1, -1), 1)]),
        ]),
    ], onFirstPage=draw_footer, onLaterPages=draw_footer)
    return out.getvalue()
