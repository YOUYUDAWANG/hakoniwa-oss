"""封存列的加密：AES-256-GCM，密钥在 HAKONIWA_SEAL_KEY（32 字节 base64）。存成 enc:v1:<base64(nonce+密文)>。
没配密钥时拒绝写封存列（不悄悄存明文）；读到不是 enc: 开头的值原样返回（空字符串、旧数据）。
密钥丢了数据就读不回来：OCI 的 .secrets/seal.key 和 Mac 的 ~/.hakoniwa/seal.key 各一份。"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
import unicodedata

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

PREFIX = "enc:v1:"
BYTES_PREFIX = b"enc:v1:"
_BYTES_NONCE = 12
_BYTES_TAG = 16

_ASCII_WORD_RE = re.compile(r"[a-z0-9][a-z0-9._@+-]{1,63}")
_CJK_RUN_RE = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]+")


def sealed_bytes_size(size: int) -> int:
    """Length of seal_bytes output, including the v1 nonce and GCM tag."""
    return len(BYTES_PREFIX) + _BYTES_NONCE + size + _BYTES_TAG if size else 0


class SealError(Exception):
    pass


def normalize_search_terms(text: str, *, max_tokens: int = 256) -> list[str]:
    """把中/日/英混合文本拆成标准化检索词片（ASCII 词 + 邮箱分段 + CJK 2-gram），用于盲索引。
    当同时存在大量前置 ASCII（如英文邮件头/URL）和 CJK 正文时，为 CJK 预留均衡配额，避免 CJK 检索词被饿死。"""
    norm = unicodedata.normalize("NFKC", text or "").lower()
    ascii_toks: list[str] = []
    ascii_seen: set[str] = set()
    cjk_toks: list[str] = []
    cjk_seen: set[str] = set()

    def push_ascii(tok: str) -> None:
        if not tok or tok in ascii_seen or len(ascii_toks) >= max_tokens:
            return
        ascii_seen.add(tok)
        ascii_toks.append(tok)

    def push_cjk(tok: str) -> None:
        if not tok or tok in cjk_seen or len(cjk_toks) >= max_tokens:
            return
        cjk_seen.add(tok)
        cjk_toks.append(tok)

    for m in _ASCII_WORD_RE.finditer(norm):
        w = m.group(0).strip("._+-")
        if len(w) >= 2:
            push_ascii(w)
            if "@" in w or "." in w or "-" in w:
                for sub in re.split(r"[@._+-]+", w):
                    if len(sub) >= 2:
                        push_ascii(sub)
    for m in _CJK_RUN_RE.finditer(norm):
        run = m.group(0)
        if len(run) == 1:
            push_cjk(run)
        else:
            for i in range(len(run) - 1):
                push_cjk(run[i : i + 2])
    if len(ascii_toks) + len(cjk_toks) <= max_tokens:
        return ascii_toks + cjk_toks
    cjk_quota = min(len(cjk_toks), max_tokens // 2)
    ascii_quota = min(len(ascii_toks), max_tokens - cjk_quota)
    rem = max_tokens - ascii_quota - cjk_quota
    if rem > 0:
        cjk_quota = min(len(cjk_toks), cjk_quota + rem)
    return ascii_toks[:ascii_quota] + cjk_toks[:cjk_quota]


class Sealer:
    def __init__(self, key_b64: str):
        if key_b64:
            try:
                raw = base64.b64decode(key_b64, validate=True)
            except Exception as exc:
                raise SealError("HAKONIWA_SEAL_KEY 不是合法 base64") from exc
            if len(raw) != 32:
                raise SealError("HAKONIWA_SEAL_KEY 要是 32 字节的 base64")
        else:
            raw = b""
        self._raw = raw
        self._aead = AESGCM(raw) if raw else None
        self._subkeys: dict[bytes, bytes] = {}

    @property
    def ready(self) -> bool:
        return self._aead is not None

    def derive_key(self, context: bytes) -> bytes:
        """基于主密钥通过 HKDF-SHA256 派生域隔离的 32 字节子密钥（不新增外部密钥）。"""
        if not self._raw:
            raise SealError("没配加密密钥，无法派生子密钥")
        hit = self._subkeys.get(context)
        if hit is not None:
            return hit
        sub = HKDF(algorithm=hashes.SHA256(), length=32, salt=b"hakoniwa-hkdf-v1", info=context).derive(self._raw)
        self._subkeys[context] = sub
        return sub

    def hmac_hex(self, data: str, *, context: bytes, nbytes: int = 16) -> str:
        key = self.derive_key(context)
        return hmac.new(key, (data or "").encode("utf-8"), hashlib.sha256).digest()[:nbytes].hex()

    def blind_tokens(self, text: str, *, context: bytes = b"hakoniwa-mail-search-v1", max_tokens: int = 256) -> list[str]:
        """将文本分词后映射为截断 HMAC-SHA256（10 字节 base64url）盲索引，库内零明文且支持 Postgres GIN 检索。"""
        if not self._raw or not (text or "").strip():
            return []
        key = self.derive_key(context)
        terms = normalize_search_terms(text, max_tokens=max_tokens)
        return [
            base64.urlsafe_b64encode(hmac.new(key, t.encode("utf-8"), hashlib.sha256).digest()[:10]).decode().rstrip("=")
            for t in terms
        ]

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
        try:
            blob = base64.b64decode(stored[len(PREFIX):], validate=True)
            if len(blob) < 12 + 16:
                raise SealError("封存密文格式损坏")
            return self._aead.decrypt(blob[:12], blob[12:], b"hakoniwa").decode()
        except SealError:
            raise
        except Exception as exc:
            raise SealError("封存内容解密失败或密文已损坏") from exc

    # 字节接口（2026-11-15，纯模型对话的图片和文档原件存 bytea 列）：同一把密钥、同一种算法，
    # 只是不绕 base64：存成 b"enc:v1:" + nonce + 密文。规矩和上面一样：空的原样、没配密钥不写、不是这个开头的原样返回。
    def seal_bytes(self, data: bytes) -> bytes:
        if not data:
            return b""
        if self._aead is None:
            raise SealError("没配加密密钥，封存内容不能写")
        nonce = os.urandom(_BYTES_NONCE)
        return BYTES_PREFIX + nonce + self._aead.encrypt(nonce, bytes(data), b"hakoniwa")

    def open_bytes(self, stored: bytes) -> bytes:
        stored = bytes(stored or b"")
        if not stored.startswith(BYTES_PREFIX):
            return stored
        if self._aead is None:
            raise SealError("没配加密密钥，封存内容读不出来")
        blob = stored[len(BYTES_PREFIX):]
        if len(blob) < _BYTES_NONCE + _BYTES_TAG:
            raise SealError("封存字节密文格式损坏")
        try:
            return self._aead.decrypt(blob[:_BYTES_NONCE], blob[_BYTES_NONCE:], b"hakoniwa")
        except Exception as exc:
            raise SealError("封存字节内容解密失败或密文已损坏") from exc


def open_if_sealed(sealer: Sealer | None, val: object, *, strip: bool = False, default: str = "") -> str:
    """宽容读取可能加密的文本列：空值回空串，明文原样返回，密钥未就绪或密文损坏时回退 default。"""
    if not val:
        return ""
    s = str(val)
    if s.startswith(PREFIX):
        if sealer is None or not getattr(sealer, "ready", True):
            return default
        try:
            s = sealer.open(s) or ""
        except Exception:  # noqa: BLE001
            return default
    return s.strip() if strip else s


def new_key() -> str:
    return base64.b64encode(os.urandom(32)).decode()
