"""떠 있는 서버가 있어야 도는 브라우저 시험 3개를 합성 서버로 돌린다(L2)

엔진은 부르지 않는다. 계정은 tests/e2e/clinician_seed.py 의 합성 의료진 계정이다.
조건이 맞지 않으면 시험이 건너뛰어지므로 건너뛴 시험이 하나라도 있으면 실패로 본다.

    uv run python .github/scripts/server_e2e.py junit.xml
"""

import os
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
# 심는 모듈이 앱 설정을 읽는다. 엔진 주소는 닿지 않는 값이다
os.environ.setdefault("ENGINE_VENDOR_BASE_URL", "http://127.0.0.1:9")

from tests.e2e.clinician_seed import PASSWORD  # noqa: E402
from tests.e2e.clinician_server import clinician_server  # noqa: E402

FILES = ("test_clinician_auth", "test_clinician_ui_base", "test_frontend_requests")
LOGIN = "doc01"


def main() -> int:
    report = Path(sys.argv[1] if len(sys.argv) > 1 else "junit.xml").resolve()
    with (
        tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder,
        clinician_server(Path(folder), extra={"CLINICIAN_UI_PREVIEW": "true"}) as base,
    ):
        env = {
            **os.environ,
            "E2E_BASE_URL": base,
            "E2E_CLINICIAN_LOGIN": LOGIN,
            "E2E_CLINICIAN_PASSWORD": PASSWORD,
        }
        code = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-rs", "-m", "e2e"]
            + [f"--junitxml={report}"]
            + [f"tests/e2e/{name}.py" for name in FILES],
            cwd=ROOT,
            env=env,
            check=False,
        ).returncode
    skipped = len(ET.parse(report).findall(".//skipped"))
    if skipped:
        print(f"건너뛴 시험 {skipped}개: 서버 설정이나 계정을 확인")
    return code or int(bool(skipped))


if __name__ == "__main__":
    sys.exit(main())
