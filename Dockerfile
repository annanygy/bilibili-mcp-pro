FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    BILI_STATE_DIR=/data/state BILI_DOWNLOAD_DIR=/data/downloads
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 bili && useradd --uid 10001 --gid bili --create-home bili \
    && install -d -m 0700 -o bili -g bili /data/state /data/downloads
WORKDIR /app
COPY pyproject.toml README.md LICENSE LICENSE-Bilibili-Agent-mcp.txt NOTICE ./
COPY src/bilibili_mcp_pro/*.py ./src/bilibili_mcp_pro/
RUN python -m pip install --no-cache-dir .
USER bili
CMD ["sleep", "infinity"]
