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
- **No VAT.** Nothing mentions or charges it unless you add a `vat_number` to
  `[business]`, which you would do only on becoming VAT registered.
- **Tandem OS branding** on the PDF and the email. Logo, colours and fonts match
  the website; the fonts are bundled under the Open Font License.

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

## Install on Proxmox

In the Proxmox host's shell, as root:

```bash
mkdir -p /root/tandemos && cd /root/tandemos
curl -fsSL https://codeload.github.com/dandshub/scriptresources/tar.gz/refs/heads/BRANCH | tar -xz --strip-components=1
./tandemos-invoicing/deploy/proxmox-create.sh
```

Replace `BRANCH` with `main`, or the branch this is on until it is merged. It
creates an unprivileged Debian 12 container (1 core, 512 MB, 4 GB disk) on the
next free ID, on `local-lvm` and `vmbr0` with DHCP. For other values, put them in
front of the command, e.g. `STORAGE=local-zfs BRIDGE=vmbr1`. The container needs
outbound HTTPS only; nothing connects in to it.

To upgrade later, download again and run
`CTID=<id> ./tandemos-invoicing/deploy/proxmox-create.sh --upgrade`.
Config, secret and invoices are kept.

On any other Debian 12+ machine, run `sudo ./deploy/install.sh` instead.

## Configure and test

In the container (`pct enter <id>`):

```bash
nano /etc/tandemos-invoicing.env             # GRAPH_CLIENT_SECRET=...
nano /opt/tandemos-invoicing/config.toml     # replace every CHANGEME

inv check        # config and Graph sign-in
inv preview      # sample PDF in /opt/tandemos-invoicing/data
inv test-email   # sample invoice to alert_to
```

None of these email the client.

When the sample is right, set `enabled = true` for the client and start the timer:

```bash
systemctl enable --now tandemos-invoicing.timer
```

It checks hourly, 08:05 to 17:05 UK time. Logs: `journalctl -u tandemos-invoicing`.
**Back up `/opt/tandemos-invoicing/data`**: it holds your invoice records and is
what prevents a period being billed twice. Add the container to a Proxmox backup
job to cover it.

**After restoring a backup or rolling back a snapshot**, the container forgets
anything it sent since then and could bill it again. Unplug its network first
(tick Disconnect on its network device), start it, run
`systemctl disable --now tandemos-invoicing.timer`, and compare `inv list` with
the mailbox's Sent Items. If an invoice is missing from the list, set
`first_invoice_date` to the next unbilled date and `first_number` to one past the
last number used, before reconnecting and enabling the timer.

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
