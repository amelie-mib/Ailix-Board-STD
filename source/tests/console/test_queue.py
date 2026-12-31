"""ADM 04.04 처리 대기와 대기열 운영 (TEST-ADM-QUEUE-01)

지연을 실패로 오인하지 않는지, 대기열이 07.07 운영 작업으로만 멈추고 다시 보내는지,
화면에 조치가 없는지 본다. 합성 접수 건만 쓰고, 질문 대기는 모의 엔진의 작업 목록
(source=chat)으로 센다.
"""

from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.audit_events import AuditEvent
from app.models.mediup import DocumentReading, ReadingStatus
from app.models.reading_queue import ReadingQueue
from app.services import worker
from app.services.console import intake_limit, policy
from tests.console.conftest import API, BROWSER, ORG, login
from tests.console.test_jobs import audit, new_case, team

QUESTION_TEXT = "합성 질문 본문"
REAL_CLIENT = httpx.AsyncClient


def chat_jobs(monkeypatch: Any, answer: httpx.Response) -> list[httpx.Request]:
    """엔진의 작업 목록(`GET /v2/agents/{id}/jobs`)을 모의한다. 받은 요청 목록"""
    seen: list[httpx.Request] = []

    def serve(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return answer

    monkeypatch.setattr(settings, "engine_vendor_base_url", "https://studio.test")
    monkeypatch.setattr(settings, "engine_chat_model", "agt_test")
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda *a, **k: REAL_CLIENT(*a, transport=httpx.MockTransport(serve), **k),
    )
    return seen


async def view(client: AsyncClient) -> dict[str, Any]:
    response = await client.get(API + "/queue", headers=BROWSER)
    assert response.status_code == 200, response.text
    assert QUESTION_TEXT not in response.text
    body: dict[str, Any] = response.json()
    return body


async def test_delay_is_not_failure(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: Any
) -> None:
    """TEST-ADM-QUEUE-01: 지연은 '지연', 실패는 대기 목록에 없다. 질문 대기는 따로
    세고, 엔진 작업 중 source=chat 이 끝나지 않은 것이다(커밋 I, Q-139 ~ Q-142)"""
    # 앞 시험의 작업자 박동이 남으면 '상태 수집 지연'이 된다
    monkeypatch.setattr(worker, "last_beat", None)

    async def qa_on(db: Any) -> bool:
        return True

    monkeypatch.setattr(policy, "qa_allowed", qa_on)
    people = await team(db_session)
    kim = people["kim"]
    old = datetime.now(UTC) - timedelta(hours=2)
    q, bad = ReadingStatus.QUEUED, ReadingStatus.FAILED
    late = await new_case(db_session, kim, 1, readings=(q,), created=old)
    await db_session.refresh(kim)
    await new_case(db_session, kim, 2, readings=(q,))
    await db_session.refresh(kim)
    await new_case(db_session, kim, 3, readings=(bad,), created=old)
    assert late.id
    asked = (datetime.now(UTC) - timedelta(minutes=2)).timestamp()
    assert (await login(client, "ops01")).status_code == 200
    seen = chat_jobs(
        monkeypatch,
        httpx.Response(
            200,
            json={
                "object": "list",
                "total_count": 1,
                "data": [{"id": "job-q", "status": "queued", "created_at": asked}],
            },
        ),
    )
    body = await view(client)
    (request,) = seen
    assert request.url.path == "/v2/agents/agt_test/jobs"
    assert request.url.params.get_list("source") == ["chat"]
    assert request.url.params.get_list("status") == ["queued", "in_progress"]
    docs = [r for r in body["items"] if r["kind"] != "QUESTION"]
    assert [r["status"] for r in docs] == ["DELAYED", "WAITING"]
    assert all(r["status"] != "FAILED" for r in body["items"])
    assert body["waitingCount"] == 2 and body["delayed"] is True
    # ③ 지연 기준은 설치 값(요약 30분, 질문 30초)
    assert body["delayThreshold"] == {"summarySec": 1800, "chatSec": 30}
    assert body["oldestWaitSec"] >= 7000
    assert body["state"] is None and body["maintenance"] is False
    # ⑤ 질문 응답 대기는 한 줄로 묶어 건수와 가장 오래된 대기만
    question = next(r for r in body["items"] if r["kind"] == "QUESTION")
    assert (question["jobRef"], question["count"], question["status"]) == (
        None,
        1,
        "DELAYED",
    )
    assert body["questionCount"] == 1 and body["qaEnabled"] is True

    # 기준을 넘지 않으면 '정상 대기'
    monkeypatch.setattr(
        settings, "mediup_console_queue_delay_summary_seconds", 3 * 3600
    )
    monkeypatch.setattr(settings, "mediup_console_queue_delay_chat_seconds", 600)
    body = await view(client)
    assert {r["status"] for r in body["items"]} == {"WAITING"}
    assert body["delayed"] is False

    # 질문 기능이 없는 구성은 질문 행을 숨긴다(⑦)
    async def no_qa(db: Any) -> bool:
        return False

    monkeypatch.setattr(policy, "qa_allowed", no_qa)
    body = await view(client)
    assert all(r["kind"] != "QUESTION" for r in body["items"])
    assert body["qaEnabled"] is False
    assert len(await audit(db_session, "ADMIN_QUEUE_VIEW")) == 3


async def test_questions_the_engine_cannot_count_are_not_drawn_as_zero(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: Any
) -> None:
    """질문 대기를 엔진에서 세지 못하면 건수 None 과 '확인 불가' 행이고 0 이 아니다.
    가장 오래 기다린 시간도 None 이고 지연으로 보지 않으며 마지막 확인 시각을 준다
    (Figma 04.04 ⑦, Q-296). 끝나지 않은 질문 작업이 없으면 질문 행이 없다"""
    monkeypatch.setattr(worker, "last_beat", None)

    async def qa_on(db: Any) -> bool:
        return True

    monkeypatch.setattr(policy, "qa_allowed", qa_on)
    people = await team(db_session)
    old = datetime.now(UTC) - timedelta(hours=2)
    await new_case(
        db_session, people["kim"], 1, readings=(ReadingStatus.QUEUED,), created=old
    )
    assert (await login(client, "ops01")).status_code == 200
    chat_jobs(monkeypatch, httpx.Response(503))
    body = await view(client)
    question = next(r for r in body["items"] if r["kind"] == "QUESTION")
    assert (question["status"], question["count"], question["at"]) == (
        "UNKNOWN",
        None,
        None,
    )
    assert body["questionCount"] is None
    assert body["oldestAt"] is None and body["oldestWaitSec"] is None
    assert datetime.fromisoformat(body["chatCheckedAt"]) > old
    # 요약 문서의 지연은 그대로 보인다. 질문 행이 지연을 켜지 않는다
    assert question["waitSec"] is None
    assert [r["status"] for r in body["items"] if r["kind"] != "QUESTION"] == [
        "DELAYED"
    ]

    chat_jobs(
        monkeypatch,
        httpx.Response(200, json={"object": "list", "total_count": 0, "data": []}),
    )
    body = await view(client)
    assert all(r["kind"] != "QUESTION" for r in body["items"])
    assert body["questionCount"] == 0
    assert body["oldestWaitSec"] >= 7000 and body["chatCheckedAt"]


async def test_throughput_waits_for_enough_samples(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """④ 최근 1시간 완료가 5건 미만이면 '수집 중', 넘으면 건수와 평균 처리 시간"""
    people = await team(db_session)
    await new_case(db_session, people["kim"], 1, readings=(ReadingStatus.DONE,) * 4)
    now = datetime.now(UTC)
    for row in await db_session.scalars(select(DocumentReading)):
        row.submitted_at = now - timedelta(minutes=10, seconds=40)
        row.finished_at = now - timedelta(minutes=10)
    await db_session.commit()
    assert (await login(client, "ops01")).status_code == 200
    speed = (await view(client))["throughput"]
    assert speed == {
        "completedLastHour": 4,
        "averageSec": None,
        "collecting": True,
        "minimum": 5,
    }

    await new_case(db_session, people["kim"], 2, readings=(ReadingStatus.DONE,) * 2)
    for row in await db_session.scalars(select(DocumentReading)):
        if row.finished_at is None:
            row.submitted_at = now - timedelta(minutes=5, seconds=40)
            row.finished_at = now - timedelta(minutes=5)
    # 1시간보다 오래 전에 끝난 것은 세지 않는다
    await new_case(db_session, people["kim"], 3, readings=(ReadingStatus.DONE,))
    for row in await db_session.scalars(select(DocumentReading)):
        if row.finished_at is None:
            row.submitted_at = now - timedelta(hours=3)
            row.finished_at = now - timedelta(hours=2)
    await db_session.commit()
    speed = (await view(client))["throughput"]
    assert (speed["completedLastHour"], speed["collecting"]) == (6, False)
    assert speed["averageSec"] == 40


async def test_maintenance_holds_and_resumes_queue(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: Any
) -> None:
    """TEST-ADM-QUEUE-01: 대기열은 07.07 운영 작업으로만 멈추고, 실패한 작업은 그대로"""
    monkeypatch.setattr(worker, "last_beat", None)
    people = await team(db_session)
    await new_case(db_session, people["kim"], 1, readings=(ReadingStatus.FAILED,))
    await new_case(db_session, people["kim"], 2, readings=(ReadingStatus.QUEUED,))
    assert (await login(client, "admin01")).status_code == 200
    # v1.0 은 화면 조치가 없다
    gone = await client.post(API + "/queue/actions", json={}, headers=BROWSER)
    assert gone.status_code in (404, 405)
    assert "control" not in await view(client)

    assert await intake_limit.start(
        db_session, ORG, intake_limit.MAINTENANCE, operation="OP-1"
    )
    await db_session.commit()
    body = await view(client)
    assert (body["maintenance"], body["state"]) == (True, "PAUSED")
    gate = await db_session.get(ReadingQueue, 1)
    assert gate is not None and gate.paused is True

    assert await intake_limit.end(
        db_session, ORG, intake_limit.MAINTENANCE, operation="OP-1"
    )
    await db_session.commit()
    body = await view(client)
    assert (body["maintenance"], body["state"]) == (False, None)
    db_session.expire_all()
    gate = await db_session.get(ReadingQueue, 1)
    assert gate is not None and gate.paused is False
    statuses = sorted(
        r.status for r in await db_session.scalars(select(DocumentReading))
    )
    assert statuses == sorted([ReadingStatus.FAILED, ReadingStatus.QUEUED])
    holds = [
        (e["event"], e["operation"])
        for e in (
            await audit(db_session, "QUEUE_HOLD")
            + await audit(db_session, "QUEUE_RESUME")
        )
    ]
    assert holds == [("QUEUE_HOLD", "OP-1"), ("QUEUE_RESUME", "OP-1")]
    actors = {
        r.actor
        for r in await db_session.scalars(select(AuditEvent))
        if r.detail and r.detail.get("event") in ("QUEUE_HOLD", "QUEUE_RESUME")
    }
    assert actors == {"system"}

    # 다른 사유(저장 공간 부족)는 대기열을 멈추지 않는다
    assert await intake_limit.start(db_session, ORG, intake_limit.STORAGE_FULL)
    await db_session.commit()
    gate = await db_session.get(ReadingQueue, 1)
    assert gate is not None and gate.paused is False


async def test_queue_permissions(client: AsyncClient, db_session: AsyncSession) -> None:
    """권한 없음: 운영 역할(운영자, 시스템 관리자)만 조회한다"""
    await team(db_session)
    assert (await login(client, "ops01")).status_code == 200
    await view(client)
    page = await client.get("https://test/console/queue", headers=BROWSER)
    assert page.status_code == 200 and 'data-screen="queue"' in page.text

    assert (await login(client, "acct01")).status_code == 200
    closed = await client.get(API + "/queue", headers=BROWSER)
    assert closed.status_code == 403
