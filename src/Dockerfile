FROM ghcr.io/astral-sh/uv:0.13.13@sha256:b22461f453ec935bce4a4c3f81f6a0b108868936a28d19ba268187a561bb27af AS uv
FROM python:3.15-slim-trixie@sha256:08a4c22c92b79ec821a7ad49768480039ee5b7accac3955228e75366e30abc8e AS python-base

FROM python-base AS dependencies
WORKDIR /build
COPY --from=uv /uv /usr/local/bin/uv
COPY pyproject.toml uv.lock ./
RUN uv export --locked --no-default-groups --no-emit-project --format requirements-txt \
        --output-file /tmp/tech-checker-requirements.txt \
    && python -m venv --without-pip /opt/venv \
    && uv --no-cache pip sync --python /opt/venv/bin/python \
        --require-hashes --only-binary :all: \
        /tmp/tech-checker-requirements.txt \
    && rm /tmp/tech-checker-requirements.txt

FROM gcc:15.3.0-trixie@sha256:153dc8ba4da632a9f113a39462b37232aeae478ec5d47e0b6d909bece4a65511 AS ffmpeg-build
WORKDIR /build/ffmpeg

COPY vendor/ffmpeg/ ./
ARG FFMPEG_BUILD_JOBS=2
# The GCC image does not include NASM.
RUN ./configure \
        --disable-autodetect \
        --disable-debug \
        --disable-doc \
        --disable-programs \
        --disable-x86asm \
        --enable-ffmpeg \
        --enable-ffprobe \
        --enable-zlib \
    && make -j"${FFMPEG_BUILD_JOBS}" ffmpeg ffprobe

FROM python-base AS runtime
WORKDIR /opt/tech-checker

COPY --from=ffmpeg-build /build/ffmpeg/ffmpeg /build/ffmpeg/ffprobe /usr/local/bin/
RUN ffmpeg -version && ffprobe -version

COPY --from=dependencies /opt/venv /opt/venv
COPY app/ ./app/

CMD ["/opt/venv/bin/python", "-m", "app"]
