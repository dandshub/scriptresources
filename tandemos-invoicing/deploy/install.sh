#!/bin/bash
# Install or upgrade TandemOS invoicing on Debian 12+ / Ubuntu 24.04+.
# Run as root. Upgrades keep the config, secret, password and invoices, and leave
# the timer as it was. Nothing is emailed until a client is started.
set -euo pipefail

SRC=$(cd "$(dirname "$0")/.." && pwd)
APP=/opt/tandemos-invoicing
ENV_FILE=/etc/tandemos-invoicing.env

fresh=yes
[ ! -e "$APP/config.toml" ] || fresh=no

[ "$(id -u)" = 0 ] || { echo "run as root" >&2; exit 1; }

export DEBIAN_FRONTEND=noninteractive
apt-get update -q
apt-get install -y -q --no-install-recommends \
  python3 python3-venv tzdata ca-certificates nano openssl

id invoicing >/dev/null 2>&1 || useradd --system --home "$APP" --shell /usr/sbin/nologin invoicing
install -d "$APP"
install -d -o invoicing -g invoicing -m 750 "$APP/data" "$APP/conf"
rm -rf "$APP/invoicing"
cp -r "$SRC/invoicing" "$APP/"
[ -x "$APP/.venv/bin/pip" ] || python3 -m venv "$APP/.venv"
"$APP/.venv/bin/pip" install -q --disable-pip-version-check -r "$SRC/requirements.txt"

# The web page rewrites the config, so it lives in a folder the service can write
# to. The old path stays as a link.
if [ -f "$APP/config.toml" ] && [ ! -L "$APP/config.toml" ]; then
  mv "$APP/config.toml" "$APP/conf/config.toml"
fi
[ -e "$APP/conf/config.toml" ] || cp "$SRC/config.example.toml" "$APP/conf/config.toml"
chown invoicing:invoicing "$APP/conf/config.toml"
chmod 640 "$APP/conf/config.toml"
ln -sfn conf/config.toml "$APP/config.toml"

if [ ! -e "$ENV_FILE" ]; then
  install -m 600 /dev/null "$ENV_FILE"
  echo "GRAPH_CLIENT_SECRET=" > "$ENV_FILE"
fi

# Self-signed, so browsers warn once. It still encrypts the password and bank details.
if [ ! -e "$APP/conf/tls.key" ]; then
  (umask 077 && openssl req -x509 -newkey rsa:2048 -nodes -days 3650 -subj "/CN=$(hostname)" \
    -addext "subjectAltName=DNS:$(hostname)" \
    -keyout "$APP/conf/tls.key" -out "$APP/conf/tls.crt" 2>/dev/null)
  chown invoicing:invoicing "$APP"/conf/tls.*
fi

password=
if [ ! -e "$APP/conf/web-auth.json" ]; then
  password=$(cd "$APP" && runuser -u invoicing -- \
    .venv/bin/python -m invoicing --config conf/config.toml set-password --generate)
fi

install -m 755 "$SRC/deploy/inv" /usr/local/bin/inv
install -m 644 "$SRC"/deploy/tandemos-invoicing{.service,.timer,-web.service} /etc/systemd/system/
systemctl daemon-reload
systemctl enable tandemos-invoicing-web.service
systemctl restart tandemos-invoicing-web.service
[ "$fresh" = no ] || systemctl enable --now tandemos-invoicing.timer

echo
echo "Installed. Web page: https://$(hostname -I | awk '{print $1}'):8443"
if [ -n "$password" ]; then
  echo "Password: $password   (shown once; change it under Settings)"
fi
