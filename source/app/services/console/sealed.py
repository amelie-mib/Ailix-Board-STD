"""반출 파일 암호화와 승인 번호 규칙 (ADM 06.02 · 06.02a, 08.02 ⑧-1)

감사 파일과 장애 분석 자료는 AES-256 암호 ZIP 으로 내보낸다(Q-210 · Q-238 PO 결정
12-15). 비밀번호는 시스템이 파일을 만들 때마다 새로 만들고, 그 응답 본문에서 한 번만
보인다. 서버, 감사 기록, 로그, 주소에는 남기지 않는다. 무결성 확인값(SHA-256)은 만든
ZIP 파일의 값이라 화면에 함께 보이고 감사 기록에도 남긴다. 여는 쪽은 AES 암호 ZIP 을
여는 압축 프로그램(7-Zip, 반디집)이 필요하다.

승인 번호는 사람이 적는 값이라 형식과 입력 여부만 확인한다. 병원 승인 시스템 조회는
v1.0 에 두지 않는다(Q-212).
"""

import base64
import hashlib
import io
import re
import secrets
from dataclasses import dataclass
from typing import Any

import pyzipper

# 승인 번호: 영문, 숫자, -, _ 64자 이하(06.02 ⑥, 08.02 도 같은 규칙)
APPROVAL = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
APPROVAL_INVALID = "승인 번호 형식이 맞지 않습니다."
APPROVAL_REQUIRED = "승인 번호를 입력해 주세요."
# 옮겨 적기 쉽게 헷갈리는 글자(0 O 1 l I)를 뺀다. 20자, 약 115비트
ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789"
LENGTH = 20
MEDIA_TYPE = "application/zip"


def approval_ok(ref: str) -> bool:
    return bool(APPROVAL.match(ref))


def password() -> str:
    raw = "".join(secrets.choice(ALPHABET) for _ in range(LENGTH))
    return "-".join(raw[i : i + 5] for i in range(0, LENGTH, 5))


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@dataclass(frozen=True)
class Sealed:
    """암호 ZIP 하나. password 는 응답에 한 번 싣고 버린다"""

    name: str
    data: bytes
    password: str
    sha256: str

    def view(self) -> dict[str, Any]:
        """내려받기 응답 본문. 파일은 base64 로 싣는다(주소에 비밀번호가 남지 않게)"""
        return {
            "fileName": self.name,
            "mediaType": MEDIA_TYPE,
            "content": base64.b64encode(self.data).decode("ascii"),
            "size": len(self.data),
            "sha256": self.sha256,
            "password": self.password,
        }


def seal(name: str, inner: str, data: bytes) -> Sealed:
    """data 를 inner 이름의 항목 하나로 담은 AES-256 암호 ZIP(name)"""
    secret = password()
    out = io.BytesIO()
    with pyzipper.AESZipFile(
        out, "w", compression=pyzipper.ZIP_DEFLATED, encryption=pyzipper.WZ_AES
    ) as box:
        box.setpassword(secret.encode())
        box.setencryption(pyzipper.WZ_AES, nbits=256)
        box.writestr(inner, data)
    sealed = out.getvalue()
    return Sealed(name, sealed, secret, digest(sealed))


def open_sealed(data: bytes, secret: str, inner: str) -> bytes:
    """시험과 점검용: 비밀번호로 항목을 연다. 틀리면 RuntimeError"""
    with pyzipper.AESZipFile(io.BytesIO(data)) as box:
        box.setpassword(secret.encode())
        return bytes(box.read(inner))
