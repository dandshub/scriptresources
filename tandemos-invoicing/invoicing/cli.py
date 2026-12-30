import argparse
import json
import os
import sys
from datetime import date, datetime
from zoneinfo import ZoneInfo

from . import invoice, pdf, runner
from .config import ConfigError, load
from .graph import GRAPH_URL, LOGIN_URL, GraphError, Mailer
from .store import Busy, Store


def _mailer(cfg):
    secret = os.environ.get("GRAPH_CLIENT_SECRET", "").strip()
    if not secret:
        raise ConfigError("the GRAPH_CLIENT_SECRET environment variable is not set")
    return Mailer(cfg.graph, secret,
                  os.environ.get("INVOICING_LOGIN_URL", LOGIN_URL),
                  os.environ.get("INVOICING_GRAPH_URL", GRAPH_URL))


def _sample(cfg, client, today):
    dates = list(invoice.billing_dates(client, max(today, client.first_invoice_date)))
    when, start, end = dates[-1]
    return invoice.build(cfg, client, "SAMPLE", when, start, end)


def _status(row, today):
    content = json.loads(row["content"])
    if row["paid_on"]:
        return f"paid {row['paid_on']}"
    if not row["sent_at"]:
        return "NOT SENT"
    return "OVERDUE" if content["due"] < today.isoformat() else "sent"


def main(argv=None):
    p = argparse.ArgumentParser(prog="invoicing", description="TandemOS invoicing")
    p.add_argument("--config", default="config.toml")
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("check", help="validate the config and the Graph sign-in; sends nothing")
    sub.add_parser("preview", help="write a sample PDF per client; sends nothing")
    sub.add_parser("test-email", help="email the samples to alert_to, never to a client")
    r = sub.add_parser("run", help="issue and send whatever is due (the scheduled job)")
    r.add_argument("--include-late", action="store_true",
                   help="also issue invoices older than max_late_days")
    sub.add_parser("list", help="show all invoices")
    for name, text in (("paid", "record a payment"),
                       ("export", "save the PDF exactly as sent"),
                       ("mark-sent", "record that an unsent invoice did reach the client"),
                       ("retry", "email an unsent invoice afresh on the next run")):
        s = sub.add_parser(name, help=text)
        s.add_argument("number")
        if name == "paid":
            s.add_argument("--on", type=date.fromisoformat, help="YYYY-MM-DD, default today")
    args = p.parse_args(argv)

    try:
        return _dispatch(args)
    except (ConfigError, GraphError, Busy) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


def _dispatch(args):
    cfg = load(args.config)
    today = datetime.now(ZoneInfo(cfg.settings.timezone)).date()

    if args.command == "check":
        for c in cfg.clients:
            inv = _sample(cfg, c, today)
            print(f"{c.id}: {invoice.money(inv['total'])} every {c.interval_months} month(s) "
                  f"from {invoice.fmt_date(c.first_invoice_date)}, "
                  f"to {', '.join(c.email_to)}, {'ENABLED' if c.enabled else 'not enabled'}")
        _mailer(cfg).token()
        print("Graph sign-in works. Use test-email to prove mail permissions.")
        return 0

    if args.command in ("preview", "test-email"):
        mailer = _mailer(cfg) if args.command == "test-email" else None
        for c in cfg.clients:
            inv = _sample(cfg, c, today)
            data = pdf.render(inv, sample=True)
            if mailer:
                subject, body = invoice.email_text(cfg, inv)
                mailer.send_draft(mailer.create_draft(
                    f"[TEST] {subject}", body, [cfg.settings.alert_to],
                    pdf=data, filename="Sample invoice.pdf"))
                print(f"{c.id}: sample sent to {cfg.settings.alert_to}")
            else:
                cfg.data_dir.mkdir(parents=True, exist_ok=True)
                out = cfg.data_dir / f"sample-{c.id}.pdf"
                out.write_bytes(data)
                print(out)
        return 0

    store = Store(cfg.data_dir)

    if args.command == "run":
        mailer = _mailer(cfg)
        with store.lock():
            problems = runner.run(cfg, store, mailer, today, args.include_late)
            for _, text in problems:
                print(f"problem: {text}", file=sys.stderr)
            runner.alert(cfg, store, mailer, problems)
        return 1 if problems else 0

    if args.command == "list":
        for row in store.all():
            inv = json.loads(row["content"])
            print(f"{row['number']}  {inv['issued']}  due {inv['due']}  "
                  f"{invoice.money(inv['total']):>12}  {_status(row, today):<16}  "
                  f"{inv['client']['name']}")
        return 0

    with store.lock():
        row = store.get(args.number)
        if not row:
            raise ConfigError(f"no invoice {args.number}")
        if args.command == "paid":
            store.update(row["seq"], "paid_on", (args.on or today).isoformat())
        elif args.command == "export":
            out = cfg.data_dir / f"Invoice {row['number']}.pdf"
            out.write_bytes(row["pdf"])
            print(out)
        elif row["sent_at"]:
            raise ConfigError(f"{args.number} is already recorded as sent")
        elif args.command == "mark-sent":
            store.update(row["seq"], "sent_at", runner._now())
        else:
            store.update(row["seq"], "message_id", None)
    return 0
