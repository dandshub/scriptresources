"""Load and validate config.toml. Anything doubtful is an error, not a guess."""
import os
import re
import tomllib
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path

EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
TEMPLATE_FIELDS = {"number", "period", "total", "due_date", "client", "business"}


class ConfigError(Exception):
    pass


class Incomplete(ConfigError):
    """Valid so far, but CHANGEME placeholders remain."""

    def __init__(self, fields):
        super().__init__("still to fill in: " + ", ".join(fields))
        self.fields = fields


@dataclass(frozen=True)
class Line:
    description: str
    quantity: Decimal
    unit_price: Decimal


@dataclass(frozen=True)
class Client:
    id: str
    name: str
    address: list[str]
    email_to: list[str]
    first_invoice_date: date
    lines: list[Line]
    enabled: bool = False
    email_cc: list[str] = field(default_factory=list)
    interval_months: int = 1
    billing: str = "advance"
    payment_terms_days: int = 14
    purchase_order: str = ""


@dataclass(frozen=True)
class Business:
    name: str
    address: list[str]
    contact_email: str
    bank_name: str
    sort_code: str
    account_number: str
    company_number: str = ""
    vat_number: str = ""
    vat_rate: Decimal = Decimal(20)


@dataclass(frozen=True)
class Graph:
    tenant_id: str
    client_id: str
    sender: str


@dataclass(frozen=True)
class Settings:
    alert_to: str
    invoice_prefix: str = "TOS-"
    first_number: int = 1
    max_late_days: int = 7
    timezone: str = "Europe/London"
    data_dir: str = "data"
    bcc: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Email:
    subject: str
    body: str


@dataclass(frozen=True)
class Config:
    settings: Settings
    business: Business
    graph: Graph
    email: Email
    clients: list[Client]
    data_dir: Path


def _build(cls, table, where):
    if not isinstance(table, dict):
        raise ConfigError(f"[{where}] is missing")
    try:
        return cls(**table)
    except TypeError as e:  # unknown or missing key
        raise ConfigError(f"[{where}] {str(e).split('() ')[-1]}") from None


def _placeholders(value, path=""):
    if isinstance(value, dict):
        for k, v in value.items():
            yield from _placeholders(v, f"{path}.{k}" if path else k)
    elif isinstance(value, list):
        for i, v in enumerate(value):
            yield from _placeholders(v, f"{path}[{i}]")
    elif isinstance(value, str) and "CHANGEME" in value:
        yield path


def _number(value, where):
    if isinstance(value, bool) or not isinstance(value, (int, Decimal)):
        raise ConfigError(f"{where} must be a plain number, e.g. 250.00")
    return Decimal(value)


def _whole(value, minimum, where):
    if type(value) is not int or value < minimum:
        raise ConfigError(f"{where} must be a whole number, {minimum} or more")


def _emails(values, where):
    if not isinstance(values, list) or not all(
        isinstance(v, str) and EMAIL.fullmatch(v) for v in values
    ):
        raise ConfigError(f"{where} must be a list of email addresses")


def read(path) -> dict:
    path = Path(path)
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"), parse_float=Decimal)
    except FileNotFoundError:
        raise ConfigError(f"{path} not found: copy config.example.toml to it") from None
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{path}: {e}") from None


def load(path) -> Config:
    return parse(read(path), Path(path).resolve().parent)


def parse(raw: dict, base_dir: Path) -> Config:
    unfilled = list(_placeholders(raw))
    if unfilled:
        raise Incomplete(unfilled)

    settings = _build(Settings, raw.get("settings"), "settings")
    _emails([settings.alert_to], "settings.alert_to")
    _emails(settings.bcc, "settings.bcc")
    _whole(settings.first_number, 1, "settings.first_number")
    _whole(settings.max_late_days, 0, "settings.max_late_days")

    business = _build(Business, raw.get("business"), "business")
    rate = _number(business.vat_rate, "business.vat_rate")
    if not 0 <= rate <= 100 or 0 < rate < 1:
        raise ConfigError("business.vat_rate is a percentage, e.g. 20")

    graph = _build(Graph, raw.get("graph"), "graph")
    _emails([graph.sender], "graph.sender")

    email = _build(Email, raw.get("email"), "email")
    for name in ("subject", "body"):
        try:
            getattr(email, name).format(**dict.fromkeys(TEMPLATE_FIELDS, "x"))
        except (KeyError, IndexError, ValueError) as e:
            raise ConfigError(f"email.{name}: bad placeholder {e}") from None

    clients = []
    for i, table in enumerate(raw.get("clients", [])):
        where = f"clients[{i}]"
        table = dict(table)
        lines = []
        for j, entry in enumerate(table.get("lines", [])):
            line = _build(Line, {"quantity": 1, **entry}, f"{where}.lines[{j}]")
            quantity = _number(line.quantity, f"{where}.lines[{j}].quantity")
            price = _number(line.unit_price, f"{where}.lines[{j}].unit_price")
            if price != round(price, 2):
                raise ConfigError(f"{where}.lines[{j}].unit_price has fractions of a penny")
            lines.append(Line(line.description, quantity, price))
        table["lines"] = lines
        c = _build(Client, table, where)
        if sum(x.quantity * x.unit_price for x in lines) <= 0:
            raise ConfigError(f"{where} has nothing to charge for")
        _emails(c.email_to, f"{where}.email_to")
        _emails(c.email_cc, f"{where}.email_cc")
        if not c.email_to:
            raise ConfigError(f"{where}.email_to is empty")
        if type(c.first_invoice_date) is not date:
            raise ConfigError(f"{where}.first_invoice_date must be a date: 2027-02-01, no quotes")
        if type(c.enabled) is not bool:
            raise ConfigError(f"{where}.enabled must be true or false")
        if c.billing not in ("advance", "arrears"):
            raise ConfigError(f'{where}.billing must be "advance" or "arrears"')
        _whole(c.interval_months, 1, f"{where}.interval_months")
        _whole(c.payment_terms_days, 0, f"{where}.payment_terms_days")
        clients.append(c)
    if not clients:
        raise ConfigError("no [[clients]] defined")
    if len({c.id for c in clients}) != len(clients):
        raise ConfigError("client ids must be unique")

    return Config(settings, business, graph, email, clients,
                  Path(os.environ.get("INVOICING_DATA") or base_dir / settings.data_dir))
