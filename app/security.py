import hashlib
import hmac
import json
import os
from collections.abc import Mapping
from typing import Any, cast

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF


class Vault:
    def __init__(self, master_key: bytes, owner_id: int, bot_id: int) -> None:
        context = f"revia-v1/{owner_id}/{bot_id}".encode()
        key = HKDF(algorithm=hashes.SHA256(), length=64, salt=None, info=context).derive(master_key)
        self._cipher = AESGCM(key[:32])
        self._lookup_key = key[32:]

    def token(self, domain: str, value: str) -> str:
        return hmac.new(self._lookup_key, f"{domain}:{value}".encode(), hashlib.sha256).hexdigest()

    def seal(self, value: bytes, scope: str) -> bytes:
        nonce = os.urandom(12)
        return nonce + self._cipher.encrypt(nonce, value, scope.encode())

    def open(self, value: bytes, scope: str) -> bytes:
        return self._cipher.decrypt(value[:12], value[12:], scope.encode())

    def seal_json(self, value: Mapping[str, Any], scope: str) -> bytes:
        return self.seal(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode(), scope)

    def json(self, value: bytes, scope: str) -> dict[str, Any]:
        return cast(dict[str, Any], json.loads(self.open(value, scope)))
