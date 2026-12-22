#!/bin/bash
# Staged, health-checked image deployment. The database and media are outside images.
set -euo pipefail
NEW=$(dirname "$(readlink -f "$0")")/..
NEW=$(readlink -f "$NEW")
R=$(dirname "$NEW")
REVISION=
CREATE_ADMIN=0
SECRET=0
PREPARE=0
REFRESH_BASE=0
for arg in "$@"; do
    case "$arg" in
        --revision=*) REVISION=${arg#*=} ;;
        --secret-stdin) SECRET=1 ;;
        --init-secret-stdin) SECRET=init ;;
        --admin-stdin) CREATE_ADMIN=1 ;;
        --prepare-only) PREPARE=1 ;;
        --refresh-base) REFRESH_BASE=1 ;;
        *) echo 'studio: unsupported Docker install argument' >&2; exit 1 ;;
    esac
done
if [ "$PREPARE" = 1 ] && [ "$CREATE_ADMIN" = 1 ]; then
    echo 'studio: --prepare-only cannot be combined with --admin-stdin' >&2; exit 1
fi
[[ $REVISION =~ ^[a-f0-9]{40}$ ]] || { echo 'studio: invalid revision' >&2; exit 1; }
[ "$(id -u)" = 0 ] || { echo 'studio: root required' >&2; exit 1; }
# deploy.sh uploads every deployment into its own $R/.incoming-<revision>-<id>.
case "${NEW##*/}" in .incoming-*) ;; *) echo 'studio: install must use an .incoming-* upload' >&2; exit 1 ;; esac
exec 9>"$R/.deploy.lock"
flock -n 9 || { echo 'studio: deployment already running' >&2; exit 1; }

# This file contains validated nonsecret values rendered by render-profile.py. Compose reads them only
# through --env-file: exported values would win over the previous release's file during rollback.
STUDIO_MEDIA_DIR=$(sed -n 's/^STUDIO_MEDIA_DIR=//p' "$NEW/deploy/docker/host.conf")
STUDIO_MEDIA_FSTYPE=$(sed -n 's/^STUDIO_MEDIA_FSTYPE=//p' "$NEW/deploy/docker/host.conf")
[ -n "$STUDIO_MEDIA_DIR" ] || { echo 'studio: STUDIO_MEDIA_DIR missing in host.conf' >&2; exit 1; }
[ "$(findmnt -n -o FSTYPE -T "$STUDIO_MEDIA_DIR")" = "${STUDIO_MEDIA_FSTYPE:-cifs}" ] || {
    echo 'studio: media filesystem does not match the deployment profile' >&2; exit 1;
}
if grep -qx STUDIO_BACKUP_MOUNT=1 "$NEW/deploy/docker/host.conf"; then
    [ "$(findmnt -n -o FSTYPE --mountpoint "$STUDIO_MEDIA_DIR/backup")" = cifs ] || {
        echo 'studio: dedicated CIFS backup mount is unavailable' >&2; exit 1;
    }
fi
check_database_fs() {
    local fstype
    fstype=$(findmnt -n -o FSTYPE -T "$1") || return 1
    case "$fstype" in
        cifs|smb3|nfs|nfs4|'') echo 'studio: SQLite requires local storage' >&2; return 1 ;;
    esac
}
if [ -d /var/lib/studio ]; then check_database_fs /var/lib/studio; else check_database_fs /var/lib; fi
install -d -m 0700 /etc/studio
if [ "$SECRET" != 0 ]; then
    IFS= read -r line || true
    if [ "$SECRET" = init ] && [ -e /etc/studio/studio.env ]; then
        if grep -Eq '^[[:space:]]*(export[[:space:]]+)?STUDIO_DATA_KEY[[:space:]]*=' /etc/studio/studio.env; then
            SECRET=0
        elif [ "$?" != 1 ]; then
            exit 1
        fi
    fi
fi
if [ "$CREATE_ADMIN" = 1 ]; then
    admin_lines=$(cat)
fi
exec </dev/null
if [ "$SECRET" != 0 ]; then
    [[ $line =~ ^STUDIO_DATA_KEY=[A-Za-z0-9_-]{43}=$ ]] || {
        echo 'studio: invalid data key' >&2; exit 1;
    }
    # Explicit --new-secret is the only path that rotates an existing key.
    next=$(mktemp /etc/studio/.studio.env.XXXXXX)
    if printf '%s\n' "$line" > "$next" && {
        if [ -f /etc/studio/studio.env ]; then
            sed -E '/^[[:space:]]*(export[[:space:]]+)?STUDIO_DATA_KEY[[:space:]]*=/d' /etc/studio/studio.env
        fi
    } >> "$next"; then
        mv -f "$next" /etc/studio/studio.env
    else
        rm -f "$next"
        echo 'studio: could not preserve the current environment' >&2
        exit 1
    fi
fi
grep -qE '^STUDIO_DATA_KEY=[A-Za-z0-9_-]{43}=$' /etc/studio/studio.env
install -d -o 10001 -g 10001 -m 0700 /var/lib/studio
check_database_fs /var/lib/studio
install -d -o 10001 -g 10001 -m 0750 /run/studio-docker
install -d -m 0755 /usr/local/share/studio "$R/releases"
install -d -m 0755 /var/lib/studio-https
# Test actual writes before altering the current release.
setpriv --reuid=10001 --regid=10001 --clear-groups mkdir -p -m 0700 "$STUDIO_MEDIA_DIR/.studio-workbench"
probe="$STUDIO_MEDIA_DIR/.studio-workbench/.studio-deploy-$$"
setpriv --reuid=10001 --regid=10001 --clear-groups touch "$probe"
setpriv --reuid=10001 --regid=10001 --clear-groups rm "$probe"
# One check per file: under set -e a failed left side of `A && B` does not stop the script.
for file in studio-agent.zip studio-agent-setup.exe studio-agent-setup.pkg studio-agent-setup.sh studio-agent-agy.exe; do
    [ -s "$NEW/agent/$file" ] || { echo "studio: bridge artifact $file is missing or empty" >&2; exit 1; }
done
version=$(sed -nE 's/^VERSION = "([0-9]+\.[0-9]+\.[0-9]+)"$/\1/p' "$NEW/app/release.py")
[[ $version =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo 'studio: invalid application version' >&2; exit 1; }
build_id=$(date -u +%Y%m%dT%H%M%S)-$(basename "$NEW" | sha256sum | cut -c1-12)
image="arcane.local/studio:$version-$REVISION-$build_id"
# --pull: a newer base image (Debian and Python patches) replaces the cached one. REFRESH: the
# first build of each ISO week reinstalls apt packages. --refresh-base: rebuild every layer now.
build=(docker build --pull --build-arg "STUDIO_VERSION=$version" --build-arg "STUDIO_REVISION=$REVISION" --build-arg "REFRESH=$(date -u +%G-W%V)")
build_network=$(sed -n 's/^STUDIO_BUILD_NETWORK=//p' "$NEW/deploy/docker/host.conf")
case "$build_network" in
    ''|default) ;;
    host) build+=(--network host) ;;
    *) echo 'studio: invalid Docker build network' >&2; exit 1 ;;
esac
if [ "$REFRESH_BASE" = 1 ]; then build+=(--no-cache); fi
"${build[@]}" -t "$image" -f "$NEW/deploy/docker/Dockerfile" "$NEW"
if grep -q '^  ingress:$' "$NEW/deploy/docker/compose.yaml"; then
    "${build[@]}" --target ingress -t "$image-ingress" -f "$NEW/deploy/docker/Dockerfile" "$NEW"
fi
printf '\nSTUDIO_IMAGE=%s\n' "$image" >> "$NEW/deploy/docker/host.conf"
incoming=(docker compose --env-file "$NEW/deploy/docker/host.conf" -f "$NEW/deploy/docker/compose.yaml")
"${incoming[@]}" config --quiet
if [ "$PREPARE" = 1 ]; then
    printf 'studio: image %s prepared; application was not started\n' "$REVISION"
    exit 0
fi

# A one-off command checks the actual mounted database even if the old web is stopped.
"${incoming[@]}" run --rm --no-deps -T --entrypoint python web /opt/studio/app/manage.py migration-backup || {
    echo 'studio: backup before the schema change failed; the previous release was kept' >&2; exit 1;
}

release="$R/releases/$REVISION-$build_id"
previous=
if [ -L "$R/current" ]; then previous=$(readlink -f "$R/current" || true); fi
# Without this check a missing current resolved to its own path and a failed first start linked
# current to itself.
[ -d "$previous" ] || previous=
if [ -n "$previous" ]; then
    previous_image=$(sed -n 's/^STUDIO_IMAGE=//p' "$previous/deploy/docker/host.conf")
    previous_id=$(docker image inspect --format '{{.Id}}' "$previous_image")
fi
mv "$NEW" "$release"
switch_dir=$(mktemp -d "$R/.current-next.XXXXXX")
trap 'rm -f -- "$switch_dir/link"; rmdir -- "$switch_dir"' EXIT
switch_current() {
    ln -sT -- "$1" "$switch_dir/link"
    mv -Tf -- "$switch_dir/link" "$R/current"
}
switch_current "$release"
compose=(docker compose --env-file "$R/current/deploy/docker/host.conf" -f "$R/current/deploy/docker/compose.yaml")
if ! "${compose[@]}" up -d --no-build --remove-orphans --wait --wait-timeout 90; then
    echo 'studio: new release failed health checks' >&2
    if [ -n "$previous" ]; then
        switch_current "$previous"
        "${compose[@]}" up -d --no-build --remove-orphans --wait --wait-timeout 90
        for attempt in 1 2 3 4 5; do
            restored_web=$("${compose[@]}" ps --status running --quiet web) || {
                echo 'studio: could not query the restored web container' >&2; exit 1;
            }
            [ -z "$restored_web" ] || break
            [ "$attempt" = 5 ] || sleep 1
        done
        [ -n "$restored_web" ] || {
            echo 'studio: restored web container is not running' >&2; exit 1;
        }
        restored_id=$(docker inspect --format '{{.Image}}' "$restored_web") || {
            echo 'studio: could not inspect the restored web container' >&2; exit 1;
        }
        [ "$restored_id" = "$previous_id" ] || {
            echo 'studio: rollback image verification failed' >&2; exit 1;
        }
        echo 'studio: previous image restored; database retained' >&2
    else
        "${compose[@]}" stop --timeout 20 || true
        [ ! -L "$R/current" ] || unlink "$R/current"
    fi
    exit 1
fi
if [ -n "$previous" ]; then
    ln -sfn "$previous" "$R/previous"
fi
install -m 0644 "$release/deploy/docker/studio-docker.service" /etc/systemd/system/studio-docker.service
install -m 0644 "$release/deploy/docker/studio-docker-start.service" /etc/systemd/system/studio-docker-start.service
install -m 0644 "$release/deploy/docker/studio-backup.service" /etc/systemd/system/studio-backup.service
install -m 0644 "$release/deploy/studio-backup.timer" /etc/systemd/system/studio-backup.timer
systemctl enable --no-reload studio-docker-start.service studio-backup.timer
# Remove the legacy boot link only after the retrying starter is enabled.
if [ "$(systemctl is-enabled studio-docker.service || true)" = enabled ]; then
    systemctl disable --no-reload studio-docker.service
fi
install -m 0644 "$release/deploy/docker/studio-rehearsal."{service,timer} /etc/systemd/system/
systemctl daemon-reload
if grep -qx STUDIO_REHEARSAL=1 "$release/deploy/docker/host.conf"; then
    systemctl enable --now studio-rehearsal.timer
else
    systemctl disable --now studio-rehearsal.timer
fi
systemctl start studio-docker-start.service studio-docker.service studio-backup.timer
if [ "$CREATE_ADMIN" = 1 ]; then
    printf '%s\n' "$admin_lines" | "${compose[@]}" exec -T web python /opt/studio/app/manage.py create-admin
    unset admin_lines
fi

prune_releases() {
    # Keep current and previous for rollback. Read their actual tags first; an unreadable config
    # forbids cleanup. Enumerating images also finds leftovers of prepare-only/failed deployments.
    local dir name image images status=0 removed=0 kept=()
    for name in current previous; do
        dir="$R/$name"
        if [ ! -e "$dir" ] && [ ! -L "$dir" ]; then continue; fi
        image=$(sed -n 's/^STUDIO_IMAGE=//p' "$dir/deploy/docker/host.conf") || return 1
        [[ $image =~ ^(arcane\.local/)?studio:([0-9]+\.[0-9]+\.[0-9]+-)?[a-f0-9]{40}(-[0-9]{8}T[0-9]{6}-[a-f0-9]{12})?$ ]] || return 1
        kept+=("$image" "$image-ingress")
    done
    [ "${#kept[@]}" -gt 0 ] || return 1
    images=$(docker image ls --filter 'reference=arcane.local/studio:*' --filter 'reference=studio:*' \
        --format '{{.Repository}}:{{.Tag}}') || return 1
    for dir in "$R"/releases/*; do
        name=${dir##*/}
        [[ $name =~ ^[a-f0-9]{40}-[0-9]{8}T[0-9]{6}(-[0-9a-f]{12})?$ ]] || continue
        if [ ! -d "$dir" ] || [ -L "$dir" ] || [ "$dir" -ef "$R/current" ] || [ "$dir" -ef "$R/previous" ]; then continue; fi
        if rm -rf -- "$dir"; then removed=$((removed + 1)); else status=1; fi
    done
    while IFS= read -r image; do
        [[ $image =~ ^(arcane\.local/)?studio:[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$ ]] || continue
        if printf '%s\n' "${kept[@]}" | grep -Fxq -- "$image"; then continue; fi
        # No --force: Docker protects images referenced by any other container.
        docker image rm "$image" >/dev/null || status=1
    done <<< "$images"
    docker image prune -f --filter label=org.opencontainers.image.title=Studio --filter until=168h >/dev/null || status=1
    # Leave the shared build cache to BuildKit GC. Manual pruning can invalidate unrelated layers (moby/buildkit#7193).
    printf 'studio: removed %d old releases\n' "$removed"
    return "$status"
}
prune_releases || echo 'studio: cleanup of old releases or images failed; the new release is healthy' >&2
printf 'studio: Docker release %s is healthy\n' "$REVISION"
