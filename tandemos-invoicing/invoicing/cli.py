import argparse
import json
import os
import secrets
import sys
from datetime import date, datetime
from getpass import getpass
from pathlib import Path
from zoneinfo import ZoneInfo

from . import invoice, pdf, runner
from .config import ConfigError, Incomplete, load
from .graph import GRAPH_URL, LOGIN_URL, GraphError, Mailer
from .store import Busy, Store


def make_mailer(cfg):
    secret = os.environ.get("GRAPH_CLIENT_SECRET", "").strip()
    if not secret:
        raise ConfigError("the GRAPH_CLIENT_SECRET environment variable is not set")
    return Mailer(cfg.graph, secret,
                  os.environ.get("INVOICING_LOGIN_URL", LOGIN_URL),
                  os.environ.get("INVOICING_GRAPH_URL", GRAPH_URL))


def today_for(cfg):
    return datetime.now(ZoneInfo(cfg.settings.timezone)).date()


def status(row, today):
    if row["paid_on"]:
        return "paid"
    if not row["sent_at"]:
        return "not sent"
    return "overdue" if json.loads(row["content"])["due"] < today.isoformat() else "sent"


def main(argv=None):
    p = argparse.ArgumentParser(prog="invoicing", description="TandemOS invoicing")
    p.add_argument("--config", default=os.environ.get("INVOICING_CONFIG", "config.toml"))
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
    s = sub.add_parser("set-password", help="set the web page password")
    s.add_argument("--generate", action="store_true", help="make one up and print it")
    args = p.parse_args(argv)

    try:
        return _dispatch(args)
    except (ConfigError, GraphError, Busy) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


def _dispatch(args):
    if args.command == "set-password":
        from .web.auth import Auth
        password = secrets.token_urlsafe(12) if args.generate else getpass("New password: ")
        if not args.generate and getpass("Again: ") != password:
            raise ConfigError("the passwords do not match")
        Auth(Path(args.config).resolve().parent).set_password(password)
        print(password if args.generate else "Password changed.")
        return 0

    try:
        cfg = load(args.config)
    except Incomplete:
        if args.command != "run":
            raise
        print("setup is not finished, nothing to do")
        return 0
    today = today_for(cfg)

    if args.command == "check":
        for c in cfg.clients:
            inv = runner.sample(cfg, c, today)
            print(f"{c.id}: {invoice.money(inv['total'])} every {c.interval_months} month(s) "
                  f"from {invoice.fmt_date(c.first_invoice_date)}, "
                  f"to {', '.join(c.email_to)}, {'ENABLED' if c.enabled else 'not enabled'}")
        make_mailer(cfg).token()
        print("Graph sign-in works. Use test-email to prove mail permissions.")
        return 0

    if args.command in ("preview", "test-email"):
        mailer = make_mailer(cfg) if args.command == "test-email" else None
        for c in cfg.clients:
            if mailer:
                runner.send_test(cfg, c, mailer, today)
                print(f"{c.id}: sample sent to {cfg.settings.alert_to}")
            else:
                cfg.data_dir.mkdir(parents=True, exist_ok=True)
                out = cfg.data_dir / f"sample-{c.id}.pdf"
                out.write_bytes(pdf.render(runner.sample(cfg, c, today), sample=True))
                print(out)
        return 0

    store = Store(cfg.data_dir)

    if args.command == "run":
        if not any(c.enabled for c in cfg.clients):
            print("no client is enabled, nothing to do")
            store.set_meta("last_run", runner.now())
            return 0
        mailer = make_mailer(cfg)
        with store.lock():
            store.set_meta("last_run", runner.now())
            problems = runner.run(cfg, store, mailer, today, args.include_late)
            for _, text in problems:
                print(f"problem: {text}", file=sys.stderr)
            runner.alert(cfg, store, mailer, problems)
        return 1 if problems else 0

    if args.command == "list":
        for row in store.all():
            inv = json.loads(row["content"])
            print(f"{row['number']}  {inv['issued']}  due {inv['due']}  "
                  f"{invoice.money(inv['total']):>12}  {status(row, today):<8}  "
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
            store.update(row["seq"], "sent_at", runner.now())
        else:
            store.update(row["seq"], "message_id", None)
    return 0
