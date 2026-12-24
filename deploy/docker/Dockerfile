FROM debian:trixie-slim AS ingress
ARG REFRESH=none
RUN apt-get update && apt-get install -y --no-install-recommends nginx-light curl \
    && rm -rf /var/lib/apt/lists/*
USER 10001:10001

FROM debian:trixie-slim AS vot
ARG REFRESH=none
RUN apt-get update && apt-get install -y --no-install-recommends npm ca-certificates \
    && rm -rf /var/lib/apt/lists/*
COPY deploy/docker/vot/ /opt/studio/vot/
RUN npm ci --prefix /opt/studio/vot --omit=dev --ignore-scripts --no-audit --no-fund

FROM rust:1.90-slim-trixie AS server-core
WORKDIR /build
COPY app/studio_native/Cargo.toml app/studio_native/Cargo.lock ./
COPY app/studio_native/src ./src
RUN --mount=type=cache,target=/usr/local/cargo/registry,sharing=locked \
    PYO3_NO_PYTHON=1 PYO3_BUILD_EXTENSION_MODULE=1 cargo build --release --locked

FROM python:3.13-slim-trixie AS studio
LABEL org.opencontainers.image.title="Studio"

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
# install-docker.sh passes the ISO week: the first build of each week misses the cache here and
# installs current Debian security updates. `docker build --pull` refreshes the base image itself.
ARG REFRESH=none
# On a layer cache miss, reuse already downloaded packages. Keep apt's cleanup config in the image.
RUN --mount=type=cache,id=studio-trixie-apt,target=/var/cache/apt/archives,sharing=locked \
    set -eu; \
    cleanup=/etc/apt/apt.conf.d/docker-clean; \
    if [ -f "$cleanup" ]; then \
        mv "$cleanup" /etc/apt/docker-clean; \
        trap 'mv /etc/apt/docker-clean "$cleanup"' EXIT; \
    fi; \
    apt-get update; \
    apt-get install -y --no-install-recommends \
       ca-certificates chromium curl fonts-dejavu-core fonts-liberation ffmpeg libseccomp2 nodejs util-linux \
       libreoffice-writer libreoffice-calc libreoffice-impress libarchive-tools calibre djvulibre-bin \
       ocrmypdf tesseract-ocr-osd tesseract-ocr tesseract-ocr-rus tesseract-ocr-eng; \
    rm -rf /var/lib/apt/lists/*; \
    groupadd --gid 10001 studio; \
    useradd --uid 10001 --gid 10001 --no-create-home studio
WORKDIR /opt/studio
COPY requirements.txt constraints.txt ./
# yt-dlp with its `default` extra (yt-dlp-ejs) and deno, the JavaScript runtime YouTube now requires;
# versions of deno and the extra's packages are in constraints.txt, raising yt-dlp — deploy-docker.md.
RUN pip install --no-cache-dir -r requirements.txt -c constraints.txt "yt-dlp[default]==2026.12.12" deno
COPY --from=vot /opt/studio/vot /opt/studio/vot
RUN ln -s /opt/studio/vot/node_modules/.bin/vot-cli-live /usr/local/bin/vot-cli-live
# The Media worker executes the same runners as video-tools. Keep the paths and digests pinned.
RUN set -eu; \
    base='https://raw.githubusercontent.com/guru431/video-tools/6aad126a15b36ff9fe2c2e1148e4a945b4780eac'; \
    dir=/opt/studio/video-tools; \
    install -d "$dir/ffmpeg" "$dir/yt-dlp"; \
    fetch() { \
        curl --fail --silent --show-error --retry 3 --connect-timeout 10 --max-time 60 \
            "$base/$1" -o "$dir/$1"; \
        printf '%s  %s\n' "$2" "$dir/$1" | sha256sum --check --status; \
    }; \
    fetch ffmpeg/FFmpeg_Converter_run_v21.sh 53043d9b6232cae73383136e59e99451190f08b3251ae35248fc97c292a8db03; \
    fetch ffmpeg/FFmpeg_Converter_script.sh 9489938a5f211d2fb21f60424c7c398bffdc7a7fabd2a45e6d3c6b73fce3b733; \
    fetch ffmpeg/remote_client.sh 0bec9a66e54a31ba1020736915a2c02e9861096013801a6a5489259f2f32c034; \
    fetch ffmpeg/asr_client.sh e512e9e258bd7f25fd246b325d101442bc96df8310eb5a3989ee3e99362d73a2; \
    fetch yt-dlp/Downloading_from_YouTube_v21.sh 337cc3dc2e1c11bb6560db335bf6ee91f67deb822d9b94cc5f80092199e6ae32
RUN install -d -m 0700 -o 10001 -g 10001 /var/lib/studio-media \
    && install -m 0600 -o 10001 -g 10001 /dev/null /var/lib/studio-media/.initialized
COPY app ./app
COPY --from=server-core /build/target/release/lib_core.so ./app/studio_native/_core.so
RUN python -c "from app.studio_native import core; assert core.__name__.endswith('._core')"
COPY docs/guide.ru.md ./docs/guide.ru.md
COPY deploy/md2pdf.py deploy/md2pdf.sha256 deploy/chromium-offline.sh ./deploy/
COPY deploy/md2pdf.LICENSE ./deploy/
RUN cd deploy && echo "$(cat md2pdf.sha256)  md2pdf.py" | sha256sum --check --status
COPY deploy/docker/entrypoint.sh ./deploy/docker/entrypoint.sh
COPY agent/studio-agent.zip agent/studio-agent-setup.exe agent/studio-agent-setup.pkg agent/studio-agent-setup.sh agent/studio-agent-agy.exe ./agent/
ARG STUDIO_REVISION=development
ARG STUDIO_VERSION=development
ENV STUDIO_REVISION=$STUDIO_REVISION
LABEL org.opencontainers.image.version=$STUDIO_VERSION \
      org.opencontainers.image.revision=$STUDIO_REVISION
USER 10001:10001
ENTRYPOINT ["/bin/sh", "/opt/studio/deploy/docker/entrypoint.sh"]
CMD ["python", "-m", "uvicorn", "main:app", "--app-dir", "/opt/studio/app", "--uds", "/run/studio/web.sock", "--no-access-log", "--no-proxy-headers", "--timeout-graceful-shutdown", "10", "--ws-max-size", "50332672", "--ws-ping-interval", "20", "--ws-ping-timeout", "20"]
