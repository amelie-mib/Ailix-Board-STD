"""묶음 3 브라우저 시험용 합성 접수 건을 심는다. 값과 문서는 모두 합성이다.

계정을 심은 뒤(clinician_seed) 같은 DB 에 앱을 프로세스 안에서 띄워 v2.0 접수 API 로
문서를 올린다. 엔진은 부르지 않고 합성 응답(tests/mediup/engine_result.py)으로 읽힌다.
    python -m tests.e2e.clinician_seed_cases
"""

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, update

from app.models.console import AccountSupervisor
from app.models.database import async_session_maker, engine
from app.models.local_account import LocalAccount
from app.models.mediup import Case
from app.services import clock
from tests.e2e import clinician_seed
from tests.mediup.engine_result import record
from tests.mediup.test_gate_api import _read
from tests.mediup.test_intake_api import FILENAME, _pdf

HOST = "https://test"
BROWSER = {"X-MediUp-Session": "1", "Origin": HOST}
EXTRA = [("res01", "김전공", "clinician", "RESIDENT", "내과", [], False, "active")]


async def login(client: AsyncClient, login_id: str) -> dict[str, str]:
    res = await client.post(
        "/api/v1/clinician/auth/login",
        headers=BROWSER,
        json={"loginId": login_id, "password": clinician_seed.PASSWORD},
    )
    res.raise_for_status()
    return {**BROWSER, "X-MediUp-Session-Instance": res.json()["sessionInstance"]}


async def upload(
    client: AsyncClient, h: dict[str, str], count: int = 2, assignee: str | None = None
) -> str:
    keys = [f"k{i}" for i in range(count)]
    tag = uuid4().hex[:8]
    body: dict[str, object] = {"uploads": [{"uploadKey": k} for k in keys]}
    if assignee:
        body["assigneeId"] = assignee
    res = await client.post(
        "/api/v1/cases",
        json=body,
        headers={**h, "Idempotency-Key": f"seed-{tag}"},
    )
    res.raise_for_status()
    case_id: str = res.json()["caseId"]
    for key in keys:
        put = await client.put(
            f"/api/v1/cases/{case_id}/uploads/{key}",
            files=[("files", (FILENAME, _pdf(tag + key), "application/pdf"))],
            headers=h,
        )
        put.raise_for_status()
    return case_id


async def confirm(client: AsyncClient, h: dict[str, str], case_id: str) -> None:
    view = (await client.get(f"/api/v1/cases/{case_id}/identity", headers=h)).json()
    res = await client.post(
        f"/api/v1/cases/{case_id}/identity-checks",
        json={"method": "attest", "documentSetVersion": view["documentSetVersion"]},
        headers=h,
    )
    res.raise_for_status()


async def main() -> None:
    clinician_seed.PEOPLE.extend(EXTRA)
    await clinician_seed.main()
    from app.main import app

    async with AsyncClient(transport=ASGITransport(app=app), base_url=HOST) as client:
        h = await login(client, "doc01")
        ready = await upload(client, h)
        await _read(
            [record("합성환자가", "1965-03-12"), record("합성환자가", "1965-03-12")]
        )
        await confirm(client, h, ready)
        check = await upload(client, h)
        await _read(
            [record("합성환자다", "1958-07-02"), record("합성환자다", "1958-07-02")]
        )
        mismatch = await upload(client, h)
        await _read(
            [record("합성환자라", "1971-11-30"), record("합성환자마", "1949-02-14")]
        )
        deleted = await upload(client, h)
        await _read(
            [record("합성환자바", "1980-01-01"), record("합성환자바", "1980-01-01")]
        )
        res = await client.post(
            f"/api/v1/cases/{deleted}/deletion-request",
            json={"reasonCode": "WRONG_UPLOAD"},
            headers=h,
        )
        res.raise_for_status()
        await upload(client, h)  # 처리 중(읽지 않음)
        # 03.02b [담당 의료진 지정]: 문서접수가 올린 건의 담당을 비운다
        async with async_session_maker() as db:
            doc_subject = await db.scalar(
                select(LocalAccount.subject).where(LocalAccount.login == "doc01")
            )
        staff = await login(client, "int01")
        unassigned = await upload(client, staff, assignee=doc_subject)

    today = clock.today()  # 병원 날짜(서버 시간대가 아니라 설치 값)
    async with async_session_maker() as db:
        await db.execute(
            update(Case)
            .where(Case.public_id.in_([check, ready]))
            .values(visit_date=today)
        )
        await db.execute(
            update(Case)
            .where(Case.public_id == mismatch)
            .values(visit_date=today + timedelta(days=1))
        )
        await db.execute(
            update(Case)
            .where(Case.public_id == unassigned)
            .values(clinician_ref=f"unassigned:{clinician_seed.TENANT}")
        )
        doc = await db.scalar(select(LocalAccount).where(LocalAccount.login == "doc01"))
        res01 = await db.scalar(
            select(LocalAccount).where(LocalAccount.login == "res01")
        )
        assert doc and res01
        db.add(
            AccountSupervisor(
                id=str(uuid4()),
                tenant=clinician_seed.TENANT,
                subject=res01.subject,
                supervisor=doc.subject,
                ends_on=clock.today() + timedelta(days=30),
                created_at=datetime.now(UTC),
                actor="seed",
            )
        )
        await db.commit()
    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
