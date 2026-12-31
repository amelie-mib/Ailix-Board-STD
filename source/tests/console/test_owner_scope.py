"""의료진 접수 건 열람 범위(owner_scope)와 운영콘솔 담당 교수 지정의 판단이 같은지

12-14 PO 지시 6번. 의료진 00.05 · 03.01 의 '담당 교수 건' 범위는 운영콘솔 02.02 ⑤-4
지정(종료일 포함, 끝낸 지정 제외)과 02.03 접근 중지(지정 끝냄), 02.06 재지정(접수 건
담당 변경)을 그대로 따라야 한다. 합성 값만 쓴다.
"""

from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.console import AccountSupervisor
from app.services.console import accounts
from app.services.mediup import owner_scope

ORG = "hospital"


def link(
    subject: str, supervisor: str, ends_on: date, ended: bool = False
) -> AccountSupervisor:
    return AccountSupervisor(
        id=str(uuid4()),
        tenant=ORG,
        subject=subject,
        supervisor=supervisor,
        ends_on=ends_on,
        ended_at=datetime.now(UTC) if ended else None,
        created_at=datetime.now(UTC),
        actor="synthetic",
    )


async def test_supervision_matches_the_console(db_session: AsyncSession) -> None:
    today = accounts.today()
    db_session.add_all(
        [
            link("res01", "prof01", today),  # 오늘까지: 둘 다 살아 있음
            link("res01", "prof02", today - timedelta(days=1)),  # 어제 끝남
            link("res01", "prof03", today + timedelta(days=30), ended=True),  # 끝냄
            link("res02", "prof01", today + timedelta(days=7)),
        ]
    )
    await db_session.commit()
    console = await accounts.supervision(db_session, ORG, today)
    for subject in ("res01", "res02", "res03"):
        scope = await owner_scope.supervisors(db_session, ORG, subject)
        expected = console.get(subject)
        assert len(scope) == (expected.count if expected else 0), subject
        if expected:
            assert min(ends for _, ends in scope) == expected.nearest_end
    assert [
        ref for ref, _ in await owner_scope.supervisors(db_session, ORG, "res01")
    ] == [owner_scope.person_ref(ORG, "prof01")]


async def test_default_day_is_the_hospital_day(db_session: AsyncSession) -> None:
    """서버 시간대가 아니라 병원 날짜(서울)로 끝난 지정을 가른다"""
    db_session.add(link("res01", "prof01", accounts.today() - timedelta(days=1)))
    await db_session.commit()
    assert await owner_scope.supervisors(db_session, ORG, "res01") == []
