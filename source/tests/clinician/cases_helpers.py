"""묶음 3 시험의 공통 준비: 합성 계정으로 로그인하고 v2.0 접수 API 로 합성 문서를 올린다

문서와 엔진 응답은 모두 합성이다(tests/mediup/engine_result.py).
"""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.console import AccountSupervisor
from app.models.local_account import LocalAccount
from app.models.mediup import Case
from app.services import clock
from tests.clinician.test_auth import AUTH, login, tab
from tests.console.conftest import BROWSER, HOST, ORG, make
from tests.mediup.engine_result import record
from tests.mediup.test_gate_api import _read
from tests.mediup.test_intake_api import FILENAME, _pdf

CASES = HOST + "/api/v1/clinician/cases"
V2 = HOST + "/api/v1/cases"


async def person(
    db: AsyncSession,
    login_id: str,
    name: str,
    *,
    role: str = "clinician",
    position: str | None = "SPECIALIST",
    dept: str = "내과",
) -> LocalAccount:
    return await make(db, login_id, name, role=role, position=position, dept=dept)


async def signed_in(client: AsyncClient, login_id: str) -> dict[str, str]:
    res = await login(client, login_id)
    assert res.status_code == 200, res.text
    return tab(res)


async def upload(
    client: AsyncClient, h: dict[str, str], count: int = 2, *, label: str = ""
) -> str:
    """직접 접수 한 건(파일 count 개)을 끝까지 올린다"""
    keys = [f"k{i}" for i in range(count)]
    tag = label or uuid4().hex[:8]
    res = await client.post(
        V2,
        json={"uploads": [{"uploadKey": k} for k in keys]},
        headers={**h, "Idempotency-Key": f"idem-{tag}"},
    )
    assert res.status_code == 201, res.text
    case_id: str = res.json()["caseId"]
    for key in keys:
        put = await client.put(
            f"{V2}/{case_id}/uploads/{key}",
            files=[("files", (FILENAME, _pdf(tag + key), "application/pdf"))],
            headers=h,
        )
        assert put.status_code == 201, put.text
    return case_id


async def read(results: list[Any]) -> None:
    await _read(results)


async def confirm(client: AsyncClient, h: dict[str, str], case_id: str) -> None:
    view = (await client.get(f"{V2}/{case_id}/identity", headers=h)).json()
    res = await client.post(
        f"{V2}/{case_id}/identity-checks",
        json={"method": "attest", "documentSetVersion": view["documentSetVersion"]},
        headers=h,
    )
    assert res.status_code == 201, res.text


async def supervise(
    db: AsyncSession, subject: LocalAccount, professor: LocalAccount, days: int = 30
) -> None:
    db.add(
        AccountSupervisor(
            id=str(uuid4()),
            tenant=ORG,
            subject=subject.subject,
            supervisor=professor.subject,
            ends_on=clock.today() + timedelta(days=days),
            created_at=datetime.now(UTC),
            actor="seed",
        )
    )
    await db.commit()


async def case_row(db: AsyncSession, case_id: str) -> Case:
    found = await db.scalar(select(Case).where(Case.public_id == case_id))
    assert found is not None
    return found


async def listed(
    client: AsyncClient, h: dict[str, str], **params: Any
) -> dict[str, Any]:
    res = await client.get(CASES, params=params, headers=h)
    assert res.status_code == 200, res.text
    body: dict[str, Any] = res.json()
    return body


def two_records() -> list[Any]:
    return [record(), record()]


__all__ = ["AUTH", "BROWSER", "ORG", "record"]
