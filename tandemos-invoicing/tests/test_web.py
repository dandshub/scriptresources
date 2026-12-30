import re
import time
from datetime import date, timedelta

import pytest
from test_invoicing import EXAMPLE, config_text, graph  # noqa: F401 (fixture)

from invoicing import invoice
from invoicing.config import load
from invoicing.store import Store
from invoicing.web import auth as auth_module
from invoicing.web.app import create_app
from invoicing.web.auth import Auth

PASSWORD = "correct horse"


class Browser:
    def __init__(self, app, address="192.168.1.20"):
        self.c = app.test_client()
        self.kw = {"base_url": "https://box", "environ_overrides": {"REMOTE_ADDR": address}}

    def get(self, url):
        return self.c.get(url, follow_redirects=True, **self.kw)

    def post(self, url, page="/", **data):
        found = re.search(r'name="csrf" value="([^"]+)"', self.get(page).text)
        return self.c.post(url, data={"csrf": found[1], **data}, follow_redirects=True, **self.kw)

    def login(self, password=PASSWORD):
        return self.post("/login", "/login", password=password)


@pytest.fixture
def site(tmp_path, graph, monkeypatch):  # noqa: F811
    monkeypatch.setenv("GRAPH_CLIENT_SECRET", "s")
    monkeypatch.setenv("INVOICING_LOGIN_URL", graph.url)
    monkeypatch.setenv("INVOICING_GRAPH_URL", graph.url)

    def make(text):
        (tmp_path / "config.toml").write_text(text)
        Auth(tmp_path).set_password(PASSWORD)
        app = create_app(tmp_path / "config.toml")
        browser = Browser(app)
        browser.app, browser.path = app, tmp_path / "config.toml"
        return browser
    return make


def due(days_ago=0, **kw):
    return config_text(first_invoice_date=(date.today() - timedelta(days_ago)).isoformat(), **kw)


def client_form(**changes):
    return {"name": "New Name", "address": "1 Road\nTown", "email_to": "a@example.com, b@example.com",
            "first_invoice_date": "2027-02-01", "interval_months": "1", "billing": "advance",
            "payment_terms_days": "14", "description": ["Sub", ""], "quantity": ["1", "1"],
            "unit_price": ["£1,250.50", ""], **changes}


@pytest.mark.parametrize("address,ok", [
    ("192.168.1.20", True), ("10.1.2.3", True), ("127.0.0.1", True),
    ("8.8.8.8", False), ("172.32.0.1", False), ("2001:db8::1", False)])
def test_only_private_addresses(site, address, ok):
    r = Browser(site(due()).app, address).c.get(
        "/login", base_url="https://box", environ_overrides={"REMOTE_ADDR": address},
        headers={"X-Forwarded-For": "192.168.1.5"})
    assert r.status_code == (200 if ok else 403)


def test_everything_needs_login(site):
    b = site(due())
    for rule in b.app.url_map.iter_rules():
        if rule.endpoint in ("login", "static", "asset"):
            continue
        url = re.sub(r"<[^>]+>", "x", rule.rule)
        if "GET" in rule.methods:
            r = b.c.get(url, **b.kw)
            assert r.status_code == 302 and r.location == "/login", url
        if "POST" in rule.methods:
            token = re.search(r'csrf" value="([^"]+)"', b.get("/login").text)[1]
            r = b.c.post(url, data={"csrf": token}, **b.kw)
            assert r.status_code == 302 and r.location == "/login", url


def test_csrf_token_is_required(site, graph):  # noqa: F811
    b = site(due())
    b.login()
    b.c.post("/approve", data={"client": "client-1", "start": date.today().isoformat()}, **b.kw)
    assert graph.sent == []


def test_wrong_passwords_lock_out_for_a_minute(site, monkeypatch):
    b = site(due())
    for _ in range(5):
        assert "not right" in b.login("nope").text
    assert "Too many attempts" in b.login().text
    later = time.monotonic() + 61
    monkeypatch.setattr(auth_module.time, "monotonic", lambda: later)
    assert "Owed to you" in b.login().text


def test_password_change_signs_out_others(site):
    a = site(due())
    b = Browser(a.app)
    a.login(), b.login()
    assert "Password changed" in a.post("/password", current=PASSWORD, new="another password").text
    assert "Owed to you" in a.get("/").text
    assert "Sign in" in b.get("/").text


def test_setup_from_scratch_then_start(site, graph):  # noqa: F811
    b = site(EXAMPLE.replace("[business]", '[business]\nvat_number = "CHANGEME"'))  # as first shipped
    assert "Finish setting up" in b.login().text
    r = b.post("/settings", **{
        "business.name": 'Me "Quoted" Ltd', "business.address": "1 Road\nTown",
        "business.contact_email": "me@example.com", "business.bank_name": "Me",
        "business.sort_code": "00-00-00", "business.account_number": "1",
        "settings.alert_to": "owner@example.com", "graph.sender": "bill@example.com",
        "graph.tenant_id": "t", "graph.client_id": "c",
        "email.subject": "Invoice {number}", "email.body": "Hi\r\n\r\n{total}"})
    assert "Saved" in r.text and "Finish setting up" in b.get("/").text
    r = b.post("/clients/client-1", **client_form(first_invoice_date=date.today().isoformat()))
    assert "Saved" in r.text
    cfg = load(b.path)
    assert cfg.business.name == 'Me "Quoted" Ltd' and cfg.email.body.startswith("Hi\n\n")
    assert cfg.clients[0].email_to == ["a@example.com", "b@example.com"]
    assert str(cfg.clients[0].lines[0].unit_price) == "1250.50" and not cfg.clients[0].enabled
    page = b.get("/clients/client-1").text
    assert 'value="1"' in page and 'value="1250.50"' in page
    c = cfg.clients[0]
    day = c.first_invoice_date
    assert invoice.build(cfg, c, "N", day, day, day)["lines"][0]["quantity"] == "1"
    assert "Test invoice sent to owner@example.com" in b.post("/clients/client-1/test").text
    assert b.get("/clients/client-1/preview.pdf").data.startswith(b"%PDF")
    assert "is live" in b.post("/clients/client-1/start").text
    assert "Due now" in b.get("/").text
    assert "Saved" in b.post("/clients/new", **client_form(name="Second")).text
    assert [(c.id, c.enabled) for c in load(b.path).clients] == [
        ("client-1", True), ("client-2", False)]


def test_bad_edits_leave_config_alone(site):
    b = site(due())
    b.login()
    before = b.path.read_text()
    for change in ({"name": ""}, {"email_to": "nope"}, {"unit_price": ["abc", ""]},
                   {"unit_price": ["NaN", ""]}, {"unit_price": ["1.005", ""]},
                   {"first_invoice_date": ""}, {"interval_months": "0"}, {"address": ""}):
        r = b.post("/clients/client-1", **client_form(**change))
        assert 'class="notice bad"' in r.text and "Sub" in r.text, change
    assert b.path.read_text() == before


def test_late_invoice_needs_approval_then_paid(site, graph):  # noqa: F811
    b = site(due(days_ago=20))
    assert "has not been sent" in b.login().text
    start = (date.today() - timedelta(20)).isoformat()
    assert "TOS-0001: sent to" in b.post("/approve", client="client-1", start=start).text
    assert len(graph.sent) == 1
    b.post("/approve", client="client-1", start=start)
    assert len(graph.sent) == 1
    assert b.get("/invoices/TOS-0001.pdf").data.startswith(b"%PDF")
    assert "marked as paid" in b.post("/invoices/TOS-0001/paid", on="2027-01-05").text
    assert "5 January 2027" in b.get("/").text
    assert "no longer" in b.post("/invoices/TOS-0001/unpaid").text
    assert b.get("/invoices/NOPE.pdf").status_code == 404


def test_unclear_send_can_be_settled(site, graph):  # noqa: F811
    b = site(due())
    b.login()
    graph.on_send = lambda m: "drop-sent"
    b.post("/approve", client="client-1", start=date.today().isoformat())
    graph.on_send = None
    graph.messages.clear()
    assert "cannot tell whether" in b.post("/invoices/TOS-0001/send").text
    assert "Send a fresh copy" in b.get("/").text and len(graph.sent) == 1
    assert "recorded as sent" in b.post("/invoices/TOS-0001/arrived").text
    assert "already been sent" in b.post("/invoices/TOS-0001/resend").text
    assert len(graph.sent) == 1


def test_paused_client_is_not_sent_to(site, graph):  # noqa: F811
    b = site(due())
    b.login()
    graph.on_send = lambda m: 403
    b.post("/approve", client="client-1", start=date.today().isoformat())
    b.post("/clients/client-1/pause")
    graph.on_send = None
    assert "is paused" in b.post("/invoices/TOS-0001/send").text
    assert graph.sent == []


def test_old_ledger_is_upgraded(tmp_path):
    s = Store(tmp_path)
    s.db.execute("ALTER TABLE invoices DROP COLUMN error")
    s.db.commit()
    s.close()
    d = date(2027, 1, 1)
    s = Store(tmp_path)
    s.issue("a", "X", 1, d, d, lambda n: ({}, b""))
    s.update(1, "error", "x")
    assert s.get("X0001")["error"] == "x"
