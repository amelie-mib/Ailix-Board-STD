"""ADM 04.01 · 01.01 처리할 건과 문서 접수 기간(TEST-ADM-JOB-05a ~ e, 06, OV-05)

처리할 건은 날짜가 아니라 상태로 찾고, 기간은 '전체' 칩의 끝난 작업에만 쓴다. 시스템
시계 대신 고정 시계(clock.now)로 자정, 주말, 7일 경계를 본다. 합성 접수 건만 쓴다.
"""

from datetime import UTC, date, datetime, time, timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.local_account import LocalAccount
from app.models.mediup import Case, CaseDeletionRequest, ReadingStatus
from app.services import clock
from app.services.console import accounts, jobs
from tests.console.conftest import Freeze, login, past_day
from tests.console.test_jobs import listing, new_case, row_of, team
from tests.console.test_overview import home, tile_of

FAILED, DONE, RUNNING = ReadingStatus.FAILED, ReadingStatus.DONE, ReadingStatus.RUNNING


def at(day: date, hour: int, minute: int, second: int = 0) -> datetime:
    """병원 날짜와 시각을 UTC 로(저장은 UTC)"""
    moment = datetime.combine(day, time(hour, minute, second), clock.zone())
    return moment.astimezone(UTC)


def nos(body: dict[str, Any]) -> list[int]:
    return sorted(r["intakeNo"] for r in body["items"])


async def failed_case(
    db: AsyncSession,
    owner: LocalAccount,
    no: int,
    created: datetime,
    visit: int | None = None,
) -> Case:
    return await new_case(
        db, owner, no, readings=(FAILED,), created=created, visit=visit
    )


async def test_stuck_job_after_midnight_stays_in_all(
    client: AsyncClient, db_session: AsyncSession, frozen: Freeze
) -> None:
    """TEST-ADM-JOB-05a: 00:10에 23:40부터 멈춘 작업이 '전체'(기본)에 보인다"""
    day = past_day()
    frozen(day, time(0, 10))
    kim = (await team(db_session))["kim"]
    stuck = at(day - timedelta(days=1), 23, 40)
    await new_case(db_session, kim, 1, readings=(RUNNING,), created=stuck)
    # 끝난 작업이고 24시간 밖이다
    old = at(day - timedelta(days=2), 10, 0)
    await new_case(db_session, kim, 2, readings=(DONE,), created=old)
    assert (await login(client, "ops01")).status_code == 200

    body = await listing(client)
    assert body["period"] == "LAST_24H"
    assert nos(body) == [1]
    assert row_of(body, 1)["status"] == "PROCESSING"
    # 끝나지 않은 작업은 직접 입력(오늘 하루)에도 보인다
    today = str(day)
    assert nos(await listing(client, period="CUSTOM", dateFrom=today)) == [1]
    assert nos(await listing(client, period="LAST_7D")) == [1, 2]


async def test_failure_before_midnight_stays_in_failed_chip(
    client: AsyncClient, db_session: AsyncSession, frozen: Freeze
) -> None:
    """TEST-ADM-JOB-05b: 08:00에 전날 23:50 처리 실패 건이 칩과 칩 건수에 든다"""
    day = past_day()
    frozen(day, time(8, 0))
    kim = (await team(db_session))["kim"]
    await failed_case(db_session, kim, 1, at(day - timedelta(days=1), 23, 50))
    assert (await login(client, "ops01")).status_code == 200

    failed = await listing(client, chip="FAILED")
    assert nos(failed) == [1]
    assert failed["counts"]["failed"] == 1
    # 칩 건수는 기간과 관계없다. 기간을 바꾸면 '전체'만 달라진다
    elsewhere = await listing(
        client,
        period="CUSTOM",
        dateFrom=str(day - timedelta(days=30)),
        dateTo=str(day - timedelta(days=25)),
    )
    assert elsewhere["counts"]["failed"] == 1
    assert elsewhere["counts"]["all"] == 0 and elsewhere["items"] == []


async def test_weekend_failure_waits_in_failed_chip_on_monday(
    client: AsyncClient, db_session: AsyncSession, frozen: Freeze
) -> None:
    """TEST-ADM-JOB-05c: 월요일 08:00에 금요일 19:00 처리 실패 건

    '처리 실패' 칩에 보이고 '전체'(최근 24시간)에는 없다.
    """
    monday = past_day(weekday=0)
    frozen(monday, time(8, 0))
    kim = (await team(db_session))["kim"]
    await failed_case(db_session, kim, 1, at(monday - timedelta(days=3), 19, 0))
    assert (await login(client, "ops01")).status_code == 200

    assert nos(await listing(client, chip="FAILED")) == [1]
    everything = await listing(client)
    assert nos(everything) == []
    assert everything["counts"]["failed"] == 1


async def test_failures_leave_the_chip_when_handled_or_old(
    client: AsyncClient, db_session: AsyncSession, frozen: Freeze
) -> None:
    """TEST-ADM-JOB-05d: 진료 예정일 뒤 8일, 재접수 완료, 삭제 대기는 칩에서 빠진다"""
    day = past_day()
    frozen(day, time(9, 0))
    kim = (await team(db_session))["kim"]

    def ago(days: int) -> datetime:
        return at(day - timedelta(days=days), 9, 0)

    await failed_case(db_session, kim, 1, ago(9), visit=-8)
    # 진료 예정일 뒤 7일째는 남는다 [제안]
    await failed_case(db_session, kim, 2, ago(8), visit=-7)
    # 재접수 완료: 새 접수 건이 이 건을 가리킨다
    gone = await failed_case(db_session, kim, 3, ago(1))
    again = await new_case(db_session, kim, 4, readings=(DONE,), created=ago(0))
    again.replaces_case_id = gone.id
    # 삭제 대기
    deleting = await failed_case(db_session, kim, 5, ago(1))
    db_session.add(
        CaseDeletionRequest(
            case_id=deleting.id,
            reason_code="WRONG_UPLOAD",
            request_source="DIRECT",
            by_display=kim.display,
            by_ref=accounts.reference(kim),
        )
    )
    # 진료 예정일이 없으면 접수일 뒤 8일
    await failed_case(db_session, kim, 6, ago(8))
    await db_session.commit()
    assert (await login(client, "ops01")).status_code == 200

    failed = await listing(client, chip="FAILED")
    assert nos(failed) == [2]
    assert failed["counts"]["failed"] == 1
    # 빠진 건은 '전체'에서 기간을 넓혀 찾는다. 삭제 대기 건은 운영콘솔에 보이지 않는다
    wide = await listing(
        client, period="CUSTOM", dateFrom=str(day - timedelta(days=9)), dateTo=str(day)
    )
    assert nos(wide) == [1, 2, 3, 4, 6]


async def test_custom_day_follows_hospital_time_zone(
    client: AsyncClient,
    db_session: AsyncSession,
    frozen: Freeze,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """TEST-ADM-JOB-05e: 직접 입력(오늘 하루)의 경계가 병원 시간대 기준이다"""
    day = past_day()
    before = day - timedelta(days=1)
    frozen(day, time(0, 1))
    kim = (await team(db_session))["kim"]
    await new_case(db_session, kim, 1, readings=(DONE,), created=at(before, 23, 59))
    await new_case(db_session, kim, 2, readings=(DONE,), created=at(day, 0, 0))
    await new_case(db_session, kim, 3, readings=(DONE,), created=at(day, 0, 1))
    assert (await login(client, "ops01")).status_code == 200

    def custom(start: date, end: date | None = None) -> dict[str, str]:
        return {"period": "CUSTOM", "dateFrom": str(start), "dateTo": str(end or start)}

    assert nos(await listing(client, **custom(day))) == [2, 3]
    assert nos(await listing(client, **custom(before))) == [1]
    # period 없이 날짜만 보내면 직접 입력(예전 호출과 호환)
    assert nos(await listing(client, dateFrom=str(day))) == [2, 3]
    # 23:59 에 본 '오늘'(직접 입력 기본값)은 아직 전날이다
    frozen(before, time(23, 59))
    assert nos(await listing(client, period="CUSTOM")) == [1]
    # 00:00 이 되면 오늘이 바뀐다
    frozen(day, time(0, 0))
    assert nos(await listing(client, period="CUSTOM")) == [2, 3]
    # 시간대는 설치 값이다. UTC 병원이면 서울 0시 앞뒤 세 건이 모두 UTC 전날이다
    monkeypatch.setattr(settings, "mediup_hospital_timezone", "UTC")
    assert nos(await listing(client, **custom(before))) == [1, 2, 3]


async def test_failed_chip_and_overview_count_the_same(
    client: AsyncClient, db_session: AsyncSession, frozen: Freeze
) -> None:
    """TEST-ADM-JOB-06 · TEST-ADM-OV-05: 처리 실패 칩 = 01.01 ④ = 확인 항목

    23:50 처리 실패 건이 다음 날 08:00에도 ④ 처리 실패 수와 확인 항목에 남고, 링크로
    연 04.01 '처리 실패' 칩 건수와 같다. ④ 대기도 기간과 관계없다.
    """
    day = past_day()
    frozen(day, time(8, 0))
    kim = (await team(db_session))["kim"]
    late = at(day - timedelta(days=1), 23, 50)
    first = await failed_case(db_session, kim, 1, late)
    # 닷새 전부터 읽는 중인 작업. ④ 대기에 든다
    old = at(day - timedelta(days=5), 10, 0)
    await new_case(db_session, kim, 2, readings=(RUNNING,), created=old)
    assert (await login(client, "ops01")).status_code == 200

    body = await home(client)
    jobs = tile_of(body, "jobs")
    assert (jobs["waiting"], jobs["failed"], jobs["status"]) == (1, 1, "WARNING")
    [todo] = [t for t in body["todos"] if t["type"] == "FAILED"]
    chip = await listing(client, chip="FAILED")
    ref = row_of(chip, first.display_no)["jobRef"]
    assert todo["count"] == chip["counts"]["failed"] == jobs["failed"] == 1
    assert (todo["targetScreen"], todo["targetQuery"]) == (
        "04.02",
        f"/console/jobs/{ref}",
    )

    await failed_case(db_session, kim, 3, at(day - timedelta(days=1), 22, 0), visit=0)
    body = await home(client)
    [todo] = [t for t in body["todos"] if t["type"] == "FAILED"]
    assert todo["targetQuery"] == "/console/jobs?chip=FAILED"
    chip = await listing(client, chip="FAILED")
    assert (
        todo["count"]
        == chip["counts"]["failed"]
        == len(chip["items"])
        == tile_of(body, "jobs")["failed"]
        == 2
    )


async def test_unknown_job_counts_as_waiting(
    client: AsyncClient,
    db_session: AsyncSession,
    frozen: Freeze,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Q-185: 상태를 받지 못한 '확인 불가' 작업도 04.01 '전체'와 01.01 ④ 대기에 든다"""
    day = past_day()
    frozen(day, time(8, 0))
    kim = (await team(db_session))["kim"]
    old = at(day - timedelta(days=3), 10, 0)
    lost = await new_case(db_session, kim, 1, readings=(RUNNING,), created=old)
    await new_case(db_session, kim, 2, readings=(RUNNING,), created=old)
    real = jobs.snapshot_or_none

    async def broken(db: AsyncSession, case: Case) -> Any:
        return None if case.id == lost.id else await real(db, case)

    monkeypatch.setattr(jobs, "snapshot_or_none", broken)
    assert (await login(client, "ops01")).status_code == 200

    body = await listing(client)
    assert nos(body) == [1, 2]
    assert row_of(body, 1)["status"] == "UNKNOWN"
    jobs_tile = tile_of(await home(client), "jobs")
    # 처리 실패가 0건이어도 확인 불가 작업이 있으면 정상이 아니다
    assert (jobs_tile["status"], jobs_tile["waiting"], jobs_tile["failed"]) == (
        "WARNING",
        2,
        0,
    )
