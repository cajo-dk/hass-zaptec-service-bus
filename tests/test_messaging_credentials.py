import contextlib
import io
import os
import sys
import unittest
from unittest.mock import patch

import get_zaptec_messaging_credentials as helper


IDENTIFIER = "d2268fc9-d799-41f7-a7df-65d2b349bdff"


class CredentialTests(unittest.TestCase):
    def test_login_then_correct_endpoint_with_bearer_header(self):
        for args, resource in [(["--installation-id", IDENTIFIER], "installation"), ([IDENTIFIER], "userGroups")]:
            with self.subTest(resource=resource), patch.dict(os.environ, {}, clear=True), \
                 patch.object(sys, "argv", ["helper", *args, "--username", "test@example.com"]), \
                 patch.object(helper.getpass, "getpass", return_value="test-password"), \
                 patch.object(helper, "_request_json", side_effect=[{"access_token": "test-token"}, {"host": "example"}]) as request, \
                 contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(helper.main(), 0)
                login, messaging = request.call_args_list
                self.assertEqual(login.args[0].full_url, helper.TOKEN_URL)
                self.assertEqual(messaging.args[0].full_url, f"{helper.API_BASE_URL}/api/{resource}/{IDENTIFIER}/messagingConnectionDetails")
                self.assertEqual(messaging.args[0].get_header("Authorization"), "Bearer test-token")

    def test_explicit_id_overrides_environment_for_other_mode(self):
        for argv, environment, expected in [
            (["--installation-id", IDENTIFIER], {"ZAPTEC_USER_GROUP_ID": "old-group"}, "installation_id"),
            ([IDENTIFIER], {"ZAPTEC_INSTALLATION_ID": "old-installation"}, "user_group_id"),
            ([], {"ZAPTEC_INSTALLATION_ID": IDENTIFIER}, "installation_id"),
        ]:
            with self.subTest(argv=argv), patch.dict(os.environ, environment, clear=True), \
                 patch.object(sys, "argv", ["helper", *argv]):
                self.assertEqual(getattr(helper.parse_args(), expected), IDENTIFIER)

    def test_invalid_or_ambiguous_id_fails_before_network(self):
        for argv in (["--installation-id", "invalid"], ["--installation-id", IDENTIFIER, IDENTIFIER]):
            with self.subTest(argv=argv), patch.dict(os.environ, {}, clear=True), \
                 patch.object(sys, "argv", ["helper", *argv]), patch.object(helper, "_request_json") as request, \
                 contextlib.redirect_stderr(io.StringIO()):
                try:
                    result = helper.main()
                except SystemExit as error:
                    result = error.code
                self.assertEqual(result, 2)
                request.assert_not_called()
