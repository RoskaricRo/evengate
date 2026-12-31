# Alpine on purpose: it also starts on old servers, such as a Synology NAS with Linux 3.10 and Docker 20.10.
FROM python:3.13-alpine
COPY pyproject.toml README.md LICENSE /app/
COPY src /app/src
RUN pip install --no-cache-dir /app && rm -r /app \
    && adduser -D -u 1000 proxy && mkdir /state && chown proxy /state
USER proxy
# The watchdog remembers here whom it was watching, so /state must be a volume
VOLUME /state
ENV PROXY_WATCHDOG_FILE=/state/watchdog.json PYTHONUNBUFFERED=1
CMD ["pysolarmanproxy-write"]
