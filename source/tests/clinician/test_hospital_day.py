"""의료진 03.01 날짜 경계는 병원 날짜(clock, 운영콘솔 묶음 7 연계 2번)

고정 시계로 자정 앞뒤(23:59 · 00:00 · 00:10)에 '오늘 진료' · '내일' 건수, 진료 예정일
'오늘/내일' 기준(serverToday), 준비 현황 배너가 병원 날짜를 따르고 운영콘솔 01.01 배너
(TEST-ADM-OV-02)와 같은지 본다. 계정과 접수 건은 모두 합성이다.
"""

from datetime import UTC, datetime, time, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.mediup import ReadingStatus
from app.services.console import overview
from tests.console.conftest import (  # noqa: F401 — console_env 는 autouse
    HOST,
    ORG,
    Freeze,
    clinical_login,
    console_env,
    frozen,
    past_day,
)
from tests.console.test_jobs import new_case, team

CASES = HOST + "/api/v1/clinician/cases"


@pytest.mark.parametrize(
    ("at", "shift"),
    [(time(23, 59), 0), (time(0, 0), 1), (time(0, 10), 1)],
)
async def test_today_and_tomorrow_follow_hospital_day(
    client: AsyncClient,
    db_session: AsyncSession,
    frozen: Freeze,  # noqa: F811
    at: time,
    shift: int,
) -> None:
    """23:59 에는 D 가 오늘, 00:00 · 00:10 에는 D+1 이 오늘"""
    day = past_day()
    frozen(day, time(12, 0))
    people = await team(db_session)
    kim = people["kim"]
    done, queued = ReadingStatus.DONE, ReadingStatus.QUEUED
    await new_case(db_session, kim, 1, readings=(done,), visit=0)  # D
    await new_case(db_session, kim, 2, readings=(queued,), visit=1)  # D+1
    await new_case(db_session, kim, 3, readings=(queued,), visit=1)  # D+1
    frozen(day + timedelta(days=shift), at)
    h = await clinical_login(client, "10231")
    body = (await client.get(CASES, headers=h)).json()
    today = day + timedelta(days=shift)
    assert body["serverToday"] == today.isoformat()
    expected_today = 1 if shift == 0 else 2
    expected_tomorrow = 2 if shift == 0 else 0
    assert body["counts"]["today"] == expected_today
    assert body["counts"]["tomorrow"] == expected_tomorrow
    assert body["today"]["total"] == expected_today
    # 같은 시각의 운영콘솔 01.01 배너와 합계가 같다(TEST-ADM-OV-02)
    ready = await overview.readiness(db_session, ORG)
    assert ready is not None and ready.total == body["today"]["total"]


async def test_same_day_rows_follow_intake_time(
    client: AsyncClient,
    db_session: AsyncSession,
    frozen: Freeze,  # noqa: F811
) -> None:
    """12-16 PO: 진료 예정 시각이 없으면 같은 날 안에서는 접수 시각 순(이른 접수 위)"""
    day = past_day()
    frozen(day, time(12, 0))
    people = await team(db_session)
    kim = people["kim"]
    done, queued = ReadingStatus.DONE, ReadingStatus.QUEUED
    noon = datetime.combine(day, time(12, 0), tzinfo=UTC)
    await new_case(
        db_session, kim, 1, readings=(done,), visit=0, created=noon - timedelta(hours=1)
    )
    await new_case(
        db_session,
        kim,
        2,
        readings=(queued,),
        visit=0,
        created=noon - timedelta(hours=3),
    )
    await new_case(
        db_session, kim, 3, readings=(done,), visit=0, created=noon - timedelta(hours=2)
    )
    h = await clinical_login(client, "10231")
    body = (await client.get(CASES + "?status=today", headers=h)).json()
    assert [i["displayNo"] for i in body["items"]] == [2, 3, 1]


def test_same_day_order_puts_patient_check_first_among_untimed() -> None:
    """03.01 ⑩(12-16 PO): 시각 있는 건이 위, 시각 없는 건끼리는 환자 확인 필요가 위,
    같은 상태끼리는 접수 시각이 이른 순"""
    from app.services.clinician.cases import Row, same_day_order

    base = datetime(2026, 12, 16, 8, 0, tzinfo=UTC)
    day = base.date()

    def row(name: str, code: str, minutes: int, at: time | None = None) -> Row:
        received = base + timedelta(minutes=minutes)
        return Row({"name": name}, code, day, received, at)

    rows = [
        row("done-early", "READY", 10),
        row("check-late", "NEEDS_PATIENT_CHECK", 40),
        row("timed-late", "READY", 0, time(14, 0)),
        row("done-late", "READY", 30),
        row("check-early", "NEEDS_PATIENT_CHECK", 20),
        row("timed-early", "NEEDS_PATIENT_CHECK", 50, time(9, 30)),
    ]
    assert [r.view["name"] for r in same_day_order(rows)] == [
        "timed-early",
        "timed-late",
        "check-early",
        "check-late",
        "done-early",
        "done-late",
    ]
