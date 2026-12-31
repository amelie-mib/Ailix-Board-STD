"""의료진 03.02b ⑪ 인입 규칙 위반 줄(운영콘솔 감시 기록을 문서접수 목록에 붙임)

TEST-A26-0302b ⑪. 합성 파일만 쓴다. 감시 · 위반 기록 자체는
tests/console/test_intake_violations.py 가 본다.
"""

from pathlib import Path

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.audit_events import AuditEvent
from app.services.console import watcher
from tests.console.conftest import (  # noqa: F401 — console_env 는 autouse
    HOST,
    ORG,
    clinical_login,
    console_env,
)
from tests.console.test_watcher import VISIT, drop, hospital, pdf, root  # noqa: F401

RECEIPTS = HOST + "/api/v1/clinician/intake/cases"


async def test_violation_filter_lists_folder_groups_without_patient_values(
    client: AsyncClient,
    db_session: AsyncSession,
    root: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """⑪ 폴더 위치(진료과/담당의까지) · 파일 수 · 담당 · 저장 시각 · 사유

    접수 건이 아니라 '전체'에 넣지 않는다.
    """
    await hospital(db_session, root)
    monkeypatch.setattr(settings, "mediup_engine_max_file_size_mb", 1)
    scan = root / "scan"
    drop(
        scan,
        f"내과/김의료_10231/0000011_{VISIT}/big.pdf",
        pdf("크기") + b"0" * (1024 * 1024),
    )
    drop(scan, f"내과/0000012_{VISIT}/x.txt", b"synthetic")
    await watcher.scan_once(db_session, ORG)

    staff = await clinical_login(client, "40115")
    res = await client.get(f"{RECEIPTS}?status=violation", headers=staff)
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["counts"]["violation"] == 2 and body["summary"]["violations"] == 2
    assert body["counts"]["all"] == len(
        (await client.get(RECEIPTS, headers=staff)).json()["items"]
    )
    big = next(v for v in body["violations"] if v["reason"] == "FILE_TOO_LARGE")
    assert big["folder"] == "내과/김의료_10231" and big["fileCount"] == 1
    assert big["assignee"]["name"] == "김의료"
    assert big["threshold"] == {"value": 1, "unit": "MB"} and big["savedAt"]
    loose = next(v for v in body["violations"] if v["reason"] != "FILE_TOO_LARGE")
    assert loose["folder"] == "내과" and loose["assignee"] is None
    for secret in ("0000011", "0000012", VISIT, "big", ".pdf", ".txt", "***"):
        assert secret not in res.text
    audits = [
        r.detail
        for r in await db_session.scalars(select(AuditEvent))
        if (r.detail or {}).get("event") == "EVT-CLN-03.02b"
        and r.detail.get("filter") == "violation"
    ]
    assert audits and audits[-1]["count"] == 2
