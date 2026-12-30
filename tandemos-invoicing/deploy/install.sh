#!/bin/bash
# Install or upgrade TandemOS invoicing on Debian 12+ / Ubuntu 24.04+.
# Run as root. Never touches an existing config, secret or data folder, and
# never starts the timer: do that once test-email looks right.
set -euo pipefail

SRC=$(cd "$(dirname "$0")/.." && pwd)
APP=/opt/tandemos-invoicing
ENV_FILE=/etc/tandemos-invoicing.env

[ "$(id -u)" = 0 ] || { echo "run as root" >&2; exit 1; }

export DEBIAN_FRONTEND=noninteractive
apt-get update -q
apt-get install -y -q --no-install-recommends python3 python3-venv tzdata ca-certificates nano

id invoicing >/dev/null 2>&1 || useradd --system --home "$APP" --shell /usr/sbin/nologin invoicing
install -d "$APP"
install -d -o invoicing -g invoicing -m 750 "$APP/data"
rm -rf "$APP/invoicing"
cp -r "$SRC/invoicing" "$APP/"
[ -x "$APP/.venv/bin/pip" ] || python3 -m venv "$APP/.venv"
"$APP/.venv/bin/pip" install -q --disable-pip-version-check -r "$SRC/requirements.txt"

[ -e "$APP/config.toml" ] ||
  install -o root -g invoicing -m 640 "$SRC/config.example.toml" "$APP/config.toml"
if [ ! -e "$ENV_FILE" ]; then
  install -m 600 /dev/null "$ENV_FILE"
  echo "GRAPH_CLIENT_SECRET=" > "$ENV_FILE"
fi

install -m 755 "$SRC/deploy/inv" /usr/local/bin/inv
install -m 644 "$SRC"/deploy/tandemos-invoicing.{service,timer} /etc/systemd/system/
systemctl daemon-reload
echo "Installed. The timer has not been started or changed."
