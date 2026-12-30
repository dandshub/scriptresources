"""The scheduled job: issue what is due, deliver what is unsent, report problems."""
import json
from datetime import datetime, timezone

from . import invoice, pdf
from .graph import GraphError


def deliver(cfg, client, store, mailer, row):
    """Email one issued invoice. Safe to call again after any failure."""
    message_id = row["message_id"]
    if message_id:
        # An earlier attempt ended without a clear answer: ask, don't assume.
        try:
            already_sent = not mailer.is_draft(message_id)
        except GraphError as e:
            if e.status == 404:
                raise GraphError(
                    f"cannot tell whether {row['number']} was sent: its message is no longer in "
                    f"the mailbox. Check with the client, then run 'mark-sent {row['number']}' "
                    f"or 'retry {row['number']}'", 404) from None
            raise
        if already_sent:
            store.update(row["seq"], "sent_at", _now())
            return
    else:
        subject, body = invoice.email_text(cfg, json.loads(row["content"]))
        message_id = mailer.create_draft(
            subject, body, client.email_to, client.email_cc, cfg.settings.bcc,
            row["pdf"], f"Invoice {row['number']}.pdf")
        store.update(row["seq"], "message_id", message_id)
    try:
        mailer.send_draft(message_id)
    except GraphError as e:
        if e.status and 400 <= e.status < 500 and e.status != 408:
            # Definitely refused. Drop the draft so the next try uses current config.
            try:
                mailer.delete_draft(message_id)
            except GraphError:
                pass  # a stray draft is harmless
            else:
                store.update(row["seq"], "message_id", None)
        raise
    store.update(row["seq"], "sent_at", _now())


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def run(cfg, store, mailer, today, include_late=False, log=print):
    """Return a list of (alert key, problem). Empty means all is well."""
    problems = []
    for client in cfg.clients:
        if not client.enabled:
            log(f"{client.id}: not enabled, skipped")
            continue
        existing = [(r["period_start"], r["period_end"], r["number"])
                    for r in store.for_client(client.id)]
        for when, start, end in invoice.billing_dates(client, today):
            s, e = start.isoformat(), end.isoformat()
            if any((s, e) == (x[0], x[1]) for x in existing):
                continue
            label = f"{client.id}, {invoice.fmt_period(start, end)}"
            clash = [x[2] for x in existing if s <= x[1] and x[0] <= e]
            if clash:
                problems.append((f"overlap:{client.id}:{s}:{e}",
                                 f"{label}: not invoiced, overlaps {', '.join(clash)}. "
                                 "Set first_invoice_date to the next unbilled date."))
                continue
            if (today - when).days > cfg.settings.max_late_days and not include_late:
                problems.append((f"late:{client.id}:{s}:{e}",
                                 f"{label}: not invoiced, it was due on {invoice.fmt_date(when)}. "
                                 "Run with --include-late to send it, or move "
                                 "first_invoice_date forward to skip it."))
                continue

            def make(number):
                content = invoice.build(cfg, client, number, today, start, end)
                return content, pdf.render(content)

            number = store.issue(client.id, cfg.settings.invoice_prefix,
                                 cfg.settings.first_number, start, end, make)
            existing.append((s, e, number))
            log(f"{number}: issued for {label}")

        for row in store.for_client(client.id):
            if row["sent_at"]:
                continue
            try:
                deliver(cfg, client, store, mailer, row)
                log(f"{row['number']}: sent to {', '.join(client.email_to)}")
            except GraphError as e:
                problems.append((f"send:{row['number']}:{today}", f"{row['number']}: not sent. {e}"))
    return problems


def alert(cfg, store, mailer, problems, log=print):
    """Email problems to the owner, each one once (send failures once a day)."""
    new = [(k, text) for k, text in problems if not store.alerted(k)]
    if not new:
        return
    try:
        mailer.send_draft(mailer.create_draft(
            "TandemOS invoicing needs attention",
            "\n\n".join(text for _, text in new), [cfg.settings.alert_to]))
    except GraphError as e:
        log(f"could not email the alert either: {e}")
        return
    for key, _ in new:
        store.mark_alerted(key)
