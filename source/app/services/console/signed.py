"""MENINBLOX 서명 문서 확인 (ADM 05.03 제품 라이선스 파일, 07.03 업데이트 패키지 목록)

파일은 JSON 하나다:
`{"<본문 이름>": {...}, "signer": "MENINBLOX", "signature": "<base64>"}`.
서명은 본문을 키 정렬 · 공백 없는 JSON(UTF-8)으로 만든 바이트에 대한 Ed25519 서명이고,
공개 키는 설치 값 `MEDIUP_RELEASE_PUBLIC_KEY` 다. 키가 없으면 서명을 확인할 수 없으므로
통과시키지 않는다(가장 보수적인 쪽, Q-260).
"""

import base64
import binascii
import json
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.config import settings

SIGNER = "MENINBLOX"
# 실패 사유
FORMAT, NO_KEY, SIGNATURE = "FORMAT", "NO_KEY", "SIGNATURE"


class Unsigned(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def canonical(body: dict[str, Any]) -> bytes:
    return json.dumps(
        body, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode()


def parse(raw: bytes) -> dict[str, Any]:
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise Unsigned(FORMAT) from exc
    if not isinstance(doc, dict):
        raise Unsigned(FORMAT)
    return doc


def public_key() -> Ed25519PublicKey | None:
    text = (settings.mediup_release_public_key or "").strip()
    if not text:
        return None
    try:
        return Ed25519PublicKey.from_public_bytes(base64.b64decode(text, validate=True))
    except (binascii.Error, ValueError):
        return None


def verified(doc: dict[str, Any], field: str) -> dict[str, Any]:
    """서명을 확인한 본문. 형식이 틀리거나 키가 없거나 서명이 맞지 않으면 Unsigned"""
    body = doc.get(field)
    signature = doc.get("signature")
    if not isinstance(body, dict) or not isinstance(signature, str):
        raise Unsigned(FORMAT)
    key = public_key()
    if key is None:
        raise Unsigned(NO_KEY)
    try:
        key.verify(base64.b64decode(signature, validate=True), canonical(body))
    except (binascii.Error, ValueError, InvalidSignature) as exc:
        raise Unsigned(SIGNATURE) from exc
    return body
