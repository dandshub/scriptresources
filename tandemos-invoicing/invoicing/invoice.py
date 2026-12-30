"""Billing dates, invoice contents and arithmetic. No I/O."""
import calendar
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

PENNY = Decimal("0.01")


def add_months(d: date, months: int) -> date:
    """Same day of the month, or the last day where the month is shorter."""
    years, month0 = divmod(d.month - 1 + months, 12)
    year, month = d.year + years, month0 + 1
    return date(year, month, min(d.day, calendar.monthrange(year, month)[1]))


def billing_dates(client, today: date):
    """Yield (scheduled date, period start, period end) up to today.

    Always counted from the first date, so 31 Jan -> 28 Feb -> 31 Mar.
    """
    step, n = client.interval_months, 0
    while (when := add_months(client.first_invoice_date, n * step)) <= today:
        shift = 0 if client.billing == "advance" else -1
        start = add_months(client.first_invoice_date, (n + shift) * step)
        following = add_months(client.first_invoice_date, (n + shift + 1) * step)
        yield when, start, following - timedelta(days=1)
        n += 1


def fmt_date(d) -> str:
    d = date.fromisoformat(d) if isinstance(d, str) else d
    return f"{d.day} {d:%B %Y}"


def fmt_period(start, end) -> str:
    return f"{fmt_date(start)} to {fmt_date(end)}"


def money(value) -> str:
    value = Decimal(value)
    return f"{'-' if value < 0 else ''}£{abs(value):,.2f}"


def plain(value) -> str:
    """A quantity without trailing zeros: 1.0 -> 1, 2.50 -> 2.5."""
    text = f"{value:f}" if isinstance(value, Decimal) else str(value)
    return text.rstrip("0").rstrip(".") if "." in text else text


def _penny(value: Decimal) -> Decimal:
    return value.quantize(PENNY, rounding=ROUND_HALF_UP)


def build(cfg, client, number, issued: date, start: date, end: date) -> dict:
    """Everything printed on the invoice, as plain JSON-safe values.

    This is stored, so later config changes never alter an issued invoice.
    """
    period = fmt_period(start, end)
    lines, net = [], Decimal(0)
    for line in client.lines:
        amount = _penny(line.quantity * line.unit_price)
        net += amount
        lines.append({
            "description": line.description.replace("{period}", period),
            "quantity": plain(line.quantity),
            "unit_price": str(line.unit_price),
            "amount": str(amount),
        })
    b = cfg.business
    # Only a VAT-registered business may charge VAT.
    vat = _penny(net * Decimal(b.vat_rate) / 100) if b.vat_number else Decimal(0)
    return {
        "number": number,
        "issued": issued.isoformat(),
        "due": (issued + timedelta(days=client.payment_terms_days)).isoformat(),
        "period_start": start.isoformat(),
        "period_end": end.isoformat(),
        "period": period,
        "client": {"name": client.name, "address": client.address,
                   "purchase_order": client.purchase_order},
        "business": {
            "name": b.name, "address": b.address, "contact_email": b.contact_email,
            "company_number": b.company_number, "vat_number": b.vat_number,
            "bank_name": b.bank_name, "sort_code": b.sort_code,
            "account_number": b.account_number,
        },
        "lines": lines,
        "net": str(_penny(net)),
        "vat_rate": str(b.vat_rate),
        "vat": str(vat),
        "total": str(_penny(net + vat)),
    }


def email_text(cfg, inv: dict) -> tuple[str, str]:
    values = {
        "number": inv["number"], "period": inv["period"], "total": money(inv["total"]),
        "due_date": fmt_date(inv["due"]), "client": inv["client"]["name"],
        "business": inv["business"]["name"],
    }
    return cfg.email.subject.format(**values), cfg.email.body.format(**values)
