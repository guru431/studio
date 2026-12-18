#!/bin/bash
set -euo pipefail
source_dir=$(dirname "$(readlink -f "$0")")
target=/etc/studio/managed-https
exec 9>/etc/studio/.proxy.lock
flock -n 9 || { echo 'studio: proxy configuration in progress' >&2; exit 1; }
/usr/bin/python3 -I -c 'from cryptography import x509; assert hasattr(x509.Certificate, "verify_directly_issued_by")'
install -d -m 0700 "$target"
/usr/bin/python3 -I - "$source_dir/policy.json" "$target/site.conf" <<'PY'
import json, pathlib, sys
policy = json.loads(pathlib.Path(sys.argv[1]).read_bytes())
site = pathlib.Path(sys.argv[2])
if site.exists() and "allowed_suffixes" in policy:
    domains = [line.split()[2] for line in site.read_text().splitlines() if line.startswith("Define STUDIO_HTTPS_DOMAIN ")]
    if len(domains) != 1 or not any(domains[0] == s or domains[0].endswith("." + s) for s in policy["allowed_suffixes"]):
        sys.exit("studio: active HTTPS domain is outside the new policy")
PY
install -m 0600 "$source_dir/apply.py" "$source_dir/policy.json" "$target/"
socket_unit=studio-https.socket
restart=0
if ! cmp -s "$source_dir/$socket_unit" "/etc/systemd/system/$socket_unit"; then restart=1; fi
install -m 0644 "$source_dir/studio-https.socket" "$source_dir/studio-https@.service" /etc/systemd/system/
systemctl daemon-reload
systemctl enable "$socket_unit"
if [ "$restart" = 1 ]; then
    systemctl restart "$socket_unit"
else
    systemctl start "$socket_unit"
fi
systemctl is-active --quiet "$socket_unit"
[ "$(stat -c '%u:%g:%a' /var/lib/studio-https/apply.sock)" = 10001:10001:600 ]
