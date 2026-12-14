"""Opt-in single-user LAN access over TLS. Never enable plain HTTP auth."""
import base64
import hashlib
import ipaddress
import secrets
import ssl
from getpass import getpass


def lan_address(value):
    addr = ipaddress.IPv4Address(value)
    # Explicit local IPv4 only; do not silently listen on every interface.
    ranges = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
    if not any(addr in ipaddress.IPv4Network(net) for net in ranges):
        raise ValueError("LAN address must be a private IPv4 address on this machine")
    return str(addr)


def tls_context(cert, key):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(cert, key)
    return context


class PasswordAuth:
    """Keep only a salted password verifier in memory."""
    def __init__(self, password):
        if len(password) < 12 or len(password.encode("utf-8")) > 1024:
            raise ValueError("Use a password of at least 12 characters (max 1024 bytes)")
        self.salt = secrets.token_bytes(32)
        self.digest = self._derive(password.encode("utf-8"))

    def _derive(self, password):
        return hashlib.pbkdf2_hmac("sha256", password, self.salt, 200_000)

    def accepts(self, header):
        if not header or len(header) > 4096:
            return False
        scheme, sep, value = header.partition(" ")
        if not sep or scheme.lower() != "basic":
            return False
        try:
            raw = base64.b64decode(value, validate=True)
            name, sep, password = raw.partition(b":")
            if not sep or name != b"zefm" or len(password) > 1024:
                return False
        except (ValueError, UnicodeError):
            return False
        return secrets.compare_digest(self.digest, self._derive(password))


def prompt_password():
    password = getpass("ZEFM LAN password (at least 12 characters): ")
    if password != getpass("Repeat password: "):
        raise ValueError("Passwords do not match")
    return PasswordAuth(password)
