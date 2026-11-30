"""Installation subscriptions using standard AMQP 1.0, with no cached credentials."""

from contextlib import contextmanager
import re
import uuid

import certifi

from get_zaptec_messaging_credentials import (
    get_access_token,
    get_messaging_connection_details,
)


class InstallationReceiver:
    """Adapt a single unsettled Proton delivery to the monitor's receive loop."""

    def __init__(self, receiver, timeout_error):
        self.receiver = receiver
        self.timeout_error = timeout_error

    def receive_messages(self, *, max_message_count, max_wait_time):
        try:
            return [self.receiver.receive(timeout=max_wait_time)]
        except self.timeout_error:
            return []

    def complete_message(self, message):
        self.receiver.accept()

    def abandon_message(self, message):
        self.receiver.release()


@contextmanager
def installation_receiver(installation_id, username, password, timeout=30):
    # Import lazily so legacy User Group mode also works on Windows.
    from proton import SSLDomain, Timeout
    from proton.utils import BlockingConnection

    installation_id = str(uuid.UUID(installation_id))
    # This function is called anew by the outer reconnect loop. Never allow the
    # client to retry a socket with an old host or credentials.
    token = get_access_token(username, password, timeout)
    details = get_messaging_connection_details(
        installation_id, token, timeout, installation=True
    )
    details = {key.lower(): value for key, value in details.items()}
    for key in ("host", "username", "password", "topic", "subscription"):
        if not isinstance(details.get(key), str) or not details[key].strip():
            raise ValueError(f"Messaging response is missing {key}")
    host = details["host"]
    if not re.fullmatch(r"[A-Za-z0-9.-]+", host):
        raise ValueError("Messaging response host must be a hostname")
    if details.get("usessl") is not True:
        raise ValueError("Installation messaging requires TLS (useSSL=true)")
    port = details.get("port")
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("Messaging response port must be between 1 and 65535")

    tls = SSLDomain(SSLDomain.MODE_CLIENT)
    tls.set_trusted_ca_db(certifi.where())
    tls.set_peer_authentication(SSLDomain.VERIFY_PEER_NAME)
    connection = BlockingConnection(
        f"amqps://{host}:{port}",
        user=details["username"], password=details["password"],
        ssl_domain=tls, allowed_mechs="PLAIN", reconnect=False,
        timeout=timeout, heartbeat=30,
    )
    try:
        address = f"{details['topic']}/subscriptions/{details['subscription']}"
        receiver = connection.create_receiver(address, credit=1)
        try:
            yield InstallationReceiver(receiver, Timeout)
        finally:
            receiver.close()
    finally:
        connection.close()
