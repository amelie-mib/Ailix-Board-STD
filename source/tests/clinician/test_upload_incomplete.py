"""03.01 전송 미완료(UPLOAD_INCOMPLETE) 표시(묶음 5)

봉인 전(OPEN) 접수 건의 마지막 수신이 INTERRUPTED_AFTER 보다 오래되면 '재접수 필요'와
'파일을 다 올리지 못함'. 운영콘솔 failure_of 의 UPLOAD_INCOMPLETE 와 같은 신호다.
"""

from datetime import timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.services import clock
from app.services.mediup import status
from tests.clinician.cases_helpers import (
    FILENAME,
    V2,
    _pdf,
    case_row,
    listed,
    person,
    signed_in,
)
from tests.console.conftest import (  # noqa: F401 — console_env 는 autouse
    ORG,
    console_env,
)

pytestmark = pytest.mark.asyncio


async def half_uploaded(client: AsyncClient, h: dict[str, str]) -> str:
    res = await client.post(
        V2,
        json={"uploads": [{"uploadKey": "a"}, {"uploadKey": "b"}]},
        headers={**h, "Idempotency-Key": "idem-half"},
    )
    assert res.status_code == 201, res.text
    case_id: str = res.json()["caseId"]
    put = await client.put(
        f"{V2}/{case_id}/uploads/a",
        files=[("files", (FILENAME, _pdf("half-a"), "application/pdf"))],
        headers=h,
    )
    assert put.status_code == 201, put.text
    return case_id


async def test_interrupted_upload_needs_reintake_without_a_reason_link(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    await person(db_session, "doc01", "김의료")
    h = await signed_in(client, "doc01")
    case_id = await half_uploaded(client, h)
    row = (await listed(client, h))["items"][0]
    assert row["status"] != "NEEDS_REINTAKE"
    case = await case_row(db_session, case_id)
    case.last_received_at = (
        clock.now() - status.INTERRUPTED_AFTER - timedelta(minutes=1)
    )
    await db_session.commit()
    row = (await listed(client, h))["items"][0]
    assert row["status"] == "NEEDS_REINTAKE"
    assert row["meta"] == [{"code": "upload_incomplete"}]
    # 봉인 전이라 04.11 · 03.04 가 열리지 않는다. 누르면 실패하는 링크를 두지 않는다
    assert row["action"] is None
    # 재접수는 줄 메뉴 [새 접수번호로 재접수](12-15 PO)
    assert row["menu"]["reintake"] is True


async def test_session_expiry_mid_upload_leads_to_reintake(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """K-15(12-16 PO 확인): 전송 중 로그인이 만료되면 남은 파일은 401. 다시 로그인하면
    03.01 에 마지막 수신 10분(INTERRUPTED_AFTER) 뒤 '재접수 필요' + '파일을 다 올리지
    못함'이고 줄 메뉴 [새 접수번호로 재접수]가 있다. 그 전에는 재접수 필요가 아니다"""
    from datetime import UTC, datetime

    from sqlalchemy import update

    from app.models.clinical_session import ClinicalSession

    await person(db_session, "doc01", "김의료")
    h = await signed_in(client, "doc01")
    case_id = await half_uploaded(client, h)
    await db_session.execute(
        update(ClinicalSession).values(
            expires_at=datetime.now(UTC) - timedelta(seconds=1)
        )
    )
    await db_session.commit()
    rest = await client.put(
        f"{V2}/{case_id}/uploads/b",
        files=[("files", (FILENAME, _pdf("half-b"), "application/pdf"))],
        headers=h,
    )
    assert rest.status_code == 401
    h = await signed_in(client, "doc01")
    row = (await listed(client, h))["items"][0]
    # 10분 안에는 '처리 중'(접수 중)으로 보인다
    assert row["status"] == "PROCESSING", row
    case = await case_row(db_session, case_id)
    case.last_received_at = (
        clock.now() - status.INTERRUPTED_AFTER - timedelta(minutes=1)
    )
    await db_session.commit()
    row = (await listed(client, h))["items"][0]
    assert row["status"] == "NEEDS_REINTAKE"
    assert row["meta"] == [{"code": "upload_incomplete"}]
    assert row["menu"]["reintake"] is True
