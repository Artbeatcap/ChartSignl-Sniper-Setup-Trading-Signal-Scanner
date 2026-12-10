FROM python:3.12-slim

WORKDIR /app

# Install cron and Eastern time data. Cron reads /etc/localtime, not CRON_TZ.
RUN apt-get update && apt-get install -y --no-install-recommends cron tzdata && \
    ln -sfn /usr/share/zoneinfo/America/New_York /etc/localtime && \
    echo America/New_York > /etc/timezone && \
    rm -rf /var/lib/apt/lists/*

ENV TZ=America/New_York

# Dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# App code
COPY *.py ./
COPY catalyst_events.json ./
COPY CATALYST_RERATING.md ./

# Seed data dir so bind-mount target exists; host ./data overlays at runtime.
RUN mkdir -p /app/data
COPY data/ /app/data/

# Schedule: deploy/crontab. Entrypoint runs `crontab /app/deploy/crontab` on start (survives rebuild).
RUN mkdir -p /app/deploy
COPY deploy/crontab /app/deploy/crontab
COPY deploy/crontab /etc/cron.d/setup-sniper
RUN chmod 0644 /etc/cron.d/setup-sniper

COPY deploy/entrypoint.sh /entrypoint.sh
RUN sed -i 's/\r$//' /entrypoint.sh && chmod +x /entrypoint.sh

HEALTHCHECK --interval=60s --timeout=10s --retries=3 \
  CMD python -c "from config import ScannerConfig; ScannerConfig(); print('ok')"

ENTRYPOINT ["/entrypoint.sh"]
CMD ["cron"]
