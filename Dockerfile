FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN set -eu; driver=""; if [ "$(dpkg --print-architecture)" = amd64 ]; then driver=intel-media-va-driver; fi; \
    apt-get update && apt-get install -y --no-install-recommends ffmpeg $driver \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --system --uid 10001 --create-home spectre \
    && install -d -o spectre -g spectre /state
WORKDIR /app
COPY requirements.txt .
# The spectre-lt client is a few small files. Its daemon runs in a container of its own.
RUN pip install --no-cache-dir -r requirements.txt 'yt-dlp>=2025.10.22' \
        https://github.com/KamyarTaher/spectre-lt/archive/refs/tags/v0.6.5.tar.gz \
    && ffmpeg -hide_banner -h full 2>&1 | grep -q -- '-readrate_initial_burst'
COPY LICENSE ./
COPY server/ server/
COPY web/tv/ web/tv/
USER spectre
ENV SPECTRE_STATE_DIR=/state SPECTRE_MEDIA_DIR=/media
# The bridge needs a container listener. Compose publishes only on host loopback.
ENV SPECTRE_HOST=0.0.0.0 SPECTRE_ALLOWED_HOSTS=localhost,127.0.0.1
EXPOSE 8092
CMD ["python", "-m", "server.app"]
