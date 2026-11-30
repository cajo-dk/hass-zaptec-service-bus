FROM python:3.15.2-slim

WORKDIR /app

COPY requirements.txt /tmp/requirements.txt
RUN apt-get update \
    && apt-get install -y --no-install-recommends gcc pkg-config libssl-dev libsasl2-dev libsasl2-2 libsasl2-modules openssl \
    && pip install --no-cache-dir -r /tmp/requirements.txt \
    && apt-get purge -y --auto-remove gcc pkg-config libssl-dev libsasl2-dev \
    && rm -rf /var/lib/apt/lists/*
# Fail the build if Proton silently compiled its no-TLS stub.
RUN python -c "from proton import SSLDomain; import certifi; d=SSLDomain(SSLDomain.MODE_CLIENT); d.set_trusted_ca_db(certifi.where()); d.set_peer_authentication(SSLDomain.VERIFY_PEER_NAME)"

COPY zaptec_charge_monitor.py /app/zaptec_charge_monitor.py
COPY monta_charge_monitor.py /app/monta_charge_monitor.py
COPY zaptec_amqp.py get_zaptec_messaging_credentials.py /app/
COPY run.sh /run.sh
RUN chmod a+x /run.sh

CMD [ "/run.sh" ]
