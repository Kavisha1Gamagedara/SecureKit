import base64
import json
import os
from pathlib import Path
from dataclasses import dataclass
from typing import Any

from dotenv import load_dotenv
from cryptography.hazmat.primitives.ciphers.aead import AESGCM


_ENV_KEY_NAME = "DATA_ENCRYPTION_KEY"


def _b64encode(data: bytes) -> str:
	return base64.urlsafe_b64encode(data).rstrip(b"=").decode("utf-8")


def _b64decode(text: str) -> bytes:
	padding = "=" * (-len(text) % 4)
	return base64.urlsafe_b64decode((text or "") + padding)


def _load_key() -> bytes:
	"""Load a 32-byte (256-bit) symmetric key.

	Accepts either:
	- base64/base64url (recommended)
	- hex (64 hex chars)
	"""
	# Ensure we can load from a local .env regardless of how the app is started
	# (e.g., running uvicorn from the backend directory, different PYTHONPATH, etc.).
	backend_dir = Path(__file__).resolve().parents[1]
	project_root = backend_dir.parent
	load_dotenv(project_root / ".env", override=False)
	load_dotenv(backend_dir / ".env", override=False)

	raw = (os.getenv(_ENV_KEY_NAME) or "").strip()
	if not raw:
		raise RuntimeError(
			f"Missing {_ENV_KEY_NAME}. Set it to a 32-byte key (base64url or hex)."
		)

	# Try hex first
	try:
		if all(c in "0123456789abcdefABCDEF" for c in raw) and len(raw) == 64:
			key = bytes.fromhex(raw)
			if len(key) != 32:
				raise ValueError
			return key
	except Exception:
		pass

	# Try base64/base64url
	key = _b64decode(raw)
	if len(key) != 32:
		raise RuntimeError(
			f"Invalid {_ENV_KEY_NAME} length: expected 32 bytes, got {len(key)}."
		)
	return key


@dataclass(frozen=True)
class EncryptedPayload:
	"""JSON-safe encrypted payload wrapper."""
	alg: str
	nonce: str
	ciphertext: str

	def to_dict(self) -> dict:
		return {
			"__enc__": 1,
			"alg": self.alg,
			"nonce": self.nonce,
			"ciphertext": self.ciphertext,
		}


def is_encrypted(value: Any) -> bool:
	return isinstance(value, dict) and value.get("__enc__") == 1 and "ciphertext" in value and "nonce" in value


def encrypt_text(plaintext: str) -> dict:
	"""Encrypt a string using AES-256-GCM.

	Returns a JSON-serializable dict.
	"""
	key = _load_key()
	aesgcm = AESGCM(key)
	nonce = os.urandom(12)
	pt = (plaintext or "").encode("utf-8")
	ct = aesgcm.encrypt(nonce, pt, None)
	payload = EncryptedPayload(
		alg="AES-256-GCM",
		nonce=_b64encode(nonce),
		ciphertext=_b64encode(ct),
	)
	return payload.to_dict()


def decrypt_text(value: Any) -> str:
	"""Decrypt value previously produced by encrypt_text.

	If the input isn't encrypted, returns it as a string (backward compatible).
	"""
	if value is None:
		return ""
	if not is_encrypted(value):
		return str(value)
	if value.get("alg") != "AES-256-GCM":
		raise ValueError("Unsupported encryption algorithm")

	key = _load_key()
	aesgcm = AESGCM(key)
	nonce = _b64decode(value.get("nonce") or "")
	ct = _b64decode(value.get("ciphertext") or "")
	pt = aesgcm.decrypt(nonce, ct, None)
	return pt.decode("utf-8")


def encrypt_json(data: Any) -> dict:
	"""Encrypt an arbitrary JSON-serializable object."""
	serialized = json.dumps(data, separators=(",", ":"), ensure_ascii=False)
	return encrypt_text(serialized)


def decrypt_json(value: Any) -> Any:
	"""Decrypt an encrypted JSON payload.

	If input isn't encrypted, returns it as-is.
	"""
	if not is_encrypted(value):
		return value
	text = decrypt_text(value)
	try:
		return json.loads(text)
	except Exception:
		# If content isn't JSON (older records), return raw
		return text
