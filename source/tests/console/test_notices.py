"""ADM 08.03 내부 공지와 유지보수 안내

TEST-NOTICE-01: 대상과 게시 시각에 맞춰 의료진 목록 위(03.01 · 03.02b)에 공지가 보이고,
종료 · 닫기 · 새 판 재노출이 맞다. 공지는 서비스를 막지 않는다.
TEST-NOTICE-02: 운영콘솔에서 게시한 로그인 화면 공지가 인증 없이 제목 · 기간 · 영향만
보이고, '목록 위만' 공지는 로그인 화면에 없다.
권한(운영자 + 추가 권한 '공지 게시')과 감사 이벤트, 저장 · 게시 검사도 본다.
공지와 계정은 모두 합성이다.
"""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.audit_events import AuditEvent
from app.models.console import IntakeLimit
from app.models.local_account import LocalAccount
from app.routers import public_notices
from app.services import clock, solution_status
from app.services.console import notices as store
from tests.console.conftest import API, BROWSER, HOST, ORG, login, make

NOTICES = API + "/notices"
PUBLIC = HOST + "/api/v1/public/notices/login"
READER = "person:hospital:u_reader"


@pytest.fixture(autouse=True)
def fresh() -> Iterator[None]:
    public_notices.reset()
    settings.mediup_public_notice_cache_seconds = 60
    yield
    public_notices.reset()


async def operator(
    db: AsyncSession, login_id: str = "ops01", *, post: bool = True
) -> LocalAccount:
    row = await make(db, login_id, "이운영", ops=["operator"], dept="의료정보팀")
    if post:
        row.extra_permissions = ["notice_post"]
        await db.commit()
    return row


def local(delta: timedelta) -> str:
    """병원 시간 입력 칸 값(시간대 없음)"""
    return (datetime.now(clock.zone()) + delta).strftime("%Y-%m-%dT%H:%M")


def draft(**over: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "type": "MAINTENANCE",
        "title": "시스템 점검 예정",
        "impact": "접속 또는 처리 지연 가능",
        "startAt": local(timedelta(minutes=-30)),
        "endAt": local(timedelta(hours=2)),
        "targets": ["LIST_TOP", "LOGIN"],
    }
    data.update(over)
    return data


async def save(
    client: AsyncClient, body: dict[str, Any], number: str | None = None
) -> dict[str, Any]:
    number = number or str(uuid4())
    res = await client.put(
        f"{NOTICES}/{number}", headers=BROWSER, json={"revision": 0, "draft": body}
    )
    assert res.status_code == 200, res.text
    data: dict[str, Any] = res.json()
    return data


async def publish(
    client: AsyncClient, saved: dict[str, Any], **flags: bool
) -> dict[str, Any]:
    res = await client.post(
        f"{NOTICES}/{saved['id']}/publish",
        headers=BROWSER,
        json={"revision": saved["revision"], **flags},
    )
    assert res.status_code == 200, res.text
    data: dict[str, Any] = res.json()
    return data


async def events(db: AsyncSession, number: str) -> list[AuditEvent]:
    return list(
        await db.scalars(
            select(AuditEvent)
            .where(AuditEvent.entity_id == number)
            .order_by(AuditEvent.id)
        )
    )


async def test_list_top_follows_target_time_close_and_new_version(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """TEST-NOTICE-01"""
    await operator(db_session)
    assert (await login(client, "ops01")).status_code == 200

    later = await save(
        client,
        draft(
            title="야간 점검",
            startAt=local(timedelta(hours=5)),
            endAt=local(timedelta(hours=6)),
        ),
    )
    assert later["state"] == "DRAFT"
    assert (await publish(client, later))["state"] == "SCHEDULED"
    login_only = await publish(
        client, await save(client, draft(title="로그인만", targets=["LOGIN"]))
    )
    assert login_only["state"] == "ACTIVE"
    now_on = await publish(
        client,
        await save(client, draft(title="지금 점검", targets=["LIST_TOP"])),
        allowOverlap=True,
    )
    assert now_on["state"] == "ACTIVE" and now_on["version"] == 1

    shown = await store.list_top(db_session, ORG, READER)
    assert [n["title"] for n in shown] == ["지금 점검"]
    assert shown[0]["type"] == "MAINTENANCE" and shown[0]["version"] == 1

    # 닫으면 그 사람에게서 그 판만 사라지고, 수정 게시(새 판)는 다시 보인다
    assert await store.dismiss(db_session, ORG, now_on["id"], 1, READER)
    await db_session.commit()
    assert await store.list_top(db_session, ORG, READER) == []
    assert await store.list_top(db_session, ORG, "person:hospital:u_other")
    edited = await client.put(
        f"{NOTICES}/{now_on['id']}",
        headers=BROWSER,
        json={
            "revision": now_on["revision"],
            "draft": draft(title="지금 점검(연장)", targets=["LIST_TOP"]),
        },
    )
    assert edited.status_code == 200, edited.text
    assert edited.json()["changed"] is True
    again = await publish(client, edited.json(), allowOverlap=True)
    assert again["version"] == 2
    shown = await store.list_top(db_session, ORG, READER)
    assert [(n["title"], n["version"]) for n in shown] == [("지금 점검(연장)", 2)]

    # 장애 안내는 종료 미정이 되고 점검보다 먼저 보인다
    incident = await publish(
        client,
        await save(
            client,
            draft(
                type="INCIDENT",
                title="요약 생성 지연",
                impact="새 자료 처리 지연",
                endAt=None,
                targets=["LIST_TOP"],
            ),
        ),
        allowOverlap=True,
    )
    shown = await store.list_top(db_session, ORG, READER)
    assert [n["type"] for n in shown] == ["INCIDENT", "MAINTENANCE"]
    assert shown[0]["endAt"] is None

    # 게시 종료는 바로 내린다
    ended = await client.post(
        f"{NOTICES}/{incident['id']}/end",
        headers=BROWSER,
        json={"revision": incident["revision"]},
    )
    assert ended.status_code == 200 and ended.json()["state"] == "ENDED"
    shown = await store.list_top(db_session, ORG, READER)
    assert [n["title"] for n in shown] == ["지금 점검(연장)"]

    # 공지는 서비스를 막지 않는다: 접수 제한이 생기지 않는다
    assert await db_session.scalar(select(func.count()).select_from(IntakeLimit)) == 0

    trail = [e.detail["event"] for e in await events(db_session, now_on["id"])]
    assert trail == [
        "NOTICE_CREATED",
        "NOTICE_PUBLISHED",
        "NOTICE_DRAFT_SAVED",
        "NOTICE_UPDATED",
    ]
    ends = [e.detail["event"] for e in await events(db_session, incident["id"])]
    assert ends[-1] == "NOTICE_ENDED"
    for row in await events(db_session, now_on["id"]):
        assert "지금 점검" not in str(row.detail)
        assert row.detail["mediupAudit"]["tenant"] == ORG


async def test_login_screen_gets_only_title_period_and_impact(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """TEST-NOTICE-02: 게시하면 캐시를 비워 바로 보인다. '목록 위만'은 없다"""
    await operator(db_session)
    assert (await login(client, "ops01")).status_code == 200
    assert (await client.get(PUBLIC)).json() == []

    both = await publish(client, await save(client, draft(title="로그인 공지")))
    await publish(
        client,
        await save(client, draft(title="목록 위만", targets=["LIST_TOP"])),
        allowOverlap=True,
    )
    client.cookies.clear()
    items = (await client.get(PUBLIC)).json()
    assert [i["title"] for i in items] == ["로그인 공지"]
    assert set(items[0]) == {"title", "startAt", "endAt", "impact"}
    start = datetime.fromisoformat(items[0]["startAt"])
    assert start.tzinfo is not None
    assert abs(start - (datetime.now(UTC) - timedelta(minutes=30))) < timedelta(
        minutes=2
    )

    assert (await login(client, "ops01")).status_code == 200
    res = await client.post(
        f"{NOTICES}/{both['id']}/end",
        headers=BROWSER,
        json={"revision": both["revision"]},
    )
    assert res.status_code == 200
    client.cookies.clear()
    assert (await client.get(PUBLIC)).json() == []


async def test_only_operators_with_notice_post_change_notices(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """운영자는 열고, 저장 · 게시 · 종료는 '공지 게시'가 있어야 한다(서버 검사)"""
    await operator(db_session, "ops02", post=False)
    await make(db_session, "sys01", "박시스템", ops=["system_admin"], dept="전산팀")
    assert (await login(client, "ops02")).status_code == 200
    listed = await client.get(NOTICES, headers=BROWSER)
    assert listed.status_code == 200 and listed.json()["can"]["post"] is False
    res = await client.put(
        f"{NOTICES}/{uuid4()}", headers=BROWSER, json={"revision": 0, "draft": draft()}
    )
    assert res.status_code == 403 and res.json()["error"]["code"] == "NOTICE_FORBIDDEN"
    page = await client.get(HOST + "/console/support/notices", headers=BROWSER)
    assert page.status_code == 200

    assert (await login(client, "sys01")).status_code == 200
    assert (await client.get(NOTICES, headers=BROWSER)).status_code == 403
    page = await client.get(HOST + "/console/support/notices", headers=BROWSER)
    assert page.status_code == 403


async def test_publish_checks_time_fields_overlap_and_numbers(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """종료가 시작보다 빠르면 저장 차단, 예정 점검은 종료 필수, 같은 기간은 경고 뒤
    선택, 등록번호처럼 보이는 숫자는 게시 전 경고 [제안]"""
    await operator(db_session)
    assert (await login(client, "ops01")).status_code == 200

    res = await client.put(
        f"{NOTICES}/{uuid4()}",
        headers=BROWSER,
        json={
            "revision": 0,
            "draft": draft(startAt=local(timedelta(hours=2)), endAt=local(timedelta())),
        },
    )
    assert (
        res.status_code == 422 and res.json()["error"]["code"] == "NOTICE_TIME_INVALID"
    )

    open_end = await save(client, draft(endAt=None))
    res = await client.post(
        f"{NOTICES}/{open_end['id']}/publish",
        headers=BROWSER,
        json={"revision": open_end["revision"]},
    )
    assert res.status_code == 422 and res.json()["error"]["code"] == "NOTICE_INCOMPLETE"

    # 같은 내용으로 다시 저장하는 아래 확인에 쓰려고 본문을 한 번만 만든다
    # (draft() 는 지금 시각을 분 단위로 읽어 분이 넘어가면 내용이 달라진다)
    body = draft()
    first = await publish(client, await save(client, body))
    assert first["state"] == "ACTIVE"
    second = await save(client, draft(title="같은 시간 점검"))
    res = await client.post(
        f"{NOTICES}/{second['id']}/publish",
        headers=BROWSER,
        json={"revision": second["revision"]},
    )
    assert res.status_code == 409 and res.json()["error"]["code"] == "NOTICE_OVERLAP"
    assert (await publish(client, second, allowOverlap=True))["state"] == "ACTIVE"

    numbered = await save(
        client, draft(title="12345678 환자 관련 점검", targets=["LOGIN"])
    )
    res = await client.post(
        f"{NOTICES}/{numbered['id']}/publish",
        headers=BROWSER,
        json={"revision": numbered["revision"], "allowOverlap": True},
    )
    assert (
        res.status_code == 409 and res.json()["error"]["code"] == "NOTICE_SUSPECT_PHI"
    )
    done = await publish(client, numbered, allowOverlap=True, allowSuspect=True)
    assert done["state"] == "ACTIVE"

    # 같은 요청 번호로 다시 저장해도 한 건이고 판이 오르지 않는다
    again = await client.put(
        f"{NOTICES}/{first['id']}",
        headers=BROWSER,
        json={"revision": first["revision"], "draft": body},
    )
    assert again.status_code == 200 and again.json()["revision"] == first["revision"]
    stale = await client.put(
        f"{NOTICES}/{first['id']}",
        headers=BROWSER,
        json={"revision": 0, "draft": draft(title="오래된 판")},
    )
    assert (
        stale.status_code == 409 and stale.json()["error"]["code"] == "NOTICE_CHANGED"
    )


async def test_prefill_from_health_names_only_affected_features(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: Any
) -> None:
    """⑥ 05.02 에서 오면 영향 있는 기능만 채운다. 모르는 구성 요소는 404"""
    from tests.console.test_health import engine, steady

    steady(monkeypatch)
    engine(monkeypatch, None)
    # 작업자가 멈춰 처리 대기열이 위험: 새 자료 처리만 중단
    monkeypatch.setattr(solution_status, "worker_state", lambda: (False, 900.0))
    await operator(db_session)
    assert (await login(client, "ops01")).status_code == 200
    res = await client.get(NOTICES + "/prefill?component=QUEUE", headers=BROWSER)
    assert res.status_code == 200, res.text
    assert res.json()["impact"] == {"ingest": "STOPPED"}
    res = await client.get(NOTICES + "/prefill?component=nope", headers=BROWSER)
    assert res.status_code == 404


async def test_publish_warns_when_the_system_clock_is_off(
    client: AsyncClient,
    db_session: AsyncSession,
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """05.03 → 08.03 시스템 시각: 내부 시간원과 맞지 않으면 게시 전에 경고 [제안].
    값을 받지 못하면 경고하지 않는다(서버 시각만 보인다)"""
    await operator(db_session)
    assert (await login(client, "ops01")).status_code == 200
    listed = (await client.get(NOTICES, headers=BROWSER)).json()
    assert listed["clock"] == "UNKNOWN"
    state = tmp_path / "time.json"
    state.write_text('{"synced": true, "offsetSeconds": 120}', encoding="utf-8")
    monkeypatch.setattr(settings, "mediup_time_sync_file", str(state))
    assert (await client.get(NOTICES, headers=BROWSER)).json()["clock"] == "DRIFT"
    saved = await save(client, draft())
    res = await client.post(
        f"{NOTICES}/{saved['id']}/publish",
        headers=BROWSER,
        json={"revision": saved["revision"]},
    )
    assert res.status_code == 409
    assert res.json()["error"]["code"] == "NOTICE_CLOCK_MISMATCH"
    assert (await publish(client, saved, allowClock=True))["state"] == "ACTIVE"
