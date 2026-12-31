"""03.01 · 03.02b 목록 위 공지(ADM 08.03 게시, TEST-NOTICE-01 의 의료진 쪽)

운영콘솔 공용 notices.list_top · dismiss 를 의료진 세션으로 읽고 닫는다. 공지와 계정은
모두 합성이다.
"""

from datetime import UTC, datetime, timedelta
from typing import Any

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.hospital_notice import HospitalNotice
from tests.clinician.cases_helpers import person, signed_in
from tests.clinician.test_summary import events
from tests.console.conftest import (
    BROWSER,
    HOST,
    ORG,
    console_env,  # noqa: F401 — autouse
)

API = HOST + "/api/v1/clinician/notices"


async def posted(
    db: AsyncSession,
    number: str,
    *,
    kind: str = "maintenance",
    placements: tuple[str, ...] = ("list",),
    version: int = 1,
    start: timedelta = timedelta(minutes=-30),
) -> HospitalNotice:
    now = datetime.now(UTC)
    content: dict[str, Any] = {
        "kind": kind,
        "title": f"공지 {number}",
        "impact": "접속 또는 처리 지연 가능",
        "startsAt": (now + start).isoformat(),
        "endsAt": (now + timedelta(hours=2)).isoformat(),
        "placements": list(placements),
    }
    row = HospitalNotice(
        number=number,
        tenant=ORG,
        revision=version,
        published_version=version,
        draft=content,
        published=content,
        starts_at=now + start,
        ends_at=now + timedelta(hours=2),
        published_at=now,
        updated_at=now,
    )
    db.add(row)
    await db.commit()
    return row


async def test_list_top_notices_for_clinician_and_intake(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """목록 위 대상만, 게시 시각 뒤만, 장애 먼저. 문서접수 계정도 같은 공지를 본다"""
    await posted(db_session, "n-maint")
    await posted(db_session, "n-incident", kind="incident")
    await posted(db_session, "n-login", placements=("login",))
    await posted(db_session, "n-later", start=timedelta(hours=1))
    await person(db_session, "doc01", "김의료")
    h = await signed_in(client, "doc01")
    res = await client.get(API, headers=h)
    assert res.status_code == 200, res.text
    items = res.json()["items"]
    assert [i["id"] for i in items] == ["n-incident", "n-maint"]
    assert items[0]["type"] == "INCIDENT" and items[1]["type"] == "MAINTENANCE"
    assert set(items[0]) == {
        "id",
        "version",
        "type",
        "title",
        "impact",
        "startAt",
        "endAt",
        "updatedAt",
    }
    await person(db_session, "rcv01", "박접수", role="intake", position=None)
    h2 = await signed_in(client, "rcv01")
    assert [i["id"] for i in (await client.get(API, headers=h2)).json()["items"]] == [
        "n-incident",
        "n-maint",
    ]


async def test_dismiss_hides_until_new_version(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """닫으면 그 판만 빠지고, 수정 게시로 판이 오르면 다시 보인다"""
    row = await posted(db_session, "n-1")
    await person(db_session, "doc01", "김의료")
    h = await signed_in(client, "doc01")
    res = await client.post(f"{API}/n-1/dismiss", json={"version": 1}, headers=h)
    assert res.status_code == 204, res.text
    assert (await client.get(API, headers=h)).json()["items"] == []
    logged = await events(db_session, "NOTICE_DISMISS")
    assert logged[0]["notice"] == "n-1" and logged[0]["version"] == 1
    row.published_version = 2
    await db_session.commit()
    assert [
        i["version"] for i in (await client.get(API, headers=h)).json()["items"]
    ] == [2]


async def test_dismiss_unknown_or_old_version_is_404(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    await posted(db_session, "n-1", version=2)
    await person(db_session, "doc01", "김의료")
    h = await signed_in(client, "doc01")
    old = await client.post(f"{API}/n-1/dismiss", json={"version": 1}, headers=h)
    assert old.status_code == 404
    gone = await client.post(f"{API}/n-x/dismiss", json={"version": 1}, headers=h)
    assert gone.status_code == 404
    bad = await client.post(f"{API}/n-1/dismiss", json={"version": 0}, headers=h)
    assert bad.status_code == 422


async def test_notices_need_sign_in(client: AsyncClient) -> None:
    """세션 없이는 공지를 주지 않는다(브라우저 요청이면 401)"""
    assert (await client.get(API, headers=BROWSER)).status_code == 401
