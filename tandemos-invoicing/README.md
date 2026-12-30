# TandemOS invoicing

Issues a PDF invoice for each client on a schedule and emails it from a
Microsoft 365 mailbox through the Graph API. It is set up for one client; add
another `[[clients]]` block to `config.toml` for each new one.

This repository is public. `config.toml`, `*.env` and `data/` are git-ignored:
keep client, bank and Graph details in those and nowhere else.

## How it behaves

- **One invoice per client per period.** The ledger (`data/invoices.db`)
  enforces it, so running the job repeatedly is safe.
- **No accidental second email.** Each invoice is created as a draft and then
  sent. If the connection drops, the next run asks Graph whether it went.
- **Missed days catch up.** Invoices up to `max_late_days` late are sent
  automatically. Older ones are held and you are emailed.
- **Issued invoices never change.** Config changes affect future invoices only.
- **Invoice numbers have no gaps.**
- **VAT** is charged only if `vat_number` is filled in, at one rate per invoice.

It does not send payment reminders, raise credit notes or post to accounting
software.

## Set up Microsoft 365

1. In Entra, create an app registration and a client secret. Note the tenant ID,
   client ID and secret, and **put the expiry date in your calendar**: once the
   secret expires, neither invoices nor alert emails can be sent.
2. Give the app access to the sending mailbox only. Do **not** also add Mail
   permissions in Entra, as those would cover every mailbox. In Exchange Online
   PowerShell:

   ```powershell
   Connect-ExchangeOnline
   # ObjectId is from Entra > Enterprise applications, not App registrations
   New-ServicePrincipal -AppId <client-id> -ObjectId <object-id> -DisplayName "TandemOS invoicing"
   New-ManagementScope -Name "TandemOS invoicing mailbox" -RecipientRestrictionFilter "PrimarySmtpAddress -eq 'billing@example.com'"
   New-ManagementRoleAssignment -App <object-id> -Role "Application Mail.ReadWrite" -CustomResourceScope "TandemOS invoicing mailbox"
   New-ManagementRoleAssignment -App <object-id> -Role "Application Mail.Send" -CustomResourceScope "TandemOS invoicing mailbox"
   Test-ServicePrincipalAuthorization -Identity <object-id> -Resource billing@example.com
   ```

   Changes can take up to a couple of hours to apply.

## Install (Linux with systemd, Python 3.11+)

From this folder:

```bash
sudo useradd --system --home /opt/tandemos-invoicing invoicing
sudo mkdir -p /opt/tandemos-invoicing/data
sudo cp -r invoicing requirements.txt /opt/tandemos-invoicing/
sudo cp config.example.toml /opt/tandemos-invoicing/config.toml
sudo python3 -m venv /opt/tandemos-invoicing/.venv
sudo /opt/tandemos-invoicing/.venv/bin/pip install -r requirements.txt
sudo chown invoicing: /opt/tandemos-invoicing/data
sudo chown root:invoicing /opt/tandemos-invoicing/config.toml
sudo chmod 640 /opt/tandemos-invoicing/config.toml

sudo install -m 600 /dev/null /etc/tandemos-invoicing.env
sudo nano /etc/tandemos-invoicing.env             # GRAPH_CLIENT_SECRET=...
sudo nano /opt/tandemos-invoicing/config.toml     # replace every CHANGEME
```

Define a helper for the commands below, then test. None of these email the client:

```bash
inv() { sudo systemd-run --quiet --pipe --wait --uid=invoicing \
  -p WorkingDirectory=/opt/tandemos-invoicing -p EnvironmentFile=/etc/tandemos-invoicing.env \
  /opt/tandemos-invoicing/.venv/bin/python -m invoicing "$@"; }

inv check        # config and Graph sign-in
inv preview      # sample PDF in data/
inv test-email   # sample invoice to alert_to
```

When the sample is right, set `enabled = true` for the client and start the timer:

```bash
sudo cp deploy/tandemos-invoicing.* /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now tandemos-invoicing.timer
```

It checks hourly, 08:05 to 17:05 UK time. Logs: `journalctl -u tandemos-invoicing`.
**Back up `/opt/tandemos-invoicing/data`**: it holds your invoice records and is
what prevents a period being billed twice.

On Windows, have Task Scheduler run `python -m invoicing run` hourly in the
install folder, with `GRAPH_CLIENT_SECRET` set for that account.

## Day to day

| Command | Use |
|---|---|
| `inv list` | All invoices: sent, not sent, overdue or paid |
| `inv paid TOS-0001 --on 2027-02-10` | Record a payment |
| `inv export TOS-0001` | Save the PDF exactly as sent, in `data/` |
| `inv run --include-late` | Send invoices held for being too old |
| `inv mark-sent` / `inv retry` | Settle an invoice when Graph cannot say whether it went |

To change the billing day or interval, set `first_invoice_date` to the next
unbilled date. Overlaps with an invoiced period are held, not billed.

## Tests

```bash
pip install -r requirements.txt pytest
python -m pytest
```

They run against a local stand-in for Graph, so no Microsoft account is needed.
