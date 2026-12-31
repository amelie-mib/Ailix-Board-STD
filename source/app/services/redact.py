"""로그에 남기기 전에 원본 파일 이름을 가린다

원본 파일 이름은 환자 이름이나 등록번호일 수 있다. 파일 이름 그대로, 확장자를 뗀 이름,
URL 인코딩한 이름(대소문자 구분 없이)을 모두 가린다. 엔진 오류 메시지처럼 밖에서 온
글을 로그에 남길 때 쓴다. 가릴 이름을 모르는 경로는 이 함수를 쓰지 말고 코드만 남긴다.
"""

import re
import unicodedata
from collections.abc import Iterable
from pathlib import PurePath
from urllib.parse import quote, quote_plus

MASK = "[파일명]"
# 이보다 짧은 이름은 가리지 않는다. 한두 글자를 가리면 메시지 전체가 무너진다
MIN_LENGTH = 2


def file_names(*names: str | None) -> tuple[str, ...]:
    """가릴 글자들. 긴 것부터(짧은 이름이 긴 이름의 일부를 먼저 가리지 않게)"""
    found: set[str] = set()
    for raw in names:
        if not raw:
            continue
        base = PurePath(raw.replace("\\", "/")).name
        for form in ("NFC", "NFD"):
            name = unicodedata.normalize(form, base)
            stem = name.rsplit(".", 1)[0] if "." in name else name
            for value in (name, stem):
                if len(value) < MIN_LENGTH:
                    continue
                found.update(
                    {value, quote(value), quote(value, safe=""), quote_plus(value)}
                )
    return tuple(sorted(found, key=len, reverse=True))


def mask(text: str, names: Iterable[str]) -> str:
    for name in names:
        text = re.sub(re.escape(name), MASK, text, flags=re.IGNORECASE)
    return text
