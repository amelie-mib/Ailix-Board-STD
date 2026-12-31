"""새 접수 제한 신호(ADM 05.03, 12-14 PO 결정 D-01)

화면(05.03 · 05.04 · 07.07)은 뒤 묶음에서 만든다.
"""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.audit_events import AuditEvent
from app.services.console import intake_limit
from tests.console.conftest import ORG


async def events(db: AsyncSession) -> list[tuple[str, str]]:
    rows = await db.scalars(select(AuditEvent).order_by(AuditEvent.id))
    return [
        (r.detail["event"], r.detail["reason"])
        for r in rows
        if r.detail and str(r.detail.get("event", "")).startswith("INTAKE_LIMIT_")
    ]


async def test_reasons_scopes_priority_and_audit(db_session: AsyncSession) -> None:
    assert (await intake_limit.status(db_session, ORG)).view() == {
        "allowed": True,
        "reason": None,
        "limitedScopes": [],
        "since": None,
    }
    assert await intake_limit.start(db_session, ORG, intake_limit.STORAGE_FULL)
    await db_session.commit()
    full = await intake_limit.status(db_session, ORG)
    # 저장 공간 부족은 질문을 제한하지 않는다(05.04 ⑬)
    assert full.reason == "STORAGE_FULL" and not full.allowed
    assert full.limited_scopes == ("intake", "reprocess", "regenerate")
    assert full.limits("intake") and not full.limits("chat")

    assert await intake_limit.start(
        db_session, ORG, intake_limit.LICENSE_EXPIRED, actor="operator:hospital:u_1"
    )
    assert not await intake_limit.start(db_session, ORG, intake_limit.LICENSE_EXPIRED)
    await db_session.commit()
    both = await intake_limit.status(db_session, ORG)
    # 사유가 겹치면 LICENSE_EXPIRED, MAINTENANCE, STORAGE_FULL 순으로 하나 [제안]
    assert both.reason == "LICENSE_EXPIRED"
    assert both.limited_scopes == ("intake", "reprocess", "regenerate", "chat")
    assert both.view()["since"]

    assert await intake_limit.end(db_session, ORG, intake_limit.LICENSE_EXPIRED)
    assert not await intake_limit.end(db_session, ORG, intake_limit.MAINTENANCE)
    assert await intake_limit.end(db_session, ORG, intake_limit.STORAGE_FULL)
    await db_session.commit()
    assert (await intake_limit.status(db_session, ORG)).allowed
    assert await events(db_session) == [
        ("INTAKE_LIMIT_STARTED", "STORAGE_FULL"),
        ("INTAKE_LIMIT_STARTED", "LICENSE_EXPIRED"),
        ("INTAKE_LIMIT_ENDED", "LICENSE_EXPIRED"),
        ("INTAKE_LIMIT_ENDED", "STORAGE_FULL"),
    ]
    assert (await intake_limit.status(db_session, "other")).allowed
