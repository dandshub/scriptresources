"""Turn the config into form values and back."""
import re
from datetime import date
from decimal import Decimal, InvalidOperation

from ..config import ConfigError

BLANK = "CHANGEME"

# name, label, kind, required, hint
BUSINESS = [
    ("name", "Business name", "text", True, "The legal name that issues the invoice"),
    ("address", "Address", "lines", True, "One line per row"),
    ("contact_email", "Contact email", "email", True, "Printed on the invoice"),
    ("company_number", "Company number", "text", False, "Leave empty if not a limited company"),
    ("bank_name", "Account name", "text", True, "Name on the bank account"),
    ("sort_code", "Sort code", "text", True, ""),
    ("account_number", "Account number", "text", True, ""),
]
SETTINGS = [
    ("alert_to", "Your email", "email", True, "Problems and test invoices go here"),
    ("bcc", "Copy every invoice to", "emails", False, "Optional. One address per row"),
]
GRAPH = [
    ("sender", "Send from", "email", True, "The Microsoft 365 mailbox invoices come from"),
    ("tenant_id", "Tenant ID", "text", True, "From the Entra app registration"),
    ("client_id", "Client ID", "text", True, "From the Entra app registration"),
]
EMAIL = [
    ("subject", "Subject", "text", True, ""),
    ("body", "Message", "body", True, "You can use {number}, {period}, {total}, {due_date}, "
                                      "{client} and {business}"),
]
SECTIONS = [("business", "Your business", BUSINESS), ("settings", "Notifications", SETTINGS),
            ("graph", "Microsoft 365", GRAPH), ("email", "Invoice email", EMAIL)]
CLIENT = [
    ("name", "Client name", "text", True, "The legal name to bill"),
    ("address", "Address", "lines", True, "One line per row"),
    ("email_to", "Send invoices to", "emails", True, "One address per row"),
    ("email_cc", "Copy to", "emails", False, "Optional. One address per row"),
    ("purchase_order", "Their reference", "text", False,
     "Optional, e.g. a purchase order number"),
]
INTERVALS = {1: "Every month", 3: "Every 3 months", 6: "Every 6 months", 12: "Every year"}


def shown(value) -> str:
    """A config value as form text, with placeholders shown as empty."""
    if isinstance(value, list):
        return "\n".join(v for v in value if BLANK not in str(v))
    value = "" if value is None else str(value)
    return "" if BLANK in value else value.strip("\n")


def price(value) -> str:
    return f"{value:.2f}" if isinstance(value, (int, Decimal)) else shown(value)


def collect(form, fields, prefix=""):
    out = {}
    for name, _, kind, required, _ in fields:
        text = form.get(prefix + name, "").replace("\r\n", "\n").strip()
        if kind in ("lines", "emails"):
            split = r"\n" if kind == "lines" else r"[\s,;]+"
            value = [v.strip() for v in re.split(split, text) if v.strip()]
            out[name] = value or ([BLANK] if required else [])
        else:
            out[name] = text or (BLANK if required else "")
    return out


def _whole(form, name, label):
    try:
        return int(form.get(name, ""))
    except ValueError:
        raise ConfigError(f"{label} must be a whole number") from None


def collect_client(form):
    out = collect(form, CLIENT)
    try:
        out["first_invoice_date"] = date.fromisoformat(form.get("first_invoice_date", ""))
    except ValueError:
        raise ConfigError("Choose a first invoice date") from None
    out["interval_months"] = _whole(form, "interval_months", "Billing interval")
    out["payment_terms_days"] = _whole(form, "payment_terms_days", "Days to pay")
    out["billing"] = form.get("billing", "")
    lines = []
    for description, quantity, price in zip(
            form.getlist("description"), form.getlist("quantity"), form.getlist("unit_price")):
        description, price = description.strip(), price.strip().lstrip("£").replace(",", "")
        if not description and not price:
            continue
        if not description:
            raise ConfigError("Every invoice line needs a description")
        try:
            quantity = Decimal(quantity.strip() or "1")
            price = Decimal(price) if price else BLANK
            if not quantity.is_finite() or (price != BLANK and not price.is_finite()):
                raise InvalidOperation
        except InvalidOperation:
            raise ConfigError(f"“{description}” needs plain numbers for quantity and price") from None
        lines.append({"description": description, "quantity": quantity, "unit_price": price})
    if not lines:
        raise ConfigError("Add at least one invoice line")
    out["lines"] = lines
    return out
