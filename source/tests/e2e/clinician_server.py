"""의료진 브라우저 시험용 서버: 임시 SQLite DB 에 합성 값을 심고 uvicorn 하나를 띄운다

작업자 1개, 자동 새로고침 없이 띄운다. 엔진(EngineVendor)은 부르지 않는다.
"""

import json
import os
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest

from app.dependencies.auth import generate_api_key

ROOT = Path(__file__).resolve().parents[2]


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@contextmanager
def clinician_server(
    folder: Path,
    seed: str = "tests.e2e.clinician_seed",
    extra: dict[str, str] | None = None,
) -> Iterator[str]:
    port = _free_port()
    env = {
        **{k: v for k, v in os.environ.items() if not k.startswith("E2E_")},
        "PYTHONUTF8": "1",
        "DATABASE_URL": f"sqlite+aiosqlite:///{(folder / 'e2e.db').as_posix()}",
        "ENGINE_VENDOR_BASE_URL": "http://127.0.0.1:9",
        "ENGINE_VENDOR_API_KEY": "synthetic",
        "API_KEYS": f"{generate_api_key()},{generate_api_key()}:purge",
        "LOG_FILE": (folder / "e2e.log").as_posix(),
        "MEDIUP_FEATURES": "summary",
        "MEDIUP_PERSONAL_ACCESS": "true",
        "MEDIUP_CONSOLE_TENANT": "hospital",
        "MEDIUP_HOSPITAL_NAME": "가상대학교병원",
        "CLINICIAN_CHAT_ENABLED": "true",
        # ADM 03.03 ⑱ 같은 문서 재처리(설치 값). 합성 팩 이름만 둔다
        "MEDIUP_REPROCESS_ADAPTERS": json.dumps(
            {"hospital": {"name": "synthetic-pack", "version": "1"}}
        ),
        "DEV_ASSET_VERSION": "true",
        **(extra or {}),
    }
    subprocess.run(
        [sys.executable, "-m", seed], cwd=ROOT, env=env, check=True, timeout=300
    )
    log = (folder / "server.out").open("wb")
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "app.main:app",
            "--host",
            "localhost",
            "--port",
            str(port),
            "--workers",
            "1",
        ],
        cwd=ROOT,
        env=env,
        stdout=log,
        stderr=subprocess.STDOUT,
    )
    base = f"http://localhost:{port}"
    try:
        for _ in range(120):
            try:
                if httpx.get(base + "/mediup/login", timeout=2).status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            if process.poll() is not None:
                break
            time.sleep(0.5)
        else:
            pytest.fail("의료진 시험 서버가 뜨지 않음")
        if process.poll() is not None:
            log.close()
            pytest.fail((folder / "server.out").read_text(errors="replace")[-2000:])
        yield base
    finally:
        process.terminate()
        process.wait(timeout=20)
        log.close()
