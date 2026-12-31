"""같은 승인 요청에 두 동작이 동시에 들어올 때(ADM 02.04). PostgreSQL 에서 판정

두 요청이 모두 '대기'를 읽고 상태를 바꾸기 직전까지 온 뒤에 함께 보낸다. 결과는 하나만
남고 나머지는 409 이며, 설정 적용과 완전 삭제는 많아야 한 번 돈다. 값은 모두 합성이다.
"""

import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.config import settings
from app.main import app
from app.models import get_db
from app.models.console import ApprovalRequest, HospitalPolicyVersion
from app.models.mediup import Case, CaseState
from app.services import clock
from app.services.console import approval_requests
from tests.console.conftest import API, BROWSER, HOST, ORG, PW, console_env, login
from tests.console.test_approvals import ask_policy, ask_purge, managers, ready_case
from tests.console.test_policy import audit

__all__ = ["console_env"]

Sessions = async_sessionmaker[AsyncSession]
POLICY, PURGE = approval_requests.POLICY, approval_requests.PURGE
EXPIRE = "expire"
# 이 작업의 시계를 얼마나 앞당기는지. 만료 처리하는 쪽만 24시간 뒤를 본다
_ahead: ContextVar[timedelta] = ContextVar("ahead", default=timedelta())
# 상태를 바꾸기 직전에 기다리는 순서. 0 이 먼저 바꾼다
_order: ContextVar[int | None] = ContextVar("order", default=None)


@pytest.fixture
async def sessions(
    pg_engine: AsyncEngine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncGenerator[Sessions, None]:
    # 요청마다 트랜잭션이 따로 도는 연결(pg_engine 은 스키마를 세우고 자동 커밋이다)
    engine = create_async_engine(pg_engine.url)
    maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async def own_session() -> AsyncGenerator[AsyncSession, None]:
        async with maker() as session:
            yield session

    monkeypatch.setitem(app.dependency_overrides, get_db, own_session)
    monkeypatch.setattr("app.models.database.async_session_maker", maker)
    monkeypatch.setattr("app.services.worker.async_session_maker", maker)
    monkeypatch.setattr(settings, "mediup_deletion_ledger", str(tmp_path / "ledger"))
    monkeypatch.setattr(settings, "mediup_two_person_approval", True)
    real_now = clock.now
    monkeypatch.setattr(clock, "now", lambda: real_now() + _ahead.get())
    yield maker
    await engine.dispose()


@pytest.fixture
def together(monkeypatch: pytest.MonkeyPatch) -> None:
    """두 쪽이 모두 상태를 바꾸기 직전에 올 때까지 기다렸다가 순서대로 보낸다"""
    both = asyncio.Barrier(2)
    move: Callable[..., Awaitable[bool]] = approval_requests._move

    async def wait_then_move(*args: Any, **values: Any) -> bool:
        order = _order.get()
        if order is not None:
            _order.set(None)
            async with asyncio.timeout(30):
                await both.wait()
            # 뒤에 온 쪽은 앞쪽이 행을 잠근 다음에 같은 행을 바꾸려 한다
            await asyncio.sleep(0.05 * order)
        return await move(*args, **values)

    monkeypatch.setattr(approval_requests, "_move", wait_then_move)


async def person(name: str) -> AsyncClient:
    client = AsyncClient(transport=ASGITransport(app=app), base_url=HOST)
    assert (await login(client, name)).status_code == 200
    return client


async def press(client: AsyncClient, asked: str, action: str, order: int) -> int:
    _order.set(order)
    body: dict[str, Any] = {"requestId": str(uuid4())}
    if action == "approve":
        body["password"] = PW
    if action == "reject":
        body["reason"] = "근거 문서가 없음"
    res = await client.post(
        f"{API}/approvals/{asked}/{action}", headers=BROWSER, json=body
    )
    if res.status_code != 200:
        assert res.json()["error"]["code"] == "APPROVAL_CLOSED", res.text
    return res.status_code


async def expire(maker: Sessions, order: int) -> int:
    """워커가 24시간이 지난 요청을 만료로 적는다. 진 쪽이면 아무것도 적지 않는다"""
    _order.set(order)
    _ahead.set(approval_requests.LIFETIME + timedelta(minutes=1))
    async with maker() as db:
        moved = await approval_requests.sweep(db, ORG)
        await db.commit()
    return 200 if moved else 409


ENDS = {
    "approve": "APPROVED",
    "reject": "REJECTED",
    "cancel": "CANCELLED",
    EXPIRE: "EXPIRED",
}


@pytest.mark.parametrize("kind", [POLICY, PURGE])
@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("approve", "approve"),
        ("approve", "reject"),
        ("reject", "approve"),
        ("approve", "cancel"),
        ("cancel", "approve"),
        ("approve", EXPIRE),
        (EXPIRE, "approve"),
    ],
)
async def test_only_one_of_two_actions_wins(
    sessions: Sessions, together: None, kind: str, first: str, second: str
) -> None:
    case_id = None
    async with AsyncClient(transport=ASGITransport(app=app), base_url=HOST) as pol01:
        async with sessions() as db:
            if kind == POLICY:
                await managers(db)
                asked = (await ask_policy(pol01))["id"]
            else:
                case, version = await ready_case(pol01, db)
                case_id = case.id
                asked = (await ask_purge(pol01, version))["id"]
        async with sessions() as db:
            applied = await db.scalar(select(func.count(HospitalPolicyVersion.job_id)))

        others = [await person("pol02"), await person("pol03")]
        runs = []
        for order, action in enumerate((first, second)):
            if action == EXPIRE:
                runs.append(expire(sessions, order))
            elif action == "cancel":
                runs.append(press(pol01, asked, action, order))
            else:
                runs.append(press(others[order], asked, action, order))
        # gather 가 만드는 작업마다 순서와 시계를 따로 갖는다
        results = await asyncio.gather(*runs)
        for other in others:
            await other.aclose()

    assert results == [200, 409]
    won = ENDS[first]
    ran = 1 if won == "APPROVED" else 0
    async with sessions() as db:
        [row] = (await db.scalars(select(ApprovalRequest))).all()
        assert row.state == won
        steps = [e["stage"] for e in await audit(db, approval_requests.EVENT)]
        assert steps == ["REQUESTED", won]
        now = await db.scalar(select(func.count(HospitalPolicyVersion.job_id)))
        if kind == POLICY:
            assert (now or 0) - (applied or 0) == ran
            assert len(await audit(db, "EVT-POL-APPLY")) == ran
        else:
            assert now == applied
            assert len(await audit(db, "PURGE_EXECUTED")) == ran
            state = await db.scalar(select(Case.state).where(Case.id == case_id))
            assert state == (CaseState.PURGED if ran else CaseState.SEALED)
    assert datetime.now(UTC) - clock.now() < timedelta(seconds=5)
