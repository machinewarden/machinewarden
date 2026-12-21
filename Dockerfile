FROM python:3.12-slim

LABEL org.opencontainers.image.title="machinewarden" \
      org.opencontainers.image.description="Safe, audited AI agent access to OPC UA and Modbus machines" \
      org.opencontainers.image.source="https://github.com/machinewarden/machinewarden" \
      org.opencontainers.image.licenses="Apache-2.0"

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1

WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir . && useradd --system --uid 10001 warden && mkdir -p /data && chown warden /data

USER warden
VOLUME ["/data"]
EXPOSE 8000

ENTRYPOINT ["machinewarden"]
CMD ["serve", "--policy", "/config/policy.yaml", "--transport", "http", "--host", "0.0.0.0", "--port", "8000"]
