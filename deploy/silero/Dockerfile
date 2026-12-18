FROM python:3.13-slim-trixie

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /opt/silero
ARG REFRESH=none
RUN apt-get update \
    && apt-get install -y --no-install-recommends curl ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 silero && useradd --uid 10001 --gid 10001 --no-create-home silero
COPY constraints.txt ./
RUN pip install --no-cache-dir -r constraints.txt \
    && pip install --no-cache-dir --no-deps --index-url https://download.pytorch.org/whl/cpu torch==2.15.0+cpu \
    && pip check && python -c 'import torch; assert torch.tensor([1]).numpy()[0] == 1'
RUN curl --fail --silent --show-error --location --retry 3 --max-time 180 \
        https://models.silero.ai/models/tts/ru/v5_6_ru.pt -o model.pt \
    && echo '04cc9b1d08ce38bcaa9d02c488d80d3e6806d17f7eaa7c95982f36a3cbf50b2e  model.pt' | sha256sum --check
COPY server.py ./
USER 10001:10001
CMD ["python", "-m", "uvicorn", "server:app", "--host", "0.0.0.0", "--port", "8080", "--no-access-log"]
