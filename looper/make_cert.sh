#!/bin/sh
# Make the https certificate that lets a phone use its mic on the looper page.
#   ./make_cert.sh [name ...]      names or IPs you open the page with; default <this host>.local
# The signing key is thrown away afterwards, so a phone that trusts ca.crt trusts this
# one server certificate and nothing else can be added later. Run again to renew
# (825 days, the most iOS allows), then install the new ca.crt on the phone.
set -eu
cd "$(dirname "$0")"
[ $# -gt 0 ] || set -- "$(hostname -s).local"
out=${LOOPER_CERTS:-certs}
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
umask 077
mkdir -p "$out"

san=
for n in "$@"; do
  case $n in
    *[!0-9.]*) san="$san${san:+,}DNS:$n" ;;
    *)         san="$san${san:+,}IP:$n" ;;
  esac
done

cat > "$tmp/conf" <<CONF
[req]
distinguished_name = dn
prompt = no
[dn]
CN = jambox looper ($1)
[ca]
basicConstraints = critical,CA:TRUE,pathlen:0
keyUsage = critical,keyCertSign
subjectKeyIdentifier = hash
[server]
basicConstraints = critical,CA:FALSE
keyUsage = critical,digitalSignature,keyEncipherment
extendedKeyUsage = serverAuth
subjectAltName = $san
CONF

openssl req -x509 -newkey rsa:2048 -nodes -days 825 -sha256 -config "$tmp/conf" -extensions ca \
  -keyout "$tmp/ca.key" -out "$out/ca.crt" 2>/dev/null
openssl req -new -newkey rsa:2048 -nodes -config "$tmp/conf" -subj "/CN=$1" \
  -keyout "$out/server.key" -out "$tmp/server.csr" 2>/dev/null
openssl x509 -req -in "$tmp/server.csr" -CA "$out/ca.crt" -CAkey "$tmp/ca.key" -set_serial "$(date +%s)" \
  -days 825 -sha256 -extfile "$tmp/conf" -extensions server -out "$out/server.crt" 2>/dev/null
chmod 644 "$out/ca.crt" "$out/server.crt"
echo "Made $out/ for: $san"
