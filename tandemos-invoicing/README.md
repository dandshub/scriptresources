# TandemOS invoicing

Issues a PDF invoice for each client on a schedule and emails it from a
Microsoft 365 mailbox through the Graph API. It is set up for one client; add a
client on the web page, or a `[[clients]]` block in `config.toml`, for each new one.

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
front of the command, e.g. `STORAGE=local-zfs BRIDGE=vmbr1`. At the end it
prints the web page's address and password. Give the container a fixed address
(a DHCP reservation, or `IP=192.168.1.50/24,gw=192.168.1.1`) so the page doesn't move.

To upgrade later, download again and run
`CTID=<id> ./tandemos-invoicing/deploy/proxmox-create.sh --upgrade`.
Config, secret and invoices are kept.

On any other Debian 12+ machine, run `sudo ./deploy/install.sh` instead.

## Set up on the web page

1. In the container (`pct enter <id>`), add the Graph client secret, which is
   deliberately not editable on the page:

   ```bash
   nano /etc/tandemos-invoicing.env     # GRAPH_CLIENT_SECRET=...
   systemctl restart tandemos-invoicing-web
   ```

2. Open `https://<container address>:8443`. The browser warns once, because the
   certificate is self-signed; accept it for this address.
3. Fill in **Settings** and the client's details, then use **Preview PDF** and
   **Send me a test**. Neither emails the client.
4. Press **Start sending** when the sample is right. Nothing is sent before that.

Invoices are checked hourly, 08:05 to 17:05 UK time. Logs:
`journalctl -u tandemos-invoicing` (sending) and `-u tandemos-invoicing-web` (page).

**Back up `/opt/tandemos-invoicing`**: it holds your invoice records and is
what prevents a period being billed twice. Add the container to a Proxmox backup
job to cover it.

**After restoring a backup or rolling back a snapshot**, the container forgets
anything it sent since then and could bill it again. Unplug its network first
(tick Disconnect on its network device), start it, run
`systemctl disable --now tandemos-invoicing.timer`, and compare `inv list` with
the mailbox's Sent Items. If an invoice is missing from the list, set
`first_invoice_date` to the next unbilled date and `first_number` to one past the
last number used, before reconnecting and enabling the timer.

## Who can open the page

- Only private addresses (`10.x`, `172.16-31.x`, `192.168.x`) are answered; any other
  gets a refusal. Still, never forward a router port to it: some routers make
  outside visitors look local. The password is needed as well, and five wrong tries lock that address out for a minute.
- To narrow it to your own subnet, or allow a VPN that uses other addresses, add a
  line to `/etc/tandemos-invoicing.env` and restart `tandemos-invoicing-web`:
  `INVOICING_ALLOW=192.168.1.0/24,100.64.0.0/10`
- Do not put it behind a reverse proxy or a tunnel such as Cloudflare's. Visitors
  would then appear to come from inside your network.
- Forgotten password: run `inv set-password` in the container.

On Windows, have Task Scheduler run `python -m invoicing run` hourly in the
install folder, with `GRAPH_CLIENT_SECRET` set for that account. The web page needs
Linux.

## Command line

Everything day to day is on the web page. The same from the container's shell:

| Command | Use |
|---|---|
| `inv list` | All invoices: sent, not sent, overdue or paid |
| `inv paid TOS-0001 --on 2027-02-10` | Record a payment |
| `inv export TOS-0001` | Save the PDF exactly as sent, in `data/` |
| `inv check` | Test the config and Graph sign-in |
| `inv run --include-late` | Send invoices held for being too old |
| `inv mark-sent` / `inv retry` | Settle an invoice when Graph cannot say whether it went |

To change the billing day or interval, set the first invoice date to the next
unbilled date. Overlaps with an invoiced period are held, not billed.

## Tests

```bash
pip install -r requirements.txt pytest
python -m pytest
```

They run against a local stand-in for Graph, so no Microsoft account is needed.
