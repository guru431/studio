FROM python:3.13-slim-trixie
RUN apt-get update && apt-get install -y --no-install-recommends \
      ca-certificates chromium fonts-dejavu-core fonts-liberation \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 studio \
    && useradd --uid 10001 --gid 10001 --no-create-home studio
WORKDIR /opt/studio/deploy
COPY requirements.txt constraints.txt ./
RUN grep '^markdown-it-py==' requirements.txt > renderer-requirements.txt \
    && python -m pip install --no-cache-dir -c constraints.txt -r renderer-requirements.txt
COPY deploy/md2pdf.py deploy/md2pdf.sha256 deploy/md2pdf.LICENSE deploy/chromium-offline.sh ./
RUN python -c "import hashlib, pathlib; p=pathlib.Path; assert hashlib.sha256(p('md2pdf.py').read_bytes()).hexdigest() == p('md2pdf.sha256').read_text().strip()" \
    && chmod 0555 chromium-offline.sh
USER 10001:10001
