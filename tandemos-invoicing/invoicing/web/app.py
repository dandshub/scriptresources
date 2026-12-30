"""The web page. Private-network visitors only, one password, no public use."""
import ipaddress
import json
import os
import secrets
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import tomli_w
from flask import (Flask, Response, abort, flash, redirect, render_template, request,
                   send_from_directory, session, url_for)

from .. import invoice, pdf, runner
from ..cli import make_mailer, status, today_for
from ..config import ConfigError, Incomplete, load, parse, read
from ..graph import GraphError
from ..store import Busy, Store
from . import forms
from .auth import Auth, write_private

PRIVATE = "127.0.0.0/8,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16"
HEADER = "# Saved by the TandemOS invoicing web page. See config.example.toml for notes.\n\n"
ASSETS = Path(__file__).parent.parent / "assets"


def create_app(config_path=None):
    path = Path(config_path or os.environ.get("INVOICING_CONFIG", "config.toml")).resolve()
    auth = Auth(path.parent)
    networks = [ipaddress.ip_network(n.strip()) for n in
                (os.environ.get("INVOICING_ALLOW") or PRIVATE).split(",")]
    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=auth.session_key, SESSION_COOKIE_SECURE=True, SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Strict", SESSION_COOKIE_NAME="tandemos_invoicing",
        PERMANENT_SESSION_LIFETIME=timedelta(hours=12), MAX_CONTENT_LENGTH=256 * 1024)
    app.jinja_env.filters.update(money=invoice.money, longdate=invoice.fmt_date, shown=forms.shown,
                                 plain=invoice.plain, price=forms.price)

    # --- who gets in

    @app.before_request
    def guard():
        # The connection's own address: X-Forwarded-For could be made up.
        try:
            address = ipaddress.ip_address(request.remote_addr or "")
        except ValueError:
            abort(403)
        if not any(address in n for n in networks):
            abort(403)
        if request.method == "POST":
            sent, held = request.form.get("csrf", ""), session.get("csrf", "")
            if not held or not secrets.compare_digest(sent.encode(), held.encode()):
                flash("That page had expired. Please try again.", "bad")
                return redirect(url_for("login"))
        session.setdefault("csrf", secrets.token_urlsafe(24))
        if request.endpoint in ("login", "static", "asset"):
            return None
        if not session.get("version") or session["version"] != auth.version:
            return redirect(url_for("login"))
        return None

    @app.after_request
    def headers(response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["X-Frame-Options"] = "DENY"
        if response.mimetype == "text/html":
            response.headers["Cache-Control"] = "no-store"
            response.headers["Content-Security-Policy"] = (
                "default-src 'self'; frame-ancestors 'none'; form-action 'self'; base-uri 'none'")
        return response

    @app.context_processor
    def common():
        return {"csrf": session.get("csrf", ""), "signed_in": bool(session.get("version"))}

    @app.errorhandler(ConfigError)
    def broken(e):
        return render_template("message.html", title="Something needs fixing", text=str(e)), 500

    @app.errorhandler(403)
    def forbidden(_e):
        return Response("Not available from this network.\n", 403, mimetype="text/plain")

    @app.errorhandler(404)
    def missing(_e):
        return render_template("message.html", title="Page not found",
                               text="That page or invoice does not exist."), 404

    @app.get("/assets/<path:name>")
    def asset(name):
        return send_from_directory(ASSETS, name, max_age=86400)

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if request.method == "POST":
            if auth.locked(request.remote_addr):
                flash("Too many attempts. Wait a minute and try again.", "bad")
            elif auth.check(request.form.get("password", ""), request.remote_addr):
                session.clear()
                session.permanent = True
                session["version"] = auth.version
                return redirect(url_for("home"))
            else:
                flash("That password is not right.", "bad")
            return redirect(url_for("login"))
        return render_template("login.html")

    @app.post("/logout")
    def logout():
        session.clear()
        return redirect(url_for("login"))

    # --- helpers

    def save(raw):
        """Validate, then write. Setup may be saved part-way, but a finished
        config can only be replaced by another finished one."""
        # Early configs had a VAT placeholder. The page has no VAT field, so
        # left alone it would block setup with nothing to show for it.
        if forms.BLANK in str(raw.get("business", {}).get("vat_number", "")):
            del raw["business"]["vat_number"]
        try:
            parse(raw, path.parent)
        except Incomplete as e:
            try:
                parse(read(path), path.parent)
            except ConfigError:
                pass  # still being set up
            else:
                raise ConfigError("Please fill in every required field.") from e
        write_private(path, HEADER + tomli_w.dumps(raw, multiline_strings=True), 0o640)

    @contextmanager
    def ledger(cfg):
        store = Store(cfg.data_dir)
        try:
            yield store
        finally:
            store.close()

    def ready():
        """The finished config, or None while setup is incomplete."""
        try:
            return load(path)
        except Incomplete:
            return None

    def find(raw, client_id):
        for c in raw.get("clients", []):
            if c.get("id") == client_id:
                return c
        abort(404)

    def run_now(cfg, store, **kw):
        log = []
        with store.lock():
            problems = runner.run(cfg, store, make_mailer(cfg), today_for(cfg),
                                  log=log.append, **kw)
        for text in log:
            if ": sent to" in text:
                flash(text, "good")
        for key, text in problems:
            if key.startswith("send:"):  # the page already lists the others
                flash(text, "bad")

    # --- invoices

    @app.get("/")
    def home():
        cfg = ready()
        if not cfg:
            todo = remaining()
            return render_template("setup.html", raw=read(path), settings_todo=todo - {"clients"},
                                   client_todo="clients" in todo)
        today = today_for(cfg)
        with ledger(cfg) as store:
            rows = [{"row": r, "inv": json.loads(r["content"]), "status": status(r, today)}
                    for r in reversed(store.all())]
            waiting = [i for c in cfg.clients if c.enabled
                       for i in runner.outstanding(cfg, c, store, today)]
            last_run = store.get_meta("last_run")
            enabled = {c.id for c in cfg.clients if c.enabled}
        stale = True
        if last_run:
            when = datetime.fromisoformat(last_run)
            stale = datetime.now(when.tzinfo) - when > timedelta(hours=26)
            last_run = f"{when.astimezone(ZoneInfo(cfg.settings.timezone)):%-d %B, %H:%M}"

        def total(*wanted):
            return sum((Decimal(r["inv"]["total"]) for r in rows if r["status"] in wanted),
                       Decimal(0))

        return render_template(
            "invoices.html", rows=rows, waiting=waiting, last_run=last_run, stale=stale,
            today=today, enabled=enabled, owed=total("sent", "overdue"), overdue=total("overdue"),
            paid=total("paid"), upcoming=upcoming(cfg, today),
            secret=bool(os.environ.get("GRAPH_CLIENT_SECRET", "").strip()))

    def upcoming(cfg, today):
        found = []
        for c in cfg.clients:
            if not c.enabled:
                continue
            step = 0
            while invoice.add_months(c.first_invoice_date, step) <= today:
                step += c.interval_months
            when = invoice.add_months(c.first_invoice_date, step)
            total = invoice.build(cfg, c, "", when, when, when)["total"]
            found.append({"client": c, "when": when, "total": total})
        return sorted(found, key=lambda x: x["when"])

    def remaining():
        """Which setup steps still have gaps."""
        try:
            parse(read(path), path.parent)
        except Incomplete as e:
            return {f.split(".")[0].split("[")[0] for f in e.fields}
        return set()

    def finished_or_404():
        return ready() or abort(404)

    @app.get("/invoices/<number>.pdf")
    def invoice_pdf(number):
        with ledger(finished_or_404()) as store:
            row = store.get(number) or abort(404)
            return pdf_response(row["pdf"], f"Invoice {number}.pdf")

    def pdf_response(data, name):
        return Response(data, mimetype="application/pdf", headers={
            "Content-Disposition": f'inline; filename="{name}"', "Cache-Control": "no-store"})

    @app.post("/invoices/<number>/<action>")
    def invoice_action(number, action):
        cfg = finished_or_404()
        try:
            with ledger(cfg) as store:
                row = store.get(number) or abort(404)
                seq = row["seq"]
                if action == "paid":
                    try:
                        on = date.fromisoformat(request.form.get("on", ""))
                    except ValueError:
                        raise ConfigError("Choose the date it was paid") from None
                    store.update(seq, "paid_on", on.isoformat())
                    flash(f"{number} marked as paid.", "good")
                elif action == "unpaid":
                    store.update(seq, "paid_on", None)
                    flash(f"{number} is no longer marked as paid.", "good")
                elif action in ("send", "resend", "arrived"):
                    if not any(c.id == row["client_id"] and c.enabled for c in cfg.clients) \
                            and action != "arrived":
                        raise ConfigError("This client is paused. Start them first.")
                    if action != "send":
                        with store.lock():
                            if store.get(number)["sent_at"]:
                                raise ConfigError(f"{number} has already been sent.")
                            if action == "arrived":
                                store.update(seq, "sent_at", runner.now())
                                store.update(seq, "error", None)
                                flash(f"{number} recorded as sent.", "good")
                            else:
                                store.update(seq, "message_id", None)
                    if action != "arrived":
                        run_now(cfg, store)
                else:
                    abort(404)
        except (ConfigError, GraphError, Busy) as e:
            flash(str(e), "bad")
        return redirect(url_for("home"))

    @app.post("/approve")
    def approve():
        cfg = finished_or_404()
        try:
            with ledger(cfg) as store:
                run_now(cfg, store, approve={(request.form["client"], request.form["start"])})
        except (ConfigError, GraphError, Busy) as e:
            flash(str(e), "bad")
        return redirect(url_for("home"))

    # --- clients

    @app.get("/clients")
    def clients():
        return render_template("clients.html", clients=read(path).get("clients", []),
                               intervals=forms.INTERVALS, finished=ready() is not None)

    @app.route("/clients/new", methods=["GET", "POST"])
    @app.route("/clients/<client_id>", methods=["GET", "POST"])
    def client(client_id=None):
        raw = read(path)
        if client_id:
            current = find(raw, client_id)
        else:
            used = {c.get("id") for c in raw.get("clients", [])}
            n = next(n for n in range(1, len(used) + 2) if f"client-{n}" not in used)
            current = {"id": f"client-{n}", "enabled": False, "payment_terms_days": 14,
                       "first_invoice_date": date.today().replace(day=1) + timedelta(days=31),
                       "lines": [{"description": "Tandem OS subscription, {period}"}]}
            current["first_invoice_date"] = current["first_invoice_date"].replace(day=1)
        if request.method == "POST":
            try:
                current = {**current, **forms.collect_client(request.form)}
                if client_id:
                    raw["clients"] = [current if c.get("id") == client_id else c
                                      for c in raw["clients"]]
                else:
                    raw.setdefault("clients", []).append(current)
                save(raw)
            except ConfigError as e:
                flash(str(e), "bad")  # and show what was typed again
                current["lines"] = [
                    {"description": d, "quantity": q, "unit_price": p} for d, q, p in
                    zip(*map(request.form.getlist, ("description", "quantity", "unit_price")))]
                for name, *_ in forms.CLIENT:
                    current[name] = request.form.get(name, "")
                for name in ("payment_terms_days", "billing", "first_invoice_date"):
                    current[name] = request.form.get(name, "")
            else:
                flash("Saved. Changes apply to new invoices only.", "good")
                return redirect(url_for("client", client_id=current["id"]))
        return render_template("client.html", c=current, new=not client_id, fields=forms.CLIENT,
                               intervals=forms.INTERVALS, finished=ready() is not None)

    @app.get("/clients/<client_id>/preview.pdf")
    def preview(client_id):
        cfg = finished_or_404()
        c = next((c for c in cfg.clients if c.id == client_id), None) or abort(404)
        return pdf_response(pdf.render(runner.sample(cfg, c, today_for(cfg)), sample=True),
                            "Sample invoice.pdf")

    @app.post("/clients/<client_id>/<action>")
    def client_action(client_id, action):
        raw = read(path)
        current = find(raw, client_id)
        try:
            cfg = ready()
            if action == "pause":
                current["enabled"] = False
                save(raw)
                flash(f"{current['name']} is paused. Nothing will be sent.", "good")
            elif not cfg:
                raise ConfigError("Finish the setup first.")
            elif action == "start":
                make_mailer(cfg)  # refuses if the Graph secret is missing
                current["enabled"] = True
                save(raw)
                flash(f"{current['name']} is live. Due invoices are sent automatically.", "good")
            elif action == "test":
                c = next(c for c in cfg.clients if c.id == client_id)
                runner.send_test(cfg, c, make_mailer(cfg), today_for(cfg))
                flash(f"Test invoice sent to {cfg.settings.alert_to}.", "good")
            else:
                abort(404)
        except (ConfigError, GraphError) as e:
            flash(str(e), "bad")
        return redirect(url_for("client", client_id=client_id))

    # --- settings

    @app.route("/settings", methods=["GET", "POST"])
    def settings():
        raw = read(path)
        if request.method == "POST":
            for section, _, fields in forms.SECTIONS:
                raw.setdefault(section, {}).update(
                    forms.collect(request.form, fields, f"{section}."))
            try:
                save(raw)
            except ConfigError as e:
                flash(str(e), "bad")
            else:
                flash("Saved. Changes apply to new invoices only.", "good")
                return redirect(url_for("settings"))
        return render_template("settings.html", raw=raw, sections=forms.SECTIONS,
                               secret=bool(os.environ.get("GRAPH_CLIENT_SECRET", "").strip()))

    @app.post("/password")
    def password():
        try:
            if auth.locked(request.remote_addr) or not auth.check(
                    request.form.get("current", ""), request.remote_addr):
                raise ConfigError("The current password is not right.")
            auth.set_password(request.form.get("new", ""))
            session["version"] = auth.version
            flash("Password changed. Other devices have been signed out.", "good")
        except ConfigError as e:
            flash(str(e), "bad")
        return redirect(url_for("settings"))

    return app
