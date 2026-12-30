"""Render a stored invoice dict to PDF bytes."""
from io import BytesIO
from xml.sax.saxutils import escape

from reportlab.lib.colors import HexColor
from reportlab.lib.enums import TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table

from .invoice import fmt_date, money

INK, TEAL, GREY, RULE = map(HexColor, ("#0C1B23", "#12595F", "#5F6D73", "#D5DAD9"))
BODY = ParagraphStyle("body", fontName="Helvetica", fontSize=9.5, leading=14, textColor=INK)
RIGHT = ParagraphStyle("right", BODY, alignment=TA_RIGHT)
ADDRESS = ParagraphStyle("address", BODY, rightIndent=12)
SMALL = ParagraphStyle("small", BODY, fontSize=8, leading=11, textColor=GREY)
LABEL = ParagraphStyle("label", BODY, fontName="Helvetica-Bold", fontSize=8, textColor=TEAL)
LABEL_R = ParagraphStyle("label_r", LABEL, alignment=TA_RIGHT)
TITLE = ParagraphStyle("title", BODY, fontSize=22, leading=26, alignment=TA_RIGHT)
LOGO = ParagraphStyle("logo", BODY, fontName="Helvetica-Bold", fontSize=20, leading=26)


def _p(text, style=BODY):
    return Paragraph(escape(str(text)), style)


def _block(items, style=BODY):
    return Paragraph("<br/>".join(escape(str(i)) for i in items if i), style)


def render(inv: dict, sample: bool = False) -> bytes:
    out = BytesIO()
    doc = SimpleDocTemplate(
        out, pagesize=A4, leftMargin=20 * mm, rightMargin=20 * mm,
        topMargin=18 * mm, bottomMargin=18 * mm,
        title=f"Invoice {inv['number']}", author=inv["business"]["name"],
    )
    w = doc.width - 12  # the page frame pads 6pt each side
    b, c = inv["business"], inv["client"]
    flush = [("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
             ("VALIGN", (0, 0), (-1, -1), "TOP")]

    details = [("Invoice number", inv["number"]), ("Invoice date", fmt_date(inv["issued"])),
               ("Payment due", fmt_date(inv["due"]))]
    if c["purchase_order"]:
        details.append(("Your reference", c["purchase_order"]))
    details = Table([[_p(k, SMALL), _p(v, RIGHT)] for k, v in details],
                    colWidths=[w * 0.15, w * 0.21],
                    style=flush + [("TOPPADDING", (0, 0), (-1, -1), 1),
                                   ("BOTTOMPADDING", (0, 0), (-1, -1), 1)])

    items = [[_p("DESCRIPTION", LABEL), _p("QTY", LABEL_R), _p("UNIT PRICE", LABEL_R),
              _p("AMOUNT", LABEL_R)]]
    for line in inv["lines"]:
        items.append([_p(line["description"]), _p(line["quantity"], RIGHT),
                      _p(money(line["unit_price"]), RIGHT), _p(money(line["amount"]), RIGHT)])

    totals = []
    if b["vat_number"]:
        totals = [[_p("Subtotal excluding VAT"), _p(money(inv["net"]), RIGHT)],
                  [_p(f"VAT at {inv['vat_rate']}%"), _p(money(inv["vat"]), RIGHT)]]
    bold = ParagraphStyle("bold", BODY, fontName="Helvetica-Bold", fontSize=12)
    totals.append([_p("Total due", bold),
                   _p(money(inv["total"]), ParagraphStyle("bold_r", bold, alignment=TA_RIGHT))])

    legal = [b["name"]]
    if b["company_number"]:
        legal.append(f"Company number {b['company_number']}")
    if b["vat_number"]:
        legal.append(f"VAT number {b['vat_number']}")
    legal.append(b["contact_email"])

    title = "SAMPLE – NOT AN INVOICE" if sample else "VAT invoice" if b["vat_number"] else "Invoice"
    title_style = ParagraphStyle("sample", TITLE, fontSize=14) if sample else TITLE
    doc.build([
        Table([[Paragraph('<font color="#12595F">Tandem</font> '
                          '<font name="Helvetica" color="#5F6D73">OS</font>', LOGO),
                _p(title, title_style)]], colWidths=[w / 2, w / 2], style=flush),
        Spacer(1, 8 * mm),
        Table([[_p("FROM", LABEL), _p("BILL TO", LABEL), ""],
               [_block([b["name"], *b["address"]], ADDRESS), _block([c["name"], *c["address"]], ADDRESS), details]],
              colWidths=[w * 0.32, w * 0.32, w * 0.36], style=flush),
        Spacer(1, 10 * mm),
        Table(items, colWidths=[w * 0.52, w * 0.1, w * 0.19, w * 0.19], repeatRows=1,
              style=flush + [("LINEBELOW", (0, 0), (-1, 0), 1, TEAL),
                             ("LINEBELOW", (0, 1), (-1, -1), 0.5, RULE),
                             ("TOPPADDING", (0, 1), (-1, -1), 6),
                             ("BOTTOMPADDING", (0, 1), (-1, -1), 6)]),
        Spacer(1, 4 * mm),
        KeepTogether([
            Table(totals, colWidths=[w * 0.27, w * 0.19], hAlign="RIGHT",
                  style=flush + [("LINEABOVE", (0, -1), (-1, -1), 1, TEAL),
                                 ("TOPPADDING", (0, -1), (-1, -1), 6)]),
            Spacer(1, 12 * mm),
            _p("HOW TO PAY", LABEL),
            _block([f"Bank transfer to {b['bank_name']}", f"Sort code {b['sort_code']}",
                    f"Account number {b['account_number']}", f"Reference {inv['number']}"]),
            Spacer(1, 12 * mm),
            _p("  |  ".join(legal), SMALL),
        ]),
    ])
    return out.getvalue()
