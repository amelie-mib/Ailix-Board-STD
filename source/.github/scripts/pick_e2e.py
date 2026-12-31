"""PR 에서 돌릴 브라우저 시험을 바뀐 경로로 고른다(L1). `--all` 은 전부(L2)

기본 흐름(tests/e2e/test_basic_flow.py)은 늘 넣는다. 화면 한 곳의 파일이면 그 묶음만,
여러 화면이 함께 쓰는 파일이면 그 쪽(의료진 · 운영콘솔) 전부를 고른다. 화면이나
서버에 닿지 않는 변경(문서, 단위 시험)은 고르지 않는다.

    python .github/scripts/pick_e2e.py origin/main   → ["test_basic_flow", ...]
"""

import json
import re
import subprocess
import sys
from pathlib import Path

E2E = Path("tests/e2e")
FLOW = "test_basic_flow"
# 떠 있는 서버가 있어야 도는 시험. L2 의 server 작업이 server_e2e.py 로 따로 돌린다
SERVER_ONLY = {
    "test_clinician_auth",
    "test_clinician_ui_base",
    "test_frontend_requests",
}
# 실제 엔진까지 있어야 도는 옛 화면 시험. CI 에서 돌지 않는다
NEEDS_SERVER = {
    "test_editing",
    "test_print",
    "test_screens",
}
# 화면 폭 시험은 L2 에서만
NIGHTLY = {"test_widths"}

B2, B3, B4, B5, B6, B7, B8 = (f"test_clinician_bundle{n}" for n in range(2, 9))
EXTRA4 = "test_clinician_engine_vendor3"
# 의료진 화면 모듈 → 묶음
CLINICIAN = {
    "auth": [B2, "test_clinician_session_save"],
    "session": [B2, "test_clinician_session_save"],
    "leave": [B6, "test_clinician_session_save"],
    "cases": [B3],
    "intake": [B3],
    "receipts": [B3],
    "patient": [B3],
    "remove": [B3],
    "deleted": [B3],
    "list-notices": [B3],
    "summary": [B4, EXTRA4],
    "documents": [B4, EXTRA4, "test_clinician_doc_types"],
    "failures": [B4, EXTRA4],
    "timeline": [B4],
    "unavailable": [B4],
    "document": [B5],
    "page-image": [B5, B6],
    "source-error": [B5],
    "pane-overlay": [B5, B8],
    "review": [B6],
    "approval": [B6, B7],
    "compare": [B7],
    "reprocess": [B7],
    "history": [B7],
    "output": [B7],
    "export": [B7],
    "print": [B7],
    "chat": [B8],
}
CLINICIAN_API = {
    "clinician_auth": [B2],
    "clinician_cases": [B3],
    "clinician_summary": [B4, EXTRA4],
    "clinician_pages": [B5],
    "clinician_review": [B6],
    "clinician_outputs": [B7],
    "clinician_chat": [B8],
}


def available() -> set[str]:
    found = {p.stem for p in E2E.glob("test_*.py")}
    return found - SERVER_ONLY - NEEDS_SERVER - NIGHTLY


def pick(paths: list[str], have: set[str]) -> set[str]:
    clinician = {n for n in have if n.startswith("test_clinician")}
    console = {n for n in have if n.startswith("test_console")}
    chosen: set[str] = set()
    for path in paths:
        stem = Path(path).stem
        if re.match(r"tests/e2e/test_", path):
            chosen.add(stem)
        elif path.startswith("tests/e2e/console"):
            chosen |= console
        elif path.startswith("tests/e2e/"):
            chosen |= clinician | console
        elif path.startswith("app/static/js/console/") or path.endswith(
            ("css/console.css", "templates/console.html")
        ):
            chosen |= console
        elif re.match(r"app/(routers|services)/console", path):
            chosen |= console
        elif path.startswith("app/static/js/clinician/"):
            chosen |= set(CLINICIAN.get(stem, clinician))
        elif path.startswith("app/routers/clinician"):
            chosen |= set(CLINICIAN_API.get(stem, clinician))
        elif re.search(r"clinician", path) and path.startswith("app/"):
            chosen |= clinician
        elif path.startswith(("app/", "alembic/", "pyproject.toml", "uv.lock")):
            # 토큰 · 문구 · 모델 · 공용 서비스
            chosen |= clinician | console
    return chosen & have


def main() -> None:
    have = available()
    if sys.argv[1] == "--all":
        names = have
    else:
        diff = subprocess.run(
            ["git", "diff", "--name-only", f"{sys.argv[1]}...HEAD"],
            capture_output=True,
            text=True,
            check=True,
        )
        names = pick(diff.stdout.splitlines(), have) | {FLOW}
    print(json.dumps(sorted(names)))


if __name__ == "__main__":
    main()
