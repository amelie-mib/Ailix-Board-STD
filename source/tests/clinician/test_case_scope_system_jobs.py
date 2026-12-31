"""사람 없이 서버가 돌리는 작업은 시스템 경로를 밝혀야 접수 건을 다룬다(12-22 PO)

시험 세션은 앞 요청이 남긴 의료진 범위를 물고 있을 수 있다. 실제 워커 세션처럼
범위를 지운 뒤 돌린다.
"""

import pytest
from httpx import AsyncClient
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.mediup import SummaryRevision
from app.services import clinical_context, worker
from app.services.mediup import revisions
from tests.clinician.cases_helpers import (
    case_row,
    confirm,
    person,
    read,
    signed_in,
    two_records,
    upload,
)
from tests.console.conftest import (  # noqa: F401 — console_env 는 autouse
    ORG,
    console_env,
)

pytestmark = pytest.mark.asyncio


async def _confirmed_case(client: AsyncClient, db: AsyncSession) -> int:
    await person(db, "doc01", "김의료")
    h = await signed_in(client, "doc01")
    case = await upload(client, h, count=2)
    await read(two_records())
    await confirm(client, h, case)
    case_id = (await case_row(db, case)).id
    # 확인 요청이 만든 첫 판을 지워 첫 요약 주기(initial_pass)가 할 일을 남긴다
    await db.execute(delete(SummaryRevision).where(SummaryRevision.case_id == case_id))
    await db.commit()
    return case_id


async def _revisions(db: AsyncSession, case_id: int) -> int:
    return int(
        await db.scalar(select(func.count()).where(SummaryRevision.case_id == case_id))
        or 0
    )


async def test_worker_sessions_declare_the_system_path() -> None:
    async with worker._system_session() as session:
        assert clinical_context.get(session).system


async def test_first_summary_without_the_system_path_makes_nothing(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """범위도 시스템 표시도 없는 세션의 첫 요약은 접수를 잠그지 못해 0건"""
    case_id = await _confirmed_case(client, db_session)
    clinical_context.clear(db_session)
    assert await revisions.initial_pass(db_session) == 0
    assert await _revisions(db_session, case_id) == 0


async def test_first_summary_on_the_worker_session_is_made(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """워커 세션(시스템 경로)의 첫 요약은 대상 접수를 처리한다"""
    case_id = await _confirmed_case(client, db_session)
    async with worker._system_session() as session:
        assert await revisions.initial_pass(session) == 1
    db_session.expire_all()
    assert await _revisions(db_session, case_id) == 1
