#!/bin/bash
set -euo pipefail

profile=current/deploy/docker/host.conf
compose=(/usr/bin/docker compose --env-file "$profile" -f current/deploy/docker/compose.yaml)
outcome=failed
if container=$("${compose[@]}" ps -q web) && test -n "$container" &&
    image=$(/usr/bin/docker inspect --format '{{.Image}}' "$container") &&
    media_dir=$(/usr/bin/docker inspect --format '{{range .Mounts}}{{if eq .Destination "/media"}}{{.Source}}{{end}}{{end}}' "$container") &&
    test -n "$media_dir" &&
    /usr/bin/docker run --rm --network none --read-only --user 10001:10001 --cap-drop ALL \
    --security-opt no-new-privileges --pids-limit 128 --tmpfs /tmp:mode=1777,size=2g \
    --env-file /etc/studio/studio.env --env STUDIO_MEDIA_DIR=/media \
    --mount "type=bind,src=$media_dir/backup,dst=/media/backup,readonly" \
    --entrypoint python "$image" /opt/studio/app/manage.py rehearse-restore newest; then
    outcome=ok
fi
if ! "${compose[@]}" exec -T web python /opt/studio/app/manage.py record-rehearsal "$outcome"; then
    echo "Studio: recording rehearsal ($outcome) without the web service" >&2
    "${compose[@]}" run --rm --no-deps --pull never -T --entrypoint python web \
        /opt/studio/app/manage.py record-rehearsal "$outcome"
fi
test "$outcome" = ok
