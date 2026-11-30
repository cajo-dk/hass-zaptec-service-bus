FROM python:3.15.2-slim

WORKDIR /app

LABEL org.opencontainers.image.title="Zaptec Service Bus Monitor" \
      org.opencontainers.image.description="Bridge Zaptec Azure Service Bus telemetry to MQTT" \
      org.opencontainers.image.source="https://github.com/cajo-dk/hass-zaptec-service-bus"

COPY requirements.txt /app/requirements.txt
RUN apt-get update \
    && apt-get install -y --no-install-recommends gcc pkg-config libssl-dev libsasl2-dev libsasl2-2 libsasl2-modules openssl \
    && pip install --no-cache-dir -r /app/requirements.txt \
    && apt-get purge -y --auto-remove gcc pkg-config libssl-dev libsasl2-dev \
    && rm -rf /var/lib/apt/lists/*
# Fail the build if Proton silently compiled its no-TLS stub.
RUN python -c "from proton import SSLDomain; import certifi; d=SSLDomain(SSLDomain.MODE_CLIENT); d.set_trusted_ca_db(certifi.where()); d.set_peer_authentication(SSLDomain.VERIFY_PEER_NAME)"

COPY zaptec_charge_monitor.py /app/zaptec_charge_monitor.py
COPY monta_charge_monitor.py /app/monta_charge_monitor.py
COPY zaptec_amqp.py get_zaptec_messaging_credentials.py /app/

RUN useradd --system --uid 10001 --create-home zaptec
USER zaptec

ENV HEARTBEAT_FILE=/tmp/zaptec-service-bus-heartbeat \
    CONFIG_FILE=/config/config.env \
    MQTT_DISCOVERY_ENABLED=false \
    PYTHONUNBUFFERED=1

VOLUME ["/config"]

HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD ["python", "-c", "import os,time; p=os.environ['HEARTBEAT_FILE']; age=max(120,int(os.getenv('AZURE_SERVICE_BUS_MAX_WAIT_TIME','5'))+60); raise SystemExit(0 if os.path.exists(p) and time.time()-os.path.getmtime(p) < age else 1)"]

CMD ["python", "/app/zaptec_charge_monitor.py"]
