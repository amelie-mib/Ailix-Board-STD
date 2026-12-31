"""다시 접수로 대체된 접수 건은 건수에서 뺀다(12-16 PO)

환자 폴더에 PDF 3개를 넣으면 자동 인입이 한 파일씩 받아 접수 건 1 → 2 → 3 을 만든다
(뒤 건이 앞 건을 대체, `replaces_case_id`). 의료진 03.01 칩과 준비 현황 배너, 03.02b
전체 · 오늘, 운영콘솔 01.01 준비 현황, 01.03 사전 준비율 분모, 04.01 칩은 1건으로
세고, 목록 줄은 이력으로 남긴다(03.01 '다시 접수됨', 03.02b '대체됨', 04.01 '대체됨').
합성 접수 건만 쓴다.
"""

from datetime import UTC, datetime, timedelta

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.i18n import text
from app.models.local_account import LocalAccount
from app.models.mediup import Case, ReadingStatus
from app.services.console import accounts
from app.services.console import jobs as store
from tests.console.conftest import HOST, ORG, clinical_login, login, make, setting
from tests.console.test_jobs import listing, new_case, row_of, team
from tests.console.test_overview import AUTO_INTAKE, CLINICIAN_CASES, home
from tests.console.test_usage import done, seoul, usage_view

DONE = ReadingStatus.DONE


async def folder_of_three(
    db: AsyncSession,
    owner: LocalAccount,
    *,
    visit: int = 0,
    created: datetime | None = None,
    receipt_ref: str | None = None,
) -> list[Case]:
    """자동 인입이 PDF 3개를 받은 결과: 문서 1 · 2 · 3개짜리 접수 건이 앞 건을 대체"""
    chain: list[Case] = []
    for no in (1, 2, 3):
        case = await new_case(
            db,
            owner,
            no,
            readings=(DONE,) * no,
            visit=visit,
            channel="scan",
            created=created,
        )
        case.receipt_ref = receipt_ref
        if chain:
            case.replaces_case_id = chain[-1].id
            case.replace_reason = "DOCUMENTS_CHANGED"
        chain.append(case)
    await db.commit()
    return chain


async def test_three_pdfs_count_as_one_case_in_console(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    await setting(db_session, "intake", AUTO_INTAKE)
    kim = (await team(db_session))["kim"]
    jung = await make(db_session, "40115", "정접수", role="intake", dept="진료협력센터")
    await folder_of_three(db_session, kim, receipt_ref=accounts.reference(jung))

    # 의료진 03.01: 칩 · 배너 1건, 배너 칸의 합 = 합계, 줄 셋(둘은 '다시 접수됨')
    headers = await clinical_login(client, "10231")
    body = (await client.get(CLINICIAN_CASES, headers=headers)).json()
    assert body["counts"]["all"] == 1 and body["counts"]["today"] == 1
    banner = body["today"]
    assert banner["total"] == 1
    parts = ("ready", "needCheck", "processing", "reintake")
    assert sum(banner[k] for k in parts) == banner["total"]
    assert sorted(i["status"] for i in body["items"]).count("REINTAKEN") == 2
    assert len(body["items"]) == 3
    await client.delete(HOST + "/api/v1/clinician/auth/session", headers=headers)

    # 의료진 03.02b: 전체 · 오늘 1건, 줄 셋(둘은 '대체됨')
    staff = await clinical_login(client, "40115")
    receipts = await client.get(HOST + "/api/v1/clinician/intake/cases", headers=staff)
    assert receipts.status_code == 200, receipts.text
    got = receipts.json()
    assert got["counts"]["all"] == 1 and got["summary"]["today"] == 1
    assert len(got["items"]) == 3
    await client.delete(HOST + "/api/v1/clinician/auth/session", headers=staff)

    assert (await login(client, "ops01")).status_code == 200

    # 01.01 준비 현황: 합계 1, 칸의 합이 합계와 같다
    ready = (await home(client))["readiness"]
    assert ready["total"] == 1
    parts = ("ready", "processing", "failed", "reintake", "unreadable")
    assert sum(ready[k] for k in parts) == ready["total"]
    assert await store.today_visit_count(db_session, ORG) == 1

    # 04.01: 칩은 1건, 목록 줄은 셋 다 남고 대체된 두 줄에 '대체됨'
    body = await listing(client)
    assert body["counts"]["all"] == 1 and body["counts"]["today"] == 1
    assert len(body["items"]) == 3
    assert [row_of(body, no)["replaced"] for no in (1, 2, 3)] == [True, True, False]
    today = await listing(client, chip="TODAY")
    assert today["counts"]["today"] == 1 and len(today["items"]) == 3
    assert text("console.jobs.replaced") == "대체됨"


async def test_three_pdfs_count_once_in_the_readiness_rate(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """01.03 사전 준비율 분모 1(대체한 마지막 건)"""
    await setting(db_session, "intake", AUTO_INTAKE)
    kim = (await team(db_session))["kim"]
    created = datetime.now(UTC) - timedelta(days=20)
    chain = await folder_of_three(db_session, kim, created=created)
    day = seoul(-2, 12).date()
    for case in chain:
        case.visit_date = day
    db_session.add(done(chain[-1], seoul(-2, 6)))
    await db_session.commit()
    assert (await login(client, "ops01")).status_code == 200
    tiles = (await usage_view(client))["tiles"]
    assert (tiles["scheduled"], tiles["readyBeforeCutoff"], tiles["readyRate"]) == (
        1,
        1,
        100,
    )
