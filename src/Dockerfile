FROM ghcr.io/astral-sh/uv:0.13.13@sha256:b22461f453ec935bce4a4c3f81f6a0b108868936a28d19ba268187a561bb27af AS uv
FROM python:3.15-slim-trixie@sha256:08a4c22c92b79ec821a7ad49768480039ee5b7accac3955228e75366e30abc8e AS python-base

FROM python-base AS dependencies
WORKDIR /build
COPY --from=uv /uv /usr/local/bin/uv
COPY pyproject.toml uv.lock ./
RUN uv export --locked --no-dev --no-emit-project --format requirements-txt \
        --output-file /tmp/tech-checker-requirements.txt \
    && python -m venv --without-pip /opt/venv \
    && uv --no-cache pip sync --python /opt/venv/bin/python \
        --require-hashes --only-binary :all: \
        /tmp/tech-checker-requirements.txt \
    && rm /tmp/tech-checker-requirements.txt

FROM python-base AS runtime
WORKDIR /opt/tech-checker

COPY debian-snapshot.sources /etc/apt/sources.list.d/debian.sources

# Pin the signed indexes that authenticate FFmpeg and its dependency hashes.
RUN apt-get update \
    && (cd /var/lib/apt/lists \
        && printf '%s\n' \
            'bfacad4ca61899ce20d4a0d439f29339f66541561b67506364efb88e27dee870  snapshot.debian.org_archive_debian_20261208T000000Z_dists_trixie_InRelease' \
            'ca201fcffffd18506ff3d6fa5bb24e7745662fc1650cda2e28fcee0a7535d3fe  snapshot.debian.org_archive_debian-security_20261208T000000Z_dists_trixie-security_InRelease' \
        | sha256sum --check --strict) \
    && apt-get install -y --no-install-recommends 'ffmpeg=7:7.1.6-0+deb13u1' \
    && rm -rf /var/lib/apt/lists/*

COPY --from=dependencies /opt/venv /opt/venv
COPY app/ ./app/

CMD ["/opt/venv/bin/python", "-m", "app"]
