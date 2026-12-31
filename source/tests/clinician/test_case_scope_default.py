"""범위를 정하지 않은 접수 건 조회는 아무 건도 돌려주지 않는다(12-22 PO 5번)

CaseScope.sql() · allows() · lock_statement() 와 이를 감싼 intake.visible,
intake.by_idempotency_key, intake.discarded_for_pages, cases.lock 을 호출부마다
본다. 의료진 범위면 다른 계정의 접수 건이 보이지 않고, 범위도 시스템 표시도 없으면
빈 결과(막는 쪽)다. 합성 값만 쓴다.
"""

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.mediup import Case, CaseState
from app.services import clinical_context
from app.services.mediup import cases, intake
from app.services.mediup.owner_scope import CaseScope

MINE = "person:hospital:doc01"
OTHER = "person:hospital:doc02"
DESK = "person:hospital:desk01"


async def _seed(db: AsyncSession) -> tuple[Case, Case, Case]:
    rows = (
        Case(
            public_id="01SCOPEMINE000000000000000",
            display_scope="2026",
            display_no=901,
            state=CaseState.SEALED,
            idempotency_key="scope-mine",
            clinician_ref=MINE,
        ),
        Case(
            public_id="01SCOPEOTHER00000000000000",
            display_scope="2026",
            display_no=902,
            state=CaseState.SEALED,
            idempotency_key="scope-other",
            clinician_ref=OTHER,
        ),
        Case(
            public_id="01SCOPEDISC000000000000000",
            display_scope="2026",
            display_no=903,
            state=CaseState.DISCARDED,
            idempotency_key="scope-discarded",
            clinician_ref=OTHER,
            receipt_ref=DESK,
        ),
    )
    db.add_all(rows)
    await db.commit()
    return rows


def _as_clinician(db: AsyncSession, subject: str = MINE) -> None:
    clinical_context.update(db, subject_ref=subject, scope=True, supervisors=())


async def _visible_ids(db: AsyncSession) -> set[str]:
    found = await db.scalars(select(Case.public_id).where(CaseScope.current(db).sql()))
    return set(found)


async def test_sql_without_scope_returns_nothing(db_session: AsyncSession) -> None:
    await _seed(db_session)
    clinical_context.clear(db_session)
    assert await _visible_ids(db_session) == set()


async def test_sql_with_scope_hides_other_accounts(db_session: AsyncSession) -> None:
    mine, other, _ = await _seed(db_session)
    _as_clinician(db_session)
    assert await _visible_ids(db_session) == {mine.public_id}


async def test_sql_for_intake_desk_is_own_receipts(db_session: AsyncSession) -> None:
    _, _, discarded = await _seed(db_session)
    clinical_context.update(db_session, receipt_ref=DESK)
    assert await _visible_ids(db_session) == {discarded.public_id}


async def test_sql_system_path_sees_all(db_session: AsyncSession) -> None:
    await _seed(db_session)
    clinical_context.system(db_session)
    assert len(await _visible_ids(db_session)) == 3


async def test_allows_without_scope_is_false(db_session: AsyncSession) -> None:
    mine, other, discarded = await _seed(db_session)
    assert CaseScope().allows(mine) is False
    scoped = CaseScope(subject_ref=MINE, scope=True)
    assert scoped.allows(mine) and not scoped.allows(other)
    desk = CaseScope(receipt_ref=DESK)
    assert desk.allows(discarded) and not desk.allows(mine)
    assert CaseScope(system=True).allows(other)


@pytest.mark.parametrize("deletion_ok", [False, True])
async def test_intake_visible(db_session: AsyncSession, deletion_ok: bool) -> None:
    mine, other, _ = await _seed(db_session)
    clinical_context.clear(db_session)
    with pytest.raises(intake.CaseError):
        await intake.visible(
            db_session, mine.public_id, deletion_requested_ok=deletion_ok
        )
    _as_clinician(db_session)
    found = await intake.visible(
        db_session, mine.public_id, deletion_requested_ok=deletion_ok
    )
    assert found.id == mine.id
    with pytest.raises(intake.CaseError):
        await intake.visible(
            db_session, other.public_id, deletion_requested_ok=deletion_ok
        )


async def test_by_idempotency_key(db_session: AsyncSession) -> None:
    mine, other, _ = await _seed(db_session)
    clinical_context.clear(db_session)
    assert await intake.by_idempotency_key(db_session, "scope-mine") is None
    _as_clinician(db_session)
    assert await intake.by_idempotency_key(db_session, "scope-other") is None
    found = await intake.by_idempotency_key(db_session, "scope-mine")
    assert found is not None and found.id == mine.id


async def test_discarded_for_pages(db_session: AsyncSession) -> None:
    _, _, discarded = await _seed(db_session)
    calls: list[int] = []

    async def spy(session: AsyncSession, case: Case) -> bool:
        calls.append(case.id)
        return True

    original = intake._discarded_for_pages
    intake._discarded_for_pages = spy  # type: ignore[assignment]
    try:
        clinical_context.clear(db_session)
        assert not await intake.discarded_for_pages(db_session, discarded.public_id)
        _as_clinician(db_session)  # 담당은 OTHER 이므로 MINE 에게 보이지 않는다
        assert not await intake.discarded_for_pages(db_session, discarded.public_id)
        clinical_context.clear(db_session)
        clinical_context.update(db_session, receipt_ref=DESK)
        assert await intake.discarded_for_pages(db_session, discarded.public_id)
    finally:
        intake._discarded_for_pages = original  # type: ignore[assignment]
    assert calls == [discarded.id]


async def test_lock_without_scope_takes_nothing(db_session: AsyncSession) -> None:
    seeded = await _seed(db_session)
    mine_id, other_id = seeded[0].id, seeded[1].id  # rollback 뒤 행이 만료된다
    clinical_context.clear(db_session)
    assert not await cases.lock(db_session, mine_id, [CaseState.SEALED])
    await db_session.rollback()
    _as_clinician(db_session)
    assert not await cases.lock(db_session, other_id, [CaseState.SEALED])
    assert await cases.lock(db_session, mine_id, [CaseState.SEALED])
    await db_session.rollback()
    clinical_context.clear(db_session)
    clinical_context.system(db_session)
    assert await cases.lock(db_session, other_id, [CaseState.SEALED])
    await db_session.rollback()


async def test_receipt_desk_lock_is_own_receipts(db_session: AsyncSession) -> None:
    """문서접수 화면(intake_receipts)은 자기 접수를 찾은 뒤 그 범위로만 잠근다"""
    from app.services.mediup import delegated_intake

    seeded = await _seed(db_session)
    mine_id = seeded[0].id
    sealed = Case(
        public_id="01SCOPEDESK000000000000000",
        display_scope="2026",
        display_no=904,
        state=CaseState.SEALED,
        idempotency_key="scope-desk",
        clinician_ref=OTHER,
        receipt_ref=DESK,
    )
    db_session.add(sealed)
    await db_session.commit()
    sealed_id = sealed.id
    clinical_context.clear(db_session)
    found = await delegated_intake.own(db_session, sealed.public_id, DESK)
    assert found.id == sealed_id
    assert not await cases.lock(db_session, mine_id, [CaseState.SEALED])
    assert await cases.lock(db_session, sealed_id, [CaseState.SEALED])
    await db_session.rollback()
    with pytest.raises(intake.CaseError):
        await delegated_intake.own(db_session, "01SCOPEMINE000000000000000", DESK)


async def test_worker_reprocess_step_declares_the_system_path(
    db_session: AsyncSession,
) -> None:
    """작업자 주기(jobs.advance)는 범위 없는 세션에서 시스템 경로를 밝힌다"""
    from app.services.console import jobs

    clinical_context.clear(db_session)
    await jobs.advance(db_session, "hospital")
    assert clinical_context.get(db_session).system
