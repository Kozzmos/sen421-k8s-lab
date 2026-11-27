FROM python:3.12-slim

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app.py .

ARG APP_VERSION=1.0
ENV APP_VERSION=${APP_VERSION} \
    PYTHONUNBUFFERED=1 \
    STARTUP_DELAY_SECONDS=0

RUN useradd --uid 10001 --no-create-home app
USER 10001
EXPOSE 8080

# STARTUP_DELAY_SECONDS simulates a slow-starting application: the port is not
# open until the delay has passed. This makes the effect of readiness/startup
# probes visible during rolling updates.
CMD ["sh", "-c", "sleep ${STARTUP_DELAY_SECONDS}; exec gunicorn --bind 0.0.0.0:8080 --workers 1 --threads 8 --graceful-timeout 20 --worker-tmp-dir /dev/shm --access-logfile - app:app"]
