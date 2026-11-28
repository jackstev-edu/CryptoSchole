"""Kalshi request signing (demo exchange only).

Signature = base64( sign( timestamp_ms + METHOD + path ) ) where ``path`` starts at
``/trade-api/v2/...`` and has no query string. RSA keys use RSA-PSS / SHA-256 /
MGF1-SHA256 with salt length = digest length; Ed25519 keys sign the text directly.
The key type is detected from the parsed PEM.
"""

from __future__ import annotations

import base64

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey

from .. import clock


def signing_text(timestamp_ms: int | str, method: str, path: str) -> str:
    """The exact text Kalshi verifies: timestamp + METHOD + path-without-query."""
    return f"{timestamp_ms}{method.upper()}{path.split('?', 1)[0]}"


class KalshiSigner:
    def __init__(self, key_id: str, pem: bytes) -> None:
        self.key_id = key_id
        key = serialization.load_pem_private_key(pem, password=None)
        if not isinstance(key, (RSAPrivateKey, Ed25519PrivateKey)):
            raise ValueError("Kalshi keys must be RSA or Ed25519")
        self._key = key

    @property
    def key_type(self) -> str:
        return "ed25519" if isinstance(self._key, Ed25519PrivateKey) else "rsa"

    def sign(self, text: str) -> str:
        message = text.encode("utf-8")
        if isinstance(self._key, Ed25519PrivateKey):
            signature = self._key.sign(message)
        else:
            signature = self._key.sign(
                message,
                padding.PSS(mgf=padding.MGF1(hashes.SHA256()), salt_length=padding.PSS.DIGEST_LENGTH),
                hashes.SHA256(),
            )
        return base64.b64encode(signature).decode("ascii")

    def headers(self, method: str, path: str, *, timestamp_ms: int | None = None) -> dict[str, str]:
        ts = int(clock.now() * 1000) if timestamp_ms is None else timestamp_ms
        return {
            "KALSHI-ACCESS-KEY": self.key_id,
            "KALSHI-ACCESS-TIMESTAMP": str(ts),
            "KALSHI-ACCESS-SIGNATURE": self.sign(signing_text(ts, method, path)),
        }
