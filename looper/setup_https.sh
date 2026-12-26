#!/bin/sh
# Run ON THE PI:  sudo /opt/jambox/looper/setup_https.sh <name>   for <name>.duckdns.org
# Points the name at this Pi's LAN address, gets a Let's Encrypt certificate (proved
# over DNS, so no open ports) and leaves it where the looper reads it. certbot's timer
# renews it. Safe to run again, e.g. after the Pi's address changes.
set -eu
[ "$(id -u)" = 0 ] || { echo "run with sudo"; exit 1; }
name=${1:-}
name=${name%.duckdns.org}
case $name in ""|*[!a-z0-9-]*) echo "usage: sudo /opt/jambox/looper/setup_https.sh <name>"; exit 1 ;; esac
dest=/var/lib/jambox/certs
env=/etc/letsencrypt/duckdns.env

apt-get update
apt-get install -y certbot curl

if [ -z "${DUCKDNS_TOKEN:-}" ]; then
  printf 'DuckDNS token (not shown): '
  stty -echo; read -r DUCKDNS_TOKEN; stty echo; echo
fi
case $DUCKDNS_TOKEN in ""|*[!a-f0-9-]*) echo "that does not look like a DuckDNS token"; exit 1 ;; esac

install -d /etc/letsencrypt
(umask 077; printf 'NAME=%s\nTOKEN=%s\nDEST="%s"\n' "$name" "$DUCKDNS_TOKEN" "$dest" > $env)

# curl reads the address from stdin, which keeps the token out of the process list.
cat > /etc/letsencrypt/duckdns-set.sh <<'HOOK'
#!/bin/sh
# duckdns-set.sh ip=1.2.3.4 | txt=value
. /etc/letsencrypt/duckdns.env
reply=$(printf 'url = "https://www.duckdns.org/update?domains=%s&token=%s&%s"\n' "$NAME" "$TOKEN" "$1" | curl -fsS -K -)
[ "$reply" = OK ] || { echo "DuckDNS refused the update: check the name and token" >&2; exit 1; }
HOOK
cat > /etc/letsencrypt/duckdns-auth.sh <<'HOOK'
#!/bin/sh
/etc/letsencrypt/duckdns-set.sh "txt=$CERTBOT_VALIDATION" && sleep 60
HOOK
cat > /etc/letsencrypt/duckdns-deploy.sh <<'HOOK'
#!/bin/sh
set -e
. /etc/letsencrypt/duckdns.env
# The key is readable by whoever owns the data folder (the service's user).
owner=$(stat -c %U "$DEST/..")
[ -d "$DEST" ] || install -d -g "$(stat -c %G "$DEST/..")" "$DEST"
install -m 640 -o "$owner" -g "$(stat -c %G "$DEST")" "$RENEWED_LINEAGE/privkey.pem" "$DEST/server.key"
install -m 644 "$RENEWED_LINEAGE/fullchain.pem" "$DEST/server.crt"
echo "$NAME.duckdns.org" > "$DEST/name"
chmod 644 "$DEST/name"
HOOK
chmod 700 /etc/letsencrypt/duckdns-*.sh

ip=$(ip -4 route get 1.1.1.1 | sed -n 's/.* src \([0-9.]*\).*/\1/p')
[ -n "$ip" ] || { echo "no network"; exit 1; }
/etc/letsencrypt/duckdns-set.sh "ip=$ip"

domain=$name.duckdns.org
certbot certonly --manual --preferred-challenges dns --non-interactive \
  --manual-auth-hook /etc/letsencrypt/duckdns-auth.sh \
  --deploy-hook /etc/letsencrypt/duckdns-deploy.sh \
  --agree-tos --register-unsafely-without-email --keep-until-expiring -d "$domain"
# Also when the certificate was already there, so dest is always filled in.
RENEWED_LINEAGE=/etc/letsencrypt/live/$domain /etc/letsencrypt/duckdns-deploy.sh
systemctl restart jambox-looper   # it only looks for a first certificate when it starts

echo
echo "Done: https://$domain:8443  ($ip)"
[ "$(getent ahostsv4 "$domain" | sed -n '1s/ .*//p')" = "$ip" ] ||
  echo "But $domain does not resolve to $ip from here. If it still does not in a few
minutes, allow it in the router's DNS rebinding protection."
