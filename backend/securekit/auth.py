import os
import hashlib
import hmac
import time
import json
import base64

# Secret for signing tokens. In production set via environment variable.
_SECRET = os.environ.get('JWT_SECRET', 'change_this_secret')

def hash_password(password: str) -> str:
    """Hash a password using PBKDF2-HMAC-SHA256 and return salt:hash as hex."""
    salt = os.urandom(16)
    dk = hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'), salt, 100_000)
    return salt.hex() + ':' + dk.hex()

def verify_password(stored: str, provided_password: str) -> bool:
    """Verify a stored salt:hash against a provided password."""
    try:
        salt_hex, hash_hex = stored.split(':')
        salt = bytes.fromhex(salt_hex)
        dk = hashlib.pbkdf2_hmac('sha256', provided_password.encode('utf-8'), salt, 100_000)
        return dk.hex() == hash_hex
    except Exception:
        return False


def _b64encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode('utf-8')


def _b64decode(data: str) -> bytes:
    padding = '=' * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + padding)


def create_token(email: str, expires_in: int = 3600 * 24, extra_claims: dict | None = None) -> str:
    """Create a signed token containing the email and expiry (seconds).

    extra_claims may be provided to add fields like role/scopes or
    context-binding information such as client IP and user-agent.
    """
    header = {"alg": "HS256", "typ": "JWT"}
    payload = {"email": email, "exp": int(time.time()) + int(expires_in)}
    if extra_claims:
        # Prevent overriding required claims.
        safe = dict(extra_claims)
        safe.pop("email", None)
        safe.pop("exp", None)
        payload.update(safe)
    header_b = _b64encode(json.dumps(header, separators=(',', ':')).encode('utf-8'))
    payload_b = _b64encode(json.dumps(payload, separators=(',', ':')).encode('utf-8'))
    signing_input = f"{header_b}.{payload_b}".encode('utf-8')
    sig = hmac.new(_SECRET.encode('utf-8'), signing_input, hashlib.sha256).digest()
    sig_b = _b64encode(sig)
    return f"{header_b}.{payload_b}.{sig_b}"


def verify_token(token: str, expected_ip: str | None = None, expected_ua: str | None = None):
    """Verify token and return payload dict if valid, otherwise None.

    If expected_ip / expected_ua are provided and the token contains
    corresponding "ip" / "ua" claims, they must match. This provides
    basic context-aware session binding to mitigate token theft.
    """
    try:
        parts = token.split('.')
        if len(parts) != 3:
            return None
        header_b, payload_b, sig_b = parts
        signing_input = f"{header_b}.{payload_b}".encode('utf-8')
        expected_sig = hmac.new(_SECRET.encode('utf-8'), signing_input, hashlib.sha256).digest()
        sig = _b64decode(sig_b)
        if not hmac.compare_digest(sig, expected_sig):
            return None
        payload_json = _b64decode(payload_b).decode('utf-8')
        payload = json.loads(payload_json)

        # expiry check
        if 'exp' in payload and int(time.time()) > int(payload['exp']):
            return None

        # Optional context-aware binding checks. If the token didn't
        # include these claims (older tokens), we skip the comparison.
        if expected_ip is not None:
            token_ip = str(payload.get('ip') or '').strip()
            if token_ip and token_ip != expected_ip:
                return None

        if expected_ua is not None:
            token_ua = str(payload.get('ua') or '').strip()
            if token_ua and token_ua != expected_ua:
                return None

        return payload
    except Exception:
        return None
