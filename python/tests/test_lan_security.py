import base64
import unittest
from unittest.mock import patch

from zefm.server.lan_security import PasswordAuth, lan_address, prompt_password
from zefm.server.http import BrowserServer
from zefm.__main__ import main


class LanSecurityTests(unittest.TestCase):
    def test_private_address_only(self):
        for ip in ("192.168.1.10", "10.0.0.2", "172.16.0.4"):
            self.assertEqual(lan_address(ip), ip)
        for ip in ("0.0.0.0", "127.0.0.1", "8.8.8.8", "localhost", "::1"):
            with self.assertRaises(ValueError):
                lan_address(ip)

    def test_password_authentication(self):
        auth = PasswordAuth("a-long-test-password")
        def basic(text):
            return "Basic " + base64.b64encode(text.encode()).decode()
        self.assertTrue(auth.accepts(basic("zefm:a-long-test-password")))
        for value in ("", "Basic !", basic("other:a-long-test-password"),
                      basic("zefm:wrong"), "Bearer token"):
            self.assertFalse(auth.accepts(value))
        with self.assertRaises(ValueError):
            PasswordAuth("short")
        with patch("zefm.server.lan_security.getpass", side_effect=["long-password", "different-password"]):
            with self.assertRaises(ValueError):
                prompt_password()

    def test_reject_insecure_lan(self):
        with self.assertRaises(ValueError):
            BrowserServer(".", lan_host="192.168.1.10")
        with self.assertRaises(ValueError):
            BrowserServer(".", lan_host="192.168.1.10",
                          password_auth=PasswordAuth("a-long-test-password"))
        with self.assertRaises(ValueError):
            BrowserServer(".", password_auth=PasswordAuth("a-long-test-password"))

    def test_default_loopback(self):
        server = BrowserServer(".")
        try:
            self.assertEqual(server.server.server_address[0], "127.0.0.1")
            self.assertTrue(server.url.startswith("http://127.0.0.1:"))
        finally:
            server.close()

    def test_cli_requires_explicit_root_and_tls(self):
        for args in (["--mode", "files", "--lan", "192.168.1.10"],
                     ["--mode", "both", "--lan", "192.168.1.10"],
                     ["--mode", "files", "--cert", "cert.pem"]):
            with self.assertRaises(SystemExit) as exc:
                main(args)
            self.assertEqual(exc.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
