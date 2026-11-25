"""封存列的加密：AES-256-GCM，密钥在 HAKONIWA_SEAL_KEY（32 字节 base64）。存成 enc:v1:<base64(nonce+密文)>。
没配密钥时拒绝写封存列（不悄悄存明文）；读到不是 enc: 开头的值原样返回（空字符串、旧数据）。
密钥丢了数据就读不回来：cloud_server 的 .secrets/seal.key 和 Mac 的 ~/.hakoniwa/seal.key 各一份。"""

from __future__ import annotations

import base64
import os

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

PREFIX = "enc:v1:"
BYTES_PREFIX = b"enc:v1:"


class SealError(Exception):
    pass


class Sealer:
    def __init__(self, key_b64: str):
        raw = base64.b64decode(key_b64) if key_b64 else b""
        if raw and len(raw) != 32:
            raise SealError("HAKONIWA_SEAL_KEY 要是 32 字节的 base64")
        self._aead = AESGCM(raw) if raw else None

    @property
    def ready(self) -> bool:
        return self._aead is not None

    def seal(self, text: str) -> str:
        if not text:
            return ""
        if self._aead is None:
            raise SealError("没配加密密钥，封存内容不能写")
        nonce = os.urandom(12)
        return PREFIX + base64.b64encode(nonce + self._aead.encrypt(nonce, text.encode(), b"hakoniwa")).decode()

    def open(self, stored: str) -> str:
        if not stored or not stored.startswith(PREFIX):
            return stored or ""
        if self._aead is None:
            raise SealError("没配加密密钥，封存内容读不出来")
        blob = base64.b64decode(stored[len(PREFIX):])
        return self._aead.decrypt(blob[:12], blob[12:], b"hakoniwa").decode()

    # 字节接口（2026-11-15，纯模型对话的图片和文档原件存 bytea 列）：同一把密钥、同一种算法，
    # 只是不绕 base64：存成 b"enc:v1:" + nonce + 密文。规矩和上面一样：空的原样、没配密钥不写、不是这个开头的原样返回。
    def seal_bytes(self, data: bytes) -> bytes:
        if not data:
            return b""
        if self._aead is None:
            raise SealError("没配加密密钥，封存内容不能写")
        nonce = os.urandom(12)
        return BYTES_PREFIX + nonce + self._aead.encrypt(nonce, bytes(data), b"hakoniwa")

    def open_bytes(self, stored: bytes) -> bytes:
        stored = bytes(stored or b"")
        if not stored.startswith(BYTES_PREFIX):
            return stored
        if self._aead is None:
            raise SealError("没配加密密钥，封存内容读不出来")
        blob = stored[len(BYTES_PREFIX):]
        return self._aead.decrypt(blob[:12], blob[12:], b"hakoniwa")


def new_key() -> str:
    return base64.b64encode(os.urandom(32)).decode()
