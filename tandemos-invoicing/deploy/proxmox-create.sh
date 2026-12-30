#!/bin/bash
# Run as root on a Proxmox VE host: creates a small Debian 12 container and
# installs TandemOS invoicing in it. Override any of these on the command line:
#   STORAGE=local-zfs BRIDGE=vmbr1 ./proxmox-create.sh
# To upgrade an existing container instead: CTID=123 ./proxmox-create.sh --upgrade
set -euo pipefail

STORAGE=${STORAGE:-local-lvm}             # where the container's disk goes
TEMPLATE_STORAGE=${TEMPLATE_STORAGE:-local}
BRIDGE=${BRIDGE:-vmbr0}
IP=${IP:-dhcp}                            # or 192.168.1.50/24,gw=192.168.1.1
CT_NAME=${CT_NAME:-tandemos-invoicing}

SRC=$(cd "$(dirname "$0")/.." && pwd)
command -v pct >/dev/null || { echo "run this on the Proxmox host" >&2; exit 1; }

if [ "${1:-}" = --upgrade ]; then
  : "${CTID:?set CTID to the existing container}"
  # Refuse to install into some other container by mistyped id.
  pct exec "$CTID" -- test -d /opt/tandemos-invoicing
else
  CTID=${CTID:-$(pvesh get /cluster/nextid)}
  pveam update >/dev/null
  template=$(pveam available --section system |
    awk '$2 ~ /^debian-12-standard/ {print $2}' | sort -V | tail -n 1)
  [ -n "$template" ] || { echo "no Debian 12 template available" >&2; exit 1; }
  pveam list "$TEMPLATE_STORAGE" | grep -F "$template" >/dev/null ||
    pveam download "$TEMPLATE_STORAGE" "$template"

  # nesting: systemd inside the container needs it for the service's sandboxing.
  pct create "$CTID" "$TEMPLATE_STORAGE:vztmpl/$template" \
    --hostname "$CT_NAME" --unprivileged 1 --features nesting=1 \
    --cores 1 --memory 512 --swap 256 --rootfs "$STORAGE:4" \
    --net0 "name=eth0,bridge=$BRIDGE,ip=$IP" --onboot 1
  pct start "$CTID"

  echo "Waiting for the container's network..."
  for try in $(seq 30); do
    pct exec "$CTID" -- getent hosts deb.debian.org >/dev/null 2>&1 && break
    [ "$try" -lt 30 ] || { echo "container $CTID has no network or DNS" >&2; exit 1; }
    sleep 2
  done
fi

bundle=$(mktemp)
trap 'rm -f "$bundle"' EXIT
tar -C "$SRC" -czf "$bundle" invoicing deploy requirements.txt config.example.toml
pct push "$CTID" "$bundle" /root/invoicing.tar.gz
pct exec "$CTID" -- bash -c 'set -e
  rm -rf /root/invoicing-src && mkdir /root/invoicing-src
  tar -xzf /root/invoicing.tar.gz -C /root/invoicing-src
  bash /root/invoicing-src/deploy/install.sh
  rm -rf /root/invoicing-src /root/invoicing.tar.gz'

echo "Container $CTID is ready. Next: pct enter $CTID, then follow the README from 'Configure and test'."
