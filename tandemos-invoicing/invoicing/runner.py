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
                    f"the mailbox. Check with the client, then record it as sent "
                    "or send a fresh copy", 404) from None
            raise
        if already_sent:
            store.update(row["seq"], "sent_at", now())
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
    store.update(row["seq"], "sent_at", now())


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def outstanding(cfg, client, store, today):
    """Periods billable by today with no invoice yet, as dicts with a status:
    'due' (send it), 'late' (needs approval) or 'overlap' (never sent)."""
    existing = [(r["period_start"], r["period_end"], r["number"])
                for r in store.for_client(client.id)]
    found = []
    for when, start, end in invoice.billing_dates(client, today):
        s, e = start.isoformat(), end.isoformat()
        if any((s, e) == (x[0], x[1]) for x in existing):
            continue
        clash = [x[2] for x in existing if s <= x[1] and x[0] <= e]
        late = (today - when).days > cfg.settings.max_late_days
        found.append({"client": client, "when": when, "start": start, "end": end, "clash": clash,
                      "status": "overlap" if clash else "late" if late else "due"})
    return found


def run(cfg, store, mailer, today, include_late=False, approve=(), log=print):
    """Return a list of (alert key, problem). Empty means all is well.

    approve holds (client id, period start) pairs allowed despite being late.
    """
    problems = []
    for client in cfg.clients:
        if not client.enabled:
            log(f"{client.id}: not enabled, skipped")
            continue
        for item in outstanding(cfg, client, store, today):
            start, end = item["start"], item["end"]
            label = f"{client.name}, {invoice.fmt_period(start, end)}"
            key = f"{client.id}:{start}:{end}"
            if item["status"] == "overlap":
                problems.append((f"overlap:{key}",
                                 f"{label}: not invoiced, overlaps {', '.join(item['clash'])}. "
                                 "Set the first invoice date to the next unbilled date."))
                continue
            approved = include_late or (client.id, start.isoformat()) in approve
            if item["status"] == "late" and not approved:
                problems.append((f"late:{key}",
                                 f"{label}: not invoiced, it was due on "
                                 f"{invoice.fmt_date(item['when'])}. Approve it on the web page, "
                                 "or move the first invoice date forward to skip it."))
                continue

            def make(number):
                content = invoice.build(cfg, client, number, today, start, end)
                return content, pdf.render(content)

            number = store.issue(client.id, cfg.settings.invoice_prefix,
                                 cfg.settings.first_number, start, end, make)
            log(f"{number}: issued for {label}")

        for row in store.for_client(client.id):
            if row["sent_at"]:
                continue
            try:
                deliver(cfg, client, store, mailer, row)
                store.update(row["seq"], "error", None)
                log(f"{row['number']}: sent to {', '.join(client.email_to)}")
            except GraphError as e:
                store.update(row["seq"], "error", str(e))
                problems.append((f"send:{row['number']}:{today}", f"{row['number']}: not sent. {e}"))
    return problems


def sample(cfg, client, today):
    dates = list(invoice.billing_dates(client, max(today, client.first_invoice_date)))
    when, start, end = dates[-1]
    return invoice.build(cfg, client, "SAMPLE", when, start, end)


def send_test(cfg, client, mailer, today):
    """Email a sample to the owner, never to the client."""
    inv = sample(cfg, client, today)
    subject, body = invoice.email_text(cfg, inv)
    mailer.send_draft(mailer.create_draft(
        f"[TEST] {subject}", body, [cfg.settings.alert_to],
        pdf=pdf.render(inv, sample=True), filename="Sample invoice.pdf"))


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
