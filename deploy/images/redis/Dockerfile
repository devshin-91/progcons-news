FROM redis@sha256:858f009f9709ce576febc734aa78b8f6d624b82571f9ddb6bda4377c833b3499

RUN set -eu; \
    apk add --no-cache --upgrade \
      'libcrypto3>=3.3.7-r2' 'libssl3>=3.3.7-r2' 'zlib>=1.3.2-r1'; \
    redis-server --version
