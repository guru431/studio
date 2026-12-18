#!/bin/bash
set -euo pipefail

profile=current/deploy/docker/host.conf
compose=(/usr/bin/docker compose --env-file "$profile" -f current/deploy/docker/compose.yaml)
container=$("${compose[@]}" ps -q web)
image=$(/usr/bin/docker inspect --format '{{.Image}}' "$container")
media_dir=$(sed -n 's/^STUDIO_MEDIA_DIR=//p' "$profile")
test -n "$media_dir"

outcome=failed
if /usr/bin/docker run --rm --network none --read-only --user 10001:10001 --cap-drop ALL \
    --security-opt no-new-privileges --pids-limit 128 --tmpfs /tmp:mode=1777,size=2g \
    --env-file /etc/studio/studio.env --env STUDIO_MEDIA_DIR=/media \
    --mount "type=bind,src=$media_dir/backup,dst=/media/backup,readonly" \
    --entrypoint python "$image" /opt/studio/app/manage.py rehearse-restore newest; then
    outcome=ok
fi
"${compose[@]}" exec -T web python /opt/studio/app/manage.py record-rehearsal "$outcome"
test "$outcome" = ok
