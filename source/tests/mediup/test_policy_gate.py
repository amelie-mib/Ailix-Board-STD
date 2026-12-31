"""TEST-ADM-POL-02: 환자 확인 게이트는 대조 대상 파일 추가와 직접 주소에도 적용된다

ADM 03.02 ⑥ ⑦은 고정 값이라 병원 설정으로 끌 수 없다. 서버가 판정하는지 본다.
엔진은 모킹하고 문서는 합성이다.
"""

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.mediup import Case, CaseDocument, IdentityCheck
from app.services.mediup import status
from tests.mediup.engine_result import record
from tests.mediup.test_intake_api import (  # noqa: F401 — 픽스처
    _read_all,
    mediup_on,
    sealed_case,
)


async def test_added_document_and_direct_url_need_the_check_again(
    client: AsyncClient,
    db_session: AsyncSession,
    sealed_case: str,  # noqa: F811
) -> None:
    await _read_all([record(), record()])
    case = await db_session.scalar(select(Case).where(Case.public_id == sealed_case))
    assert case is not None
    snapshot = await status.snapshot(db_session, case)
    matched = status.match_documents(snapshot.members)
    assert len(matched) == 2
    slots = {
        s.public_id: s
        for s in await db_session.scalars(
            select(CaseDocument).where(CaseDocument.case_id == case.id)
        )
    }
    # 문서 하나만 보고 확인했을 때 다른 하나가 더해진 것과 같다
    db_session.add(
        IdentityCheck(
            case_id=case.id,
            method="attest",
            document_set_version=snapshot.document_set_version,
            confirmed_documents=matched[:1],
            by_ref="key:none",
        )
    )
    await db_session.commit()
    body = (await client.get(f"/api/v1/cases/{sealed_case}")).json()
    assert body["identity"] == "confirmable"
    first = slots[matched[0]]
    direct = await client.get(
        f"/api/v1/cases/{sealed_case}/documents/{first.public_id}/pages/1"
    )
    assert direct.status_code == 403
    assert direct.json()["error"]["code"] == "IDENTITY_NOT_CONFIRMED"

    # 두 문서를 모두 확인하면 열린다
    db_session.add(
        IdentityCheck(
            case_id=case.id,
            method="attest",
            document_set_version=snapshot.document_set_version,
            confirmed_documents=matched,
            by_ref="key:none",
        )
    )
    await db_session.commit()
    opened = await client.get(
        f"/api/v1/cases/{sealed_case}/documents/{first.public_id}/pages/1"
    )
    assert opened.status_code == 200
