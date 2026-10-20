# syntax=docker/dockerfile:1.7
FROM python:3.12-slim-bookworm AS builder

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1 \
    VIRTUAL_ENV=/opt/venv

RUN python -m venv "$VIRTUAL_ENV"
ENV PATH="$VIRTUAL_ENV/bin:$PATH"

WORKDIR /build
COPY pyproject.toml README.md ./
COPY src ./src
RUN python -m pip install --upgrade pip setuptools wheel \
    && python -m pip install ".[api,ui,embedding,browser]"

FROM python:3.12-slim-bookworm AS runtime

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    VIRTUAL_ENV=/opt/venv \
    PATH="/opt/venv/bin:$PATH" \
    TZ=Asia/Seoul \
    HF_HOME=/home/progcons/.cache/huggingface

COPY --from=builder /opt/venv /opt/venv

# Chromium is required only by sources configured with kind=browser. Keeping it
# in the common image lets scheduler/API/UI use one immutable release image.
RUN playwright install --with-deps chromium \
    && groupadd --gid 10001 progcons \
    && useradd --uid 10001 --gid 10001 --create-home --shell /usr/sbin/nologin progcons

WORKDIR /app
COPY --chown=progcons:progcons . .
RUN mkdir -p /app/data/comment_inbox /home/progcons/.cache/huggingface \
    && chown -R progcons:progcons /app/data /home/progcons

USER progcons
EXPOSE 8000 8501

CMD ["python", "-m", "uvicorn", "progcons.api:app", "--host", "0.0.0.0", "--port", "8000"]
