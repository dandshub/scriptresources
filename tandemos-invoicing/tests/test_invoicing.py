import base64
import json
import re
import sqlite3
import threading
from datetime import date
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from invoicing import cli, email_html, invoice, runner
from invoicing.config import ConfigError, load
from invoicing.graph import Mailer
from invoicing.store import Busy, Store

EXAMPLE = (Path(__file__).parent.parent / "config.example.toml").read_text()


def config_text(**changes):
    text = EXAMPLE.replace('unit_price = "CHANGEME"', "unit_price = 249.99")
    text = text.replace("CHANGEME@", "owner@", 1).replace("CHANGEME@", "x@")
    text = text.replace('email_to = ["x@', 'email_to = ["client@')
    text = text.replace("enabled = false", "enabled = true").replace("CHANGEME", "Test")
    for key, value in changes.items():
        text, n = re.subn(rf"(?m)^{key} = \S+", f"{key} = {value}", text)
        assert n == 1, key
    return text


@pytest.fixture
def make_cfg(tmp_path):
    def make(**changes):
        path = tmp_path / "config.toml"
        path.write_text(config_text(**changes))
        return load(path)
    return make


class FakeGraph:
    """A real HTTP server behaving like Graph's token and message endpoints."""

    def __init__(self):
        self.messages, self.sent, self.on_send = {}, [], None
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def reply(self, status, body=None):
                data = json.dumps(body).encode() if body is not None else b""
                self.send_response(status)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def handle_any(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                if self.path.endswith("/oauth2/v2.0/token"):
                    return self.reply(200, {"access_token": "tok"})
                assert self.headers["Authorization"] == "Bearer tok"
                assert self.headers["Prefer"] == 'IdType="ImmutableId"'
                if self.command == "POST" and self.path.endswith("/messages"):
                    mid = f"id/{len(fake.messages)}="
                    fake.messages[mid] = {**json.loads(raw), "isDraft": True}
                    return self.reply(201, {"id": mid})
                mid = re.search(r"/messages/([^/?]+)", self.path)[1]
                mid = mid.replace("%2F", "/").replace("%3D", "=")
                if mid not in fake.messages:
                    return self.reply(404, {"error": {"code": "NotFound", "message": "gone"}})
                if self.command == "GET":
                    return self.reply(200, {"isDraft": fake.messages[mid]["isDraft"]})
                if self.command == "DELETE":
                    del fake.messages[mid]
                    return self.reply(204)
                action = fake.on_send(fake.messages[mid]) if fake.on_send else "ok"
                if isinstance(action, int):
                    return self.reply(action, {"error": {"code": "Nope", "message": "refused"}})
                if action != "drop-unsent":
                    fake.messages[mid]["isDraft"] = False
                    fake.sent.append(fake.messages[mid])
                if action.startswith("drop"):
                    self.close_connection = True
                    return self.connection.close()
                self.reply(202)

            do_GET = do_POST = do_DELETE = handle_any

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.server.handle_error = lambda *_: None
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def to(self, who):
        return [m for m in self.sent if m["toRecipients"][0]["emailAddress"]["address"]
                == f"{who}@example.com"]


@pytest.fixture
def graph():
    g = FakeGraph()
    yield g
    g.server.shutdown()
    g.server.server_close()


def run(cfg, graph, today, **kw):
    store = Store(cfg.data_dir)
    mailer = Mailer(cfg.graph, "s", graph.url, graph.url)
    problems = runner.run(cfg, store, mailer, today, log=lambda *_: None, **kw)
    runner.alert(cfg, store, mailer, problems, log=lambda *_: None)
    return store, problems


def client_only(outcome):
    return lambda m: (outcome if m["toRecipients"][0]["emailAddress"]["address"]
                      == "client@example.com" else "ok")


# --- dates and money

def test_month_ends_do_not_drift(make_cfg):
    c = make_cfg(first_invoice_date="2027-01-31").clients[0]
    got = [d for d, _, _ in invoice.billing_dates(c, date(2027, 4, 30))]
    assert got == [date(2027, 1, 31), date(2027, 2, 28), date(2027, 3, 31), date(2027, 4, 30)]


def test_arrears_covers_previous_period(make_cfg):
    c = make_cfg(billing='"arrears"', interval_months=3).clients[0]
    assert list(invoice.billing_dates(c, date(2027, 2, 1))) == [
        (date(2027, 2, 1), date(2026, 11, 1), date(2027, 1, 31))]


def test_vat_only_when_registered(make_cfg, tmp_path):
    def total(cfg):
        i = invoice.build(cfg, cfg.clients[0], "N", *[date(2027, 2, 1)] * 3)
        return i["net"], i["vat"], i["total"]
    assert total(make_cfg()) == ("249.99", "0", "249.99")
    (tmp_path / "vat.toml").write_text(
        config_text().replace("[business]", '[business]\nvat_number = "GB1"'))
    assert total(load(tmp_path / "vat.toml")) == ("249.99", "50.00", "299.99")


# --- config

def test_untouched_example_is_refused(tmp_path):
    (tmp_path / "c.toml").write_text(EXAMPLE)
    with pytest.raises(ConfigError, match="still to fill in"):
        load(tmp_path / "c.toml")


@pytest.mark.parametrize("bad", [
    {"unit_price": '"250"'}, {"unit_price": 0}, {"unit_price": 1.005}, 
    {"interval_months": 0}, {"first_invoice_date": '"2027-02-01"'}, {"enabled": '"false"'},
    {"billing": '"monthly"'},
])
def test_bad_values_are_refused(make_cfg, bad):
    with pytest.raises(ConfigError):
        make_cfg(**bad)


# --- schedule and sending

def test_sends_once_per_period(make_cfg, graph):
    cfg = make_cfg()
    run(cfg, graph, date(2027, 1, 31))
    assert graph.sent == []
    for day in (1, 1, 2, 28):
        run(cfg, graph, date(2027, 2, day))
    assert len(graph.sent) == 1
    store, problems = run(cfg, graph, date(2027, 3, 1))
    assert problems == [] and [r["number"] for r in store.all()] == ["TOS-0001", "TOS-0002"]
    m = graph.sent[0]
    assert m["subject"] == "Invoice TOS-0001 for Tandem OS"
    assert "£249.99" in m["body"]["content"] and "15 February 2027" in m["body"]["content"]
    assert [a["name"] for a in m["attachments"]] == ["Invoice TOS-0001.pdf", "tandemos-logo.png"]
    pdf = base64.b64decode(m["attachments"][0]["contentBytes"])
    assert pdf.startswith(b"%PDF") and pdf == store.all()[0]["pdf"]


def test_email_escapes_text():
    html = email_html.wrap("Smith & <Co>\nline two\n\nnext")
    assert "Smith &amp; &lt;Co&gt;<br>line two</p>" in html
    assert f"cid:{email_html.LOGO_CID}" in html


def test_disabled_client_gets_nothing(make_cfg, graph):
    store, _ = run(make_cfg(enabled="false"), graph, date(2027, 2, 1))
    assert store.all() == [] and graph.messages == {}


def test_lost_reply_after_send_does_not_send_twice(make_cfg, graph):
    cfg = make_cfg()
    graph.on_send = client_only("drop-sent")
    store, problems = run(cfg, graph, date(2027, 2, 1))
    assert len(problems) == 1 and store.all()[0]["sent_at"] is None
    graph.on_send = None
    store, problems = run(cfg, graph, date(2027, 2, 1))
    assert problems == [] and store.all()[0]["sent_at"]
    assert len(graph.to("client")) == 1


def test_lost_request_is_retried(make_cfg, graph):
    cfg = make_cfg()
    graph.on_send = client_only("drop-unsent")
    run(cfg, graph, date(2027, 2, 1))
    graph.on_send = None
    run(cfg, graph, date(2027, 2, 1))
    assert len(graph.to("client")) == 1


def test_refusal_alerts_once_a_day_then_recovers(make_cfg, graph):
    cfg = make_cfg()
    graph.on_send = client_only(403)
    for day in (1, 1, 2):
        run(cfg, graph, date(2027, 2, day))
    assert len(graph.to("owner")) == 2 and graph.to("client") == []
    graph.on_send = None
    store, _ = run(cfg, graph, date(2027, 2, 2))
    assert len(graph.to("client")) == 1 and len(store.all()) == 1


def test_vanished_message_is_not_resent(make_cfg, graph):
    cfg = make_cfg()
    graph.on_send = client_only("drop-sent")
    run(cfg, graph, date(2027, 2, 1))
    graph.on_send = None
    graph.messages.clear()
    _, problems = run(cfg, graph, date(2027, 2, 1))
    assert "cannot tell" in problems[0][1] and len(graph.to("client")) == 1


def test_long_missed_invoices_wait_for_approval(make_cfg, graph):
    cfg = make_cfg()
    store, problems = run(cfg, graph, date(2027, 4, 1))
    assert len(problems) == 2 and len(store.all()) == 1
    store, problems = run(cfg, graph, date(2027, 4, 1), include_late=True)
    assert problems == [] and len(graph.to("client")) == 3


def test_changed_schedule_cannot_double_bill(make_cfg, graph):
    run(make_cfg(), graph, date(2027, 2, 1))
    store, problems = run(make_cfg(first_invoice_date="2027-02-15"), graph, date(2027, 2, 15))
    assert "overlaps TOS-0001" in problems[0][1] and len(store.all()) == 1


def test_failed_issue_leaves_no_gap(make_cfg):
    store = Store(make_cfg().data_dir)
    d = date(2027, 2, 1)
    with pytest.raises(ZeroDivisionError):
        store.issue("a", "X", 1, d, d, lambda n: 1 / 0)
    assert store.issue("a", "X", 1, d, d, lambda n: ({}, b"")) == "X0001"
    with pytest.raises(sqlite3.IntegrityError):
        store.issue("a", "X", 1, d, d, lambda n: ({}, b""))


def test_first_number_can_skip_ahead_only(make_cfg):
    store = Store(make_cfg().data_dir)
    got = [store.issue("a", "X", first, date(2027, m, 1), date(2027, m, 2), lambda n: ({}, b""))
           for m, first in ((1, 1), (2, 5), (3, 1))]
    assert got == ["X0001", "X0005", "X0006"]


def test_only_one_run_at_a_time(make_cfg):
    cfg = make_cfg()
    with Store(cfg.data_dir).lock():
        with pytest.raises(Busy), Store(cfg.data_dir).lock():
            pass
    with Store(cfg.data_dir).lock():
        pass


def test_cli(make_cfg, graph, tmp_path, monkeypatch, capsys):
    make_cfg(first_invoice_date=date.today().isoformat())
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GRAPH_CLIENT_SECRET", "s")
    monkeypatch.setenv("INVOICING_LOGIN_URL", graph.url)
    monkeypatch.setenv("INVOICING_GRAPH_URL", graph.url)
    for cmd in ("check", "preview", "test-email"):
        assert cli.main([cmd]) == 0
    assert graph.to("client") == [] and len(graph.to("owner")) == 1
    assert not (tmp_path / "data" / "invoices.db").exists()
    assert cli.main(["run"]) == 0
    assert len(graph.to("client")) == 1
    assert cli.main(["retry", "TOS-0001"]) == 2
    assert cli.main(["export", "TOS-0001"]) == 0
    assert (tmp_path / "data" / "Invoice TOS-0001.pdf").exists()
    assert cli.main(["paid", "TOS-0001", "--on", "2027-02-10"]) == 0
    capsys.readouterr()
    cli.main(["list"])
    assert "paid 2027-02-10" in capsys.readouterr().out
