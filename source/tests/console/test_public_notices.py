"""API-PUB-NOTICE-01 로그인 화면 공지 · 03.10 파일 접수 한도(의료진 세션 요청)

TEST-NOTICE-02: LOGIN 대상 공지가 로그인 없이 보이고 응답에 제목, 기간, 영향 말고
다른 값이 없음. '목록 위만' 공지는 로그인 화면에 없음. 공지는 합성 값이다.
"""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.hospital_notice import HospitalNotice
from app.routers import public_notices
from app.services.console import policy
from tests.console.conftest import ORG

URL = "/api/v1/public/notices/login"


@pytest.fixture(autouse=True)
def fresh() -> Iterator[None]:
    public_notices.reset()
    settings.mediup_public_notice_cache_seconds = 0
    settings.mediup_public_notice_rate_per_minute = 60
    yield
    public_notices.reset()


async def notice(
    db: AsyncSession,
    title: str,
    placements: list[str],
    *,
    start: timedelta = timedelta(hours=-1),
    end: timedelta | None = timedelta(hours=2),
    ended: bool = False,
    tenant: str = ORG,
    kind: str = "maintenance",
) -> HospitalNotice:
    now = datetime.now(UTC)
    starts, ends = now + start, (now + end) if end is not None else None
    published: dict[str, Any] = {
        "kind": kind,
        "title": title,
        "impact": "요약 열기가 30분 늦어질 수 있습니다.",
        "feature": "요약",
        "startsAt": starts.isoformat(),
        "endsAt": ends.isoformat() if ends else None,
        "audience": "clinicians",
        "placements": placements,
        "memo": "내부 메모",
        "author": "운영자",
    }
    row = HospitalNotice(
        number=str(uuid4()),
        tenant=tenant,
        revision=1,
        published_version=1,
        draft=published,
        published=published,
        starts_at=starts,
        ends_at=ends,
        ended_at=now if ended else None,
        published_at=now,
        updated_at=now,
    )
    db.add(row)
    await db.commit()
    return row


async def test_login_notices_show_only_title_period_and_impact(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    await notice(db_session, "정기 점검", ["list", "login"])
    await notice(db_session, "목록 위만", ["list"])
    await notice(db_session, "로그인만", ["login"])
    await notice(db_session, "예약", ["login"], start=timedelta(hours=3))
    await notice(db_session, "지난 공지", ["login"], end=timedelta(minutes=-1))
    await notice(db_session, "종료한 공지", ["login"], ended=True)
    await notice(db_session, "다른 기관", ["login"], tenant="other")

    res = await client.get(URL)  # 로그인 없음
    assert res.status_code == 200, res.text
    items = res.json()
    assert sorted(i["title"] for i in items) == ["로그인만", "정기 점검"]
    for item in items:
        assert set(item) == {"title", "startAt", "endAt", "impact"}
        assert item["impact"] == "요약 열기가 30분 늦어질 수 있습니다."
    assert "내부 메모" not in res.text and "운영자" not in res.text
    assert res.headers["cache-control"].startswith("public")


async def test_login_notices_are_rate_limited_and_cached(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    settings.mediup_public_notice_rate_per_minute = 2
    assert (await client.get(URL)).status_code == 200
    assert (await client.get(URL)).status_code == 200
    res = await client.get(URL)
    assert res.status_code == 429
    assert res.json()["error"]["code"] == "RATE_LIMITED"

    public_notices.reset()
    settings.mediup_public_notice_rate_per_minute = 60
    settings.mediup_public_notice_cache_seconds = 60
    assert (await client.get(URL)).json() == []
    await notice(db_session, "새 공지", ["login"])
    # 60초 동안은 담아 둔 응답 [제안]
    assert (await client.get(URL)).json() == []
    public_notices.reset()
    assert [i["title"] for i in (await client.get(URL)).json()] == ["새 공지"]


async def test_login_notices_need_the_console_tenant(client: AsyncClient) -> None:
    settings.mediup_console_tenant = None
    assert (await client.get(URL)).status_code == 404


async def test_intake_limits_are_fixed_count_and_smaller_size(
    db_session: AsyncSession,
) -> None:
    """03.10 ⑧ 파일 수는 고정 300(제품 기준), ⑨ 크기는 병원 값과 엔진 한도 중 작은 값"""
    limits = await policy.intake_limits(db_session, ORG)
    assert limits["maxFilesPerIntake"] == 300
    assert limits["bulk"] == {"folders": 20, "files": 300}
    assert limits["allowedTypes"] == ["PDF", "JPG", "PNG", "TIFF"]
    assert limits["maxFileSizeMB"] == min(100, policy.engine_max_mb())


async def test_login_notices_put_incidents_first_and_keep_two(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """TEST-NOTICE-03: 장애 1건, 점검 2건이면 장애, 점검 순 2건.

    종료 미정 장애는 endAt 을 싣지 않는다.
    """
    await notice(db_session, "늦은 점검", ["login"], start=timedelta(minutes=-10))
    await notice(db_session, "이른 점검", ["login"], start=timedelta(hours=-2))
    await notice(
        db_session,
        "요약 장애",
        ["login"],
        kind="incident",
        end=None,
        start=timedelta(minutes=-5),
    )
    res = await client.get(URL)
    assert res.status_code == 200, res.text
    items = res.json()
    assert [i["title"] for i in items] == ["요약 장애", "이른 점검"]
    assert set(items[0]) == {"title", "startAt", "impact"}
    assert set(items[1]) == {"title", "startAt", "endAt", "impact"}
