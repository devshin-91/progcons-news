FROM postgres@sha256:74935e72241653ca55e0414067e6d8763aceb8a810eb51b452253ec3dcfc4336

RUN set -eu; \
    apt-get -o APT::Update::Error-Mode=any update; \
    apt-get install -y --no-install-recommends --no-remove --only-upgrade liblzma5 xz-utils; \
    for package in liblzma5 xz-utils; do \
      installed="$(dpkg-query -W -f '${Version}' "$package")"; \
      dpkg --compare-versions "$installed" ge '5.8.1-1+deb13u2'; \
    done; \
    test "$(dpkg-query -W -f '${Version}' libc6)" = '2.41-12+deb13u4'; \
    test "$(id -u postgres)" = 999; \
    test "$(id -g postgres)" = 999; \
    test -f /usr/local/bin/gosu; \
    rm /usr/local/bin/gosu; \
    rm -rf /var/lib/apt/lists/*; \
    postgres --version | grep -E ' 18\.'

USER postgres:postgres
