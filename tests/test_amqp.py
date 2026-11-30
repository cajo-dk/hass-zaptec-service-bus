import contextlib
import io
import json
import os
from pathlib import Path
import signal
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import zaptec_amqp as amqp
import zaptec_charge_monitor as monitor


INSTALLATION = "d2268fc9-d799-41f7-a7df-65d2b349bdff"


def details(host="first.example", password="first-secret"):
    return dict(host=host, port=5671, useSSL=True, username="user",
                password=password, topic="topic", subscription="subscription")


class IdleTimeout(Exception):
    pass


class AmqpTests(unittest.TestCase):
    def setUp(self):
        self.ssl = Mock()
        self.connect = Mock()
        self.proton = SimpleNamespace(SSLDomain=self.ssl, Timeout=IdleTimeout)
        self.modules = patch.dict(sys.modules, {
            "proton": self.proton,
            "proton.utils": SimpleNamespace(BlockingConnection=self.connect),
        })
        self.modules.start()
        self.addCleanup(self.modules.stop)
        self.tokens = patch.object(amqp, "get_access_token", return_value="token")
        self.token = self.tokens.start()
        self.addCleanup(self.tokens.stop)
        self.responses = patch.object(amqp, "get_messaging_connection_details", return_value=details())
        self.response = self.responses.start()
        self.addCleanup(self.responses.stop)

    def open(self):
        return amqp.installation_receiver(INSTALLATION, "email", "password")

    def test_every_attempt_refreshes_token_host_and_password_even_after_failure(self):
        self.connect.side_effect = [OSError("connection failed"), Mock()]
        self.response.side_effect = [details(), details("second.example", "rotated")]
        with self.assertRaises(OSError):
            with self.open():
                pass
        with self.open():
            pass
        self.assertEqual(self.token.call_count, 2)
        self.assertEqual(self.response.call_count, 2)
        self.assertEqual(self.connect.call_args.args, ("amqps://second.example:5671",))
        self.assertEqual(self.connect.call_args.kwargs["password"], "rotated")
        self.assertIs(self.connect.call_args.kwargs["reconnect"], False)
        self.assertEqual(self.connect.call_args.kwargs["allowed_mechs"], "PLAIN")
        self.ssl.return_value.set_peer_authentication.assert_called_with(self.ssl.VERIFY_PEER_NAME)

    def test_auth_failure_does_not_open_socket(self):
        self.token.side_effect = RuntimeError("authentication failed")
        with self.assertRaises(RuntimeError):
            with self.open():
                pass
        self.response.assert_not_called()
        self.connect.assert_not_called()

    def test_bad_details_do_not_open_socket(self):
        for update in ({"useSSL": False}, {"password": ""}, {"port": 0}, {"host": "user:secret@host"}):
            self.response.return_value = details() | update
            with self.subTest(update=update), self.assertRaises(ValueError):
                with self.open():
                    pass
        self.connect.assert_not_called()

    def test_link_failure_closes_connection(self):
        self.connect.return_value.create_receiver.side_effect = RuntimeError()
        with self.assertRaises(RuntimeError):
            with self.open():
                pass
        self.connect.return_value.close.assert_called_once()

    def test_receive_timeout_and_settlement_and_cleanup(self):
        connection = self.connect.return_value
        receiver = connection.create_receiver.return_value
        message = SimpleNamespace(body='{"StateId":710}')
        receiver.receive.side_effect = [IdleTimeout(), message, OSError()]
        with self.open() as adapter:
            self.assertEqual(adapter.receive_messages(max_message_count=10, max_wait_time=1), [])
            self.assertEqual(adapter.receive_messages(max_message_count=10, max_wait_time=1), [message])
            receiver.accept.assert_not_called()
            adapter.complete_message(message)
            receiver.accept.assert_called_once()
            adapter.abandon_message(message)
            receiver.release.assert_called_once()
            with self.assertRaises(OSError):
                adapter.receive_messages(max_message_count=10, max_wait_time=1)
        connection.create_receiver.assert_called_once_with("topic/subscriptions/subscription", credit=1)
        receiver.close.assert_called_once()
        connection.close.assert_called_once()

    def test_native_and_service_bus_body_types(self):
        payload = {"ChargerId": "charger", "StateId": 710, "ValueAsString": "3"}
        encoded = json.dumps(payload).encode()
        for body in (payload, encoded, bytearray(encoded), encoded.decode(), [encoded[:10], encoded[10:]]):
            with self.subTest(body=type(body)):
                self.assertEqual(monitor.decode_message_body(SimpleNamespace(body=body)), payload)

    def test_installation_main_reconnects_processes_and_shuts_down(self):
        handlers = {}
        def capture(sig, handler):
            handlers[sig] = handler
        connection = self.connect.return_value
        receiver = connection.create_receiver.return_value
        message = SimpleNamespace(body=json.dumps({"ChargerId": "charger", "StateId": 710, "ValueAsString": "3"}))
        def stop(**kwargs):
            handlers[signal.SIGTERM](signal.SIGTERM, None)
            raise IdleTimeout()
        calls = iter([OSError("old-secret"), message, None])
        def receive(**kwargs):
            item = next(calls)
            if isinstance(item, Exception):
                raise item
            return item if item else stop(**kwargs)
        receiver.receive.side_effect = receive
        env = {"ZAPTEC_SUBSCRIPTION_MODE": "installation", "ZAPTEC_INSTALLATION_ID": INSTALLATION,
               "ZAPTEC_USERNAME": "email", "ZAPTEC_PASSWORD": "password"}
        output = io.StringIO()
        client = Mock()
        with patch.dict(os.environ, env, clear=True), patch.object(monitor, "load_dotenv"), \
             patch.object(monitor, "create_mqtt_client", return_value=client), \
             patch.object(monitor, "write_heartbeat") as heartbeat, \
             patch.object(monitor.signal, "signal", side_effect=capture), \
             patch.object(monitor, "sleep_with_shutdown_check"), \
             patch.object(monitor.ServiceBusClient, "from_connection_string") as azure, \
             contextlib.redirect_stdout(output):
            self.assertEqual(monitor.main(), 0)
        self.assertEqual(self.response.call_count, 2)
        azure.assert_not_called()
        receiver.accept.assert_called_once()
        self.assertEqual(json.loads(client.publish.call_args.args[1])["state"], "charging")
        self.assertGreaterEqual(heartbeat.call_count, 2)
        self.assertEqual(output.getvalue().count("started successfully"), 1)
        self.assertNotIn("old-secret", output.getvalue())
        client.loop_stop.assert_called_once()
        client.disconnect.assert_called_once()

    def test_processing_failure_releases_delivery_and_completion_failure_reconnects(self):
        handlers = {}
        def capture(sig, handler):
            handlers[sig] = handler
        receiver = self.connect.return_value.create_receiver.return_value
        message = SimpleNamespace(body="{}")
        calls = iter([message, message, None])
        def receive(**kwargs):
            item = next(calls)
            if item is None:
                handlers[signal.SIGTERM](signal.SIGTERM, None)
                raise IdleTimeout()
            return item
        receiver.receive.side_effect = receive
        receiver.accept.side_effect = OSError("completion failed")
        env = {"ZAPTEC_SUBSCRIPTION_MODE": "installation", "ZAPTEC_INSTALLATION_ID": INSTALLATION,
               "ZAPTEC_USERNAME": "email", "ZAPTEC_PASSWORD": "password"}
        with patch.dict(os.environ, env, clear=True), patch.object(monitor, "load_dotenv"), \
             patch.object(monitor, "create_mqtt_client"), patch.object(monitor, "write_heartbeat"), \
             patch.object(monitor.signal, "signal", side_effect=capture), \
             patch.object(monitor, "sleep_with_shutdown_check"), \
             patch.object(monitor, "process_message", side_effect=[RuntimeError(), None]), \
             contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(monitor.main(), 0)
        receiver.release.assert_called_once()
        receiver.accept.assert_called_once()
        self.assertEqual(self.response.call_count, 2)

    def test_legacy_mode_remains_default_and_uses_original_settings(self):
        env = {"AZURE_SERVICE_BUS_CONNECTION_STRING": "connection", "AZURE_SERVICE_BUS_TOPIC_NAME": "topic",
               "AZURE_SERVICE_BUS_SUBSCRIPTION_NAME": "subscription"}
        with patch.dict(os.environ, env, clear=True), patch.object(monitor, "service_bus_receiver") as legacy:
            factory, acknowledge = monitor.configured_receiver()
            self.assertTrue(acknowledge)
            factory()
        legacy.assert_called_once_with("connection", "topic", "subscription",
                                       monitor.ServiceBusReceiveMode.PEEK_LOCK, monitor.TransportType.Amqp)

    def test_missing_native_library_fails_before_mqtt_startup(self):
        with patch.dict(os.environ, {"ZAPTEC_SUBSCRIPTION_MODE": "installation"}, clear=True), \
             patch.dict(sys.modules, {"proton": None}):
            with self.assertRaisesRegex(ValueError, "Linux Docker image or WSL"):
                monitor.configured_receiver()

    def test_new_runtime_modules_are_mirrored(self):
        root = Path(__file__).resolve().parents[1]
        for name in ("zaptec_amqp.py", "get_zaptec_messaging_credentials.py"):
            self.assertEqual((root / name).read_bytes(), (root / "zaptec_service_bus" / name).read_bytes())


@unittest.skipUnless(sys.platform == "linux", "Proton native runtime is packaged on Linux")
class NativeProtonTests(unittest.TestCase):
    def test_native_tls_and_message_codec(self):
        import certifi
        from proton import Message, SSLDomain

        domain = SSLDomain(SSLDomain.MODE_CLIENT)
        domain.set_trusted_ca_db(certifi.where())
        domain.set_peer_authentication(SSLDomain.VERIFY_PEER_NAME)
        body = json.dumps({"ChargerId": "charger", "StateId": 710, "ValueAsString": "3"})
        decoded = Message()
        decoded.decode(Message(body=body).encode())
        self.assertEqual(monitor.decode_message_body(decoded)["StateId"], 710)


if __name__ == "__main__":
    unittest.main()
