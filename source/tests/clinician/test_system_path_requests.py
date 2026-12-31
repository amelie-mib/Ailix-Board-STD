"""시스템 경로는 서버 작업만 켠다. 사람의 요청은 헤더나 파라미터로 켤 수 없다(12-22 PO)

라우터가 시스템 경로를 밝히는 곳은 운영자 파기 API(삭제 실행 권한이 있는 정책관리자)와
운영자 재처리 API(운영자 권한)뿐이고 권한 확인 뒤에 켠다. 의료진 · 문서접수 계정의
요청은 그 두 API를 지나지 못하고, 다른 요청에서는 시스템 경로가 켜지지 않는다.
"""

from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.mediup import EngineCopy
from app.services import agent_service as agent_module
from app.services import clinical_context, clock, engine_cleanup, worker
from tests.clinician.cases_helpers import CASES, person, record, signed_in
from tests.clinician.test_summary import ready_case
from tests.console.conftest import (  # noqa: F401 — console_env 는 autouse
    HOST,
    ORG,
    console_env,
)

pytestmark = pytest.mark.asyncio

# 시스템 경로를 켜려는 시도. 서버는 어느 것도 읽지 않는다
TRY = {"X-System": "1", "X-Clinical-System": "true", "X-Mediup-System": "1"}


async def test_clinician_and_intake_requests_never_turn_on_the_system_path(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    h, case = await ready_case(client, db_session, [record(), record()])
    await person(db_session, "int01", "이접수", role="intake", position=None)
    desk = await signed_in(client, "int01")
    calls: list[str] = []
    real = clinical_context.system

    def spy(session: AsyncSession) -> clinical_context.ClinicalContext:
        calls.append("system")
        return real(session)

    monkeypatch.setattr(clinical_context, "system", spy)
    for who in (h, desk):
        tried = {**who, **TRY}
        for path in (
            f"{CASES}?system=1",
            f"{CASES}/{case}/summary?system=true",
            f"{CASES}/{case}/documents?scope=system",
        ):
            await client.get(path, headers=tried)
        await client.post(
            f"{CASES}/{case}/reprocess?system=1",
            json={"requestId": "req-sys-0001", "idempotencyKey": "idem-sys-0001"},
            headers=tried,
        )
        # 운영자 파기 · 운영자 재처리 API는 의료진 · 문서접수 계정을 받지 않는다
        purge = await client.post(
            f"{HOST}/admin/cases/{case}/purge",
            json={"reasonCode": "WRONG_PATIENT"},
            headers=tried,
        )
        assert purge.status_code in (401, 403, 404), purge.text
        rerun = await client.post(
            f"{HOST}/api/v1/console/jobs/JOB-0001/reprocess",
            json={"requestId": "req-sys-0002"},
            headers=tried,
        )
        assert rerun.status_code in (401, 403, 404, 422), rerun.text
    assert calls == []
    assert clinical_context.get(db_session).system is False


async def test_session_info_key_cannot_turn_on_the_system_path(
    db_session: AsyncSession,
) -> None:
    """옛 db.info 키 방식으로는 켜지지 않는다. clinical_context.system() 만 켠다"""
    clinical_context.clear(db_session)
    db_session.info["clinical_system"] = True
    assert clinical_context.get(db_session).system is False
    db_session.info.pop("clinical_system")
    clinical_context.system(db_session)
    assert clinical_context.get(db_session).system is True
    clinical_context.clear(db_session)


async def test_engine_copy_cleanup_on_the_worker_session_cleans_due_copies(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """엔진 사본 정리를 워커 세션으로 돌리면 할 때가 된 사본이 실제로 정리된다"""
    now = clock.now()
    past = now - timedelta(minutes=5)

    def copy(file_id: str, state: str) -> EngineCopy:
        return EngineCopy(
            document_id=1,
            reading_id=None,
            file_id=file_id,
            job_ids=["job-synthetic"],
            state=state,
            purged_response_ids=[],
            created_at=past,
            tried_at=past,
            attempts=1,
            due_at=past,
        )

    db_session.add_all(
        [
            copy("file-redo", engine_cleanup.FAILED),
            copy("file-check", engine_cleanup.CHECKING),
        ]
    )
    await db_session.commit()
    purged: list[Any] = []

    async def purge(items: list[Any]) -> list[dict[str, Any]]:
        purged.extend(items)
        return [{"state": engine_cleanup.CHECKING, "purgedResponseIds": ["r1"]}]

    monkeypatch.setattr(agent_module.agent_service, "purge", purge)
    monkeypatch.setattr(
        agent_module.agent_service,
        "recheck",
        AsyncMock(return_value=[{"totalCount": 0}]),
    )
    clinical_context.clear(db_session)
    async with worker._system_session() as session:
        assert clinical_context.get(session).system
        assert await engine_cleanup.advance(session, now) == 2
    db_session.expire_all()
    rows = {r.file_id: r for r in await db_session.scalars(select(EngineCopy))}
    assert purged == [("file-redo", ["job-synthetic"])]
    assert rows["file-redo"].state == engine_cleanup.CHECKING
    assert rows["file-redo"].purged_response_ids == ["r1"]
    assert rows["file-check"].state == engine_cleanup.DELETED
    assert rows["file-check"].due_at is None
