FROM nginx@sha256:3028fc1419f99b95c1c69f844bbaf49dc1b881750c51b497fc721ac4f02a14e6

RUN set -eu; \
    apk add --no-cache --upgrade 'zlib>=1.3.2-r1'; \
    apk query --from installed --fields name,version --format json '*'; \
    nginx -v

# Allow nginx workers to access the host API socket.
RUN addgroup -S -g 60000 progcons-api \
    && addgroup nginx progcons-api \
    && id nginx
