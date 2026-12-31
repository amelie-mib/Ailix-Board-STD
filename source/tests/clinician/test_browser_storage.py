"""12-16 PO 4: 입력하던 내용은 보관하지 않는다. 환자 정보가 든 입력을 브라우저 저장소에
두지 않는다. 의료진 화면이 저장소에 쓰는 곳은 http.js 의 세션 표시 넷뿐이어야 한다"""

import re
from pathlib import Path

JS = Path(__file__).resolve().parents[2] / "app" / "static" / "js" / "clinician"
WRITE = re.compile(r"(localStorage|sessionStorage|indexedDB)\b")
# http.js: 탭 번호(INSTANCE), 재로그인 표시(REAUTH), 돌아갈 주소(RESUME), 알림 키(FLASH)
ALLOWED = {"http.js"}


def test_only_session_markers_touch_browser_storage() -> None:
    users = sorted(
        p.name for p in JS.glob("*.js") if WRITE.search(p.read_text("utf-8"))
    )
    assert set(users) <= ALLOWED, users
    text = (JS / "http.js").read_text("utf-8")
    keys = set(re.findall(r"(?:set|get|remove)Item\((\w+)", text))
    assert keys <= {"INSTANCE", "REAUTH", "RESUME", "FLASH"}, keys
