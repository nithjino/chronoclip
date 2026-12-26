FROM python:3.13-slim@sha256:6771159cd4fa5d9bba1258caf0b82e6b73458c694d178ad97c5e925c2d0e1a91 AS builder

COPY --from=ghcr.io/astral-sh/uv:0.11.30@sha256:93b61e21202b1dab861092748e46bbd6e0e41dd84f59b9174efd2353186e1b47 /uv /uvx /bin/

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

WORKDIR /app
COPY pyproject.toml uv.lock README.md LICENSE ./
RUN uv sync --frozen --no-dev --no-install-project
COPY chronoclip ./chronoclip
RUN uv sync --frozen --no-dev --no-editable

# Debian's ffmpeg has no VMAF. These month-end builds stay available for two years; update both together.
FROM scratch AS ffmpeg-amd64
ADD --checksum=sha256:e74164b65c9ea1487ace76af2c1ff7b3b1476bd4d62bd584b0fd986e0a8f3222 \
    https://github.com/BtbN/FFmpeg-Builds/releases/download/autobuild-2026-11-30-12-45/ffmpeg-n8.1.3-1018-g945159fc5b-linux64-gpl-shared-8.1.tar.xz /ffmpeg.tar.xz

FROM scratch AS ffmpeg-arm64
ADD --checksum=sha256:3cf9679bd93da40c3c0baa18ad2ecff319e9a2ebca69633aa4b6095340bf1171 \
    https://github.com/BtbN/FFmpeg-Builds/releases/download/autobuild-2026-11-30-12-45/ffmpeg-n8.1.3-1018-g945159fc5b-linuxarm64-gpl-shared-8.1.tar.xz /ffmpeg.tar.xz

FROM ffmpeg-${TARGETARCH} AS ffmpeg-archive

FROM builder AS ffmpeg
COPY --from=ffmpeg-archive /ffmpeg.tar.xz /tmp/
RUN python -m tarfile -e /tmp/ffmpeg.tar.xz /tmp \
    && mkdir -p /ffmpeg/bin \
    && mv /tmp/ffmpeg-*/lib /ffmpeg/lib \
    && rm -rf /ffmpeg/lib/pkgconfig \
    && mv /tmp/ffmpeg-*/bin/ffmpeg /tmp/ffmpeg-*/bin/ffprobe /ffmpeg/bin/

FROM python:3.13-slim@sha256:6771159cd4fa5d9bba1258caf0b82e6b73458c694d178ad97c5e925c2d0e1a91

LABEL org.opencontainers.image.source=https://github.com/nithjino/chronoclip \
      org.opencontainers.image.licenses=MIT

ENV HOME=/home/chronoclip \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TIMELAPSE_WEB_DATA_DIR=/data \
    TIMELAPSE_WEB_OUTPUT_DIR=/data/exports \
    TIMELAPSE_WEB_HOST=0.0.0.0 \
    TIMELAPSE_WEB_PORT=8000

RUN apt-get update \
    && apt-get install --yes --no-install-recommends tzdata libva-drm2 mesa-va-drivers \
    && if [ "$(dpkg --print-architecture)" = amd64 ]; then \
         apt-get install --yes --no-install-recommends intel-media-va-driver i965-va-driver; fi \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 1000 chronoclip \
    # Compose can run the container as any user, and the saved Protect session lives in the home folder.
    && chmod 1777 /home/chronoclip \
    && mkdir -p /data/exports \
    && chown -R chronoclip: /data

COPY --from=ffmpeg /ffmpeg /usr/local
RUN ldconfig
COPY --from=builder /app/.venv /app/.venv

ENV PATH="/app/.venv/bin:$PATH"

USER chronoclip
WORKDIR /app
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=3)"]

CMD ["chronoclip"]
