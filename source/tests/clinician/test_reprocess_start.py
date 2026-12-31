"""의료진 묶음 재처리 시작(07.01, 운영콘솔 Q-186)

설치 팩(MEDIUP_REPROCESS_ADAPTERS) 없이 공용 시작 함수로 재처리를 연다. 판정은 운영콘솔
공용 판정(jobs.reprocess_verdict)과 같고, 막히면 409 와 사유 코드다. 계정, 문서, 엔진
응답은 모두 합성이다.
"""

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.console import ProcessingJob
from app.services.console import jobs as console_jobs
from tests.clinician.cases_helpers import CASES, record
from tests.clinician.test_failure_categories import fail_with
from tests.clinician.test_summary import events, ready_case
from tests.console.conftest import (  # noqa: F401 — console_env 는 autouse
    ORG,
    console_env,
)
from tests.mediup.test_v121_api import _refused


def body(key: str = "idem-0001-clinician") -> dict[str, str]:
    return {"requestId": "req-0001-clinician", "idempotencyKey": key}


async def failed_case(client: AsyncClient, db: AsyncSession) -> tuple[dict, str]:
    h, case = await ready_case(client, db, [record(), _refused()])
    await fail_with(db, case, "TIMEOUT")
    return h, case


async def test_reprocess_starts_without_install_pack(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Q-186: 설치 팩이 비어 있어도 [다시 처리]가 보이고 누르면 시작된다"""
    assert not settings.mediup_reprocess_adapters
    h, case = await failed_case(client, db_session)
    view = (
        await client.get(f"{CASES}/{case}/processing?screen=04.11", headers=h)
    ).json()["reprocess"]
    assert view["enabled"] is True and view["allowed"] is True
    res = await client.post(f"{CASES}/{case}/reprocess", json=body(), headers=h)
    assert res.status_code == 202, res.text
    ref = res.json()["jobRef"]
    assert res.json()["status"] == "ACCEPTED"
    new = (
        await db_session.scalars(
            select(ProcessingJob).where(
                ProcessingJob.kind == console_jobs.REPROCESS_JOB
            )
        )
    ).one()
    assert new.requester == console_jobs.CLINICIAN
    assert console_jobs.label(new.seq) == ref
    logged = await events(db_session, "REPROCESS_REQUEST")
    assert len(logged) == 1
    assert logged[0]["jobRef"] == ref
    assert set(logged[0]) <= {
        "event",
        "tenant",
        "role",
        "case",
        "jobRef",
        "positions",
        "requestId",
        "reasons",
        "mediupAudit",
    }
    # 04.11 감사 REPROCESS_REQUEST(요청자, 사유 코드): 실패 문서의 대응표 범주
    assert logged[0]["reasons"] and all(r.isupper() for r in logged[0]["reasons"])
    # 같은 키로 다시 누르면 같은 작업을 200 으로, 감사는 한 번만
    again = await client.post(f"{CASES}/{case}/reprocess", json=body(), headers=h)
    assert again.status_code == 200 and again.json()["jobRef"] == ref
    assert len(await events(db_session, "REPROCESS_REQUEST")) == 1
    # 진행 중이면 공용 판정이 막는다
    view = (
        await client.get(f"{CASES}/{case}/processing?screen=04.11", headers=h)
    ).json()["reprocess"]
    assert view["allowed"] is False
    assert view["reasonCode"] == console_jobs.CLINICIAN_ACTIVE
    other = await client.post(
        f"{CASES}/{case}/reprocess", json=body("idem-0002-clinician"), headers=h
    )
    assert other.status_code == 409
    assert other.json()["error"]["code"] == console_jobs.CLINICIAN_ACTIVE


async def test_reprocess_off_hides_button_and_refuses(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """MEDIUP_CONSOLE_REPROCESS_SUPPORTED 를 끄면 버튼이 숨고 API 는 거부한다"""
    h, case = await failed_case(client, db_session)
    monkeypatch.setattr(settings, "mediup_console_reprocess_supported", False)
    view = (
        await client.get(f"{CASES}/{case}/processing?screen=04.11", headers=h)
    ).json()["reprocess"]
    assert view["enabled"] is False
    res = await client.post(f"{CASES}/{case}/reprocess", json=body(), headers=h)
    assert res.status_code == 409
    assert res.json()["error"]["code"] == console_jobs.UNSUPPORTED
    assert await events(db_session, "REPROCESS_REQUEST") == []


async def test_reprocess_refused_by_shared_verdict(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """공용 판정이 막은 사유(파일 문제 NOT_RETRYABLE)를 409 로 그대로 돌려준다"""
    h, case = await ready_case(client, db_session, [record(), _refused()])
    await fail_with(db_session, case, "CORRUPT")
    res = await client.post(f"{CASES}/{case}/reprocess", json=body(), headers=h)
    assert res.status_code == 409
    assert res.json()["error"]["code"] == console_jobs.NOT_RETRYABLE
    jobs = await db_session.scalars(
        select(ProcessingJob).where(ProcessingJob.kind == console_jobs.REPROCESS_JOB)
    )
    assert jobs.all() == []


async def test_reprocess_body_is_strict(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    h, case = await failed_case(client, db_session)
    res = await client.post(
        f"{CASES}/{case}/reprocess", json={**body(), "extra": 1}, headers=h
    )
    assert res.status_code == 422
