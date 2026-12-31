"""질문 기능의 엔진 호출(공용 `engine_chat.ask`, 커밋 I)

AI 엔진사 문서 기반 Chat 을 모의 엔진으로 부른다. 합성 접수 건 · 합성 질문만 쓴다.
범위(요약에 포함된 문서의 남긴 사본), 다른 접수 건 섞임 차단, 사본 없음 오류, 엔진
오류 대응표, 응답 머리글 저장, 엔진에 보내는 값을 본다.
"""

import json
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.local_account import LocalAccount
from app.models.mediup import (
    Case,
    CaseDocument,
    DocumentReading,
    EngineConversation,
    EngineCopy,
    ReadingStatus,
)
from app.services import agent_service, engine_chat, engine_errors
from tests.console.test_jobs import FILE_NAME, PATIENT_NAME, new_case, read_as, team

REAL_CLIENT = httpx.AsyncClient
QUESTION = "합성 질문: 복용 중인 약은?"
SYSTEM = "의무기록에 있는 내용만 답한다. 진단과 치료 권고를 하지 않는다."
ANSWER = "혈압약을 복용 중입니다. 수술 이력이 있습니다."
SQUARE = [
    {"x": 0.1, "y": 0.2},
    {"x": 0.4, "y": 0.2},
    {"x": 0.4, "y": 0.25},
    {"x": 0.1, "y": 0.25},
]


class Engine:
    """모의 엔진. (메서드, 경로) 마다 응답 목록을 차례로 쓴다(남으면 마지막 것)"""

    def __init__(self, answers: dict[tuple[str, str], list[httpx.Response]]) -> None:
        self.answers = answers
        self.seen: list[httpx.Request] = []
        self.used: dict[tuple[str, str], int] = {}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(request)
        key = (request.method, request.url.path)
        queue = self.answers.get(key)
        if not queue:
            return httpx.Response(599)
        self.used[key] = self.used.get(key, 0) + 1
        return queue[min(self.used[key], len(queue)) - 1]

    def calls(self) -> list[str]:
        return [f"{r.method} {r.url.path}" for r in self.seen]

    def body(self, method: str, path: str) -> dict[str, Any]:
        found = next(r for r in self.seen if (r.method, r.url.path) == (method, path))
        body: dict[str, Any] = json.loads(found.content)
        return body


def serve(monkeypatch: pytest.MonkeyPatch, engine: Engine) -> Engine:
    monkeypatch.setattr(settings, "engine_vendor_base_url", "https://studio.test")
    monkeypatch.setattr(settings, "agent_poll_seconds", 0)
    monkeypatch.setattr(settings, "engine_chat_model", "agt_test")
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda *a, **k: REAL_CLIENT(*a, transport=httpx.MockTransport(engine), **k),
    )
    return engine


def headed(status: int, body: dict[str, Any], request_id: str) -> httpx.Response:
    return httpx.Response(
        status,
        json=body,
        headers={
            "x-request-id": request_id,
            "x-engine_vendor-processing-ms": "1200",
            "x-engine_vendor-version": "2.1.0",
        },
    )


def completed(notes: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "id": "job-c1",
        "status": "completed",
        "output": [
            {
                "type": "message",
                "role": "assistant",
                "content": [
                    {"type": "output_text", "text": ANSWER, "annotations": notes}
                ],
            }
        ],
    }


@pytest.fixture
def chat_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "clinician_chat_enabled", True)


async def chat_case(
    db: AsyncSession,
    no: int = 41,
    state: str = agent_service.KEPT,
    owner: LocalAccount | None = None,
) -> tuple[Case, list[int]]:
    """문서 둘(둘째는 파트 둘)이 요약에 포함되고 엔진 사본을 남긴 합성 접수 건"""
    owner = owner or (await team(db))["kim"]
    done = ReadingStatus.DONE
    case = await new_case(db, owner, no, readings=(done, done))
    await read_as(db, case, ["FULL", "FULL"])
    docs = [no * 100 + 1, no * 100 + 2]
    readings = {
        r.document_id: r.id
        for r in await db.scalars(
            select(DocumentReading).where(DocumentReading.document_id.in_(docs))
        )
    }
    now = datetime.now(UTC)
    for document_id, file_id, first in (
        (docs[0], f"file-{no}a", 1),
        (docs[1], f"file-{no}b1", 1),
        (docs[1], f"file-{no}b2", 51),
    ):
        db.add(
            EngineCopy(
                document_id=document_id,
                reading_id=readings[document_id],
                file_id=file_id,
                job_ids=["job-sum"],
                state=state,
                purged_response_ids=[],
                created_at=now,
                tried_at=now,
                attempts=1,
                first_page=first,
            )
        )
    await db.commit()
    return case, docs


async def test_chat_answers_with_citations_and_keeps_the_headers(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch, chat_on: None
) -> None:
    """질문 호출 성공: 대화를 만들고 source=chat 작업으로 묻는다. 답변 원문, 인용(문서,
    문서 쪽, 좌표, 삽입 위치), 대화 번호, 응답 머리글을 돌려주고 머리글 요약을 대화
    기록에 남긴다. 범위 밖 파일 인용은 버린다. 질문 작업 번호는 쓴 사본 기록에 더해
    03.08 이 이 접수 건 작업으로 안다"""
    case, docs = await chat_case(db_session)
    engine = serve(
        monkeypatch,
        Engine(
            {
                ("POST", "/v2/conversations"): [
                    headed(200, {"id": "conv-1"}, "req-conv")
                ],
                ("POST", "/v2/responses"): [
                    headed(200, {"id": "job-c1", "status": "queued"}, "req-ask")
                ],
                ("GET", "/v2/responses/job-c1"): [
                    headed(
                        200,
                        completed(
                            [
                                {
                                    "type": "file_citation",
                                    "file_id": "file-41b2",
                                    "page": 3,
                                    "coordinates": SQUARE,
                                    "index": 12,
                                },
                                {
                                    "type": "file_citation",
                                    "file_id": "file-99",
                                    "page": 1,
                                },
                            ]
                        ),
                        "req-poll",
                    )
                ],
            }
        ),
    )

    answer = await engine_chat.ask(db_session, case.id, docs, QUESTION, SYSTEM)

    assert engine.calls() == [
        "POST /v2/conversations",
        "POST /v2/responses",
        "GET /v2/responses/job-c1",
    ]
    assert answer.text == ANSWER
    assert answer.conversation_id == "conv-1" and answer.job_id == "job-c1"
    assert [c.view() for c in answer.citations] == [
        {"documentId": docs[1], "page": 53, "polygons": [SQUARE], "index": 12}
    ]
    assert answer.dropped == 1
    assert answer.trace == {
        "requestId": "req-poll",
        "processingMs": 3600,
        "version": "2.1.0",
    }
    assert [c["requestId"] for c in answer.calls] == ["req-conv", "req-ask", "req-poll"]

    # 엔진에 보낸 값: 파일 번호, 질문, 시스템 메시지, source=chat. 대화 기억은 끈다
    asked = engine.body("POST", "/v2/responses")
    assert asked["metadata"] == {"source": "chat"}
    assert asked["conversation"] == "conv-1" and asked["model"] == "agt_test"
    system, user = asked["input"]
    assert system == {
        "role": "system",
        "content": [{"type": "input_text", "text": SYSTEM}],
    }
    assert [c.get("file_id") for c in user["content"][:-1]] == [
        "file-41a",
        "file-41b1",
        "file-41b2",
    ]
    assert user["content"][-1] == {"type": "input_text", "text": QUESTION}
    for request in engine.seen:
        if request.method == "POST":
            assert request.headers[agent_service.MEMORY_HEADER] == "false"
        sent = request.content.decode("utf-8") + str(request.url)
        assert PATIENT_NAME not in sent and FILE_NAME not in sent

    # 대화 기록: 엔진 번호와 머리글 요약만. 질문 · 답변은 남기지 않는다
    row = await db_session.scalar(select(EngineConversation))
    assert row is not None
    assert (row.case_id, row.conversation_id, row.state, row.job_ids) == (
        case.id,
        "conv-1",
        "open",
        ["job-c1"],
    )
    assert row.trace == answer.trace
    assert QUESTION not in str(row.__dict__) and ANSWER not in str(row.__dict__)
    copies = {
        r.file_id: r.job_ids for r in await db_session.scalars(select(EngineCopy))
    }
    assert copies == dict.fromkeys(
        ["file-41a", "file-41b1", "file-41b2"], ["job-sum", "job-c1"]
    )

    # 같은 대화로 이어 묻는다. 새 대화를 만들지 않는다
    engine.seen.clear()
    await engine_chat.ask(
        db_session, case.id, docs[:1], QUESTION, SYSTEM, conversation_id="conv-1"
    )
    assert engine.calls() == ["POST /v2/responses", "GET /v2/responses/job-c1"]


async def test_chat_refuses_files_of_another_case(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch, chat_on: None
) -> None:
    """다른 접수 건 문서가 범위에 있거나, 한 문서가 두 접수 건에 걸려 있거나, 다른
    접수 건 대화로 이어 물으면 엔진을 부르지 않는다(ENGINE_MIXED_CASE)"""
    kim = (await team(db_session))["kim"]
    case, docs = await chat_case(db_session, 41, owner=kim)
    await db_session.refresh(kim)
    other, other_docs = await chat_case(db_session, 42, owner=kim)
    engine = serve(monkeypatch, Engine({}))

    with pytest.raises(engine_chat.ChatError) as raised:
        await engine_chat.ask(
            db_session, case.id, [docs[0], other_docs[0]], QUESTION, SYSTEM
        )
    assert raised.value.code == engine_chat.MIXED
    assert raised.value.documents == [other_docs[0]]

    db_session.add(
        CaseDocument(
            public_id="d_shared",
            case_id=other.id,
            upload_key="shared",
            position=9,
            document_id=docs[1],
            source_filename=FILE_NAME,
            page_count=1,
            received_at=datetime.now(UTC),
        )
    )
    db_session.add(
        EngineConversation(
            case_id=other.id,
            conversation_id="conv-other",
            state="open",
            job_ids=[],
            created_at=datetime.now(UTC),
            used_at=datetime.now(UTC),
        )
    )
    await db_session.commit()
    with pytest.raises(engine_chat.ChatError) as raised:
        await engine_chat.ask(db_session, case.id, docs, QUESTION, SYSTEM)
    assert raised.value.code == engine_chat.MIXED
    assert raised.value.documents == [docs[1]]
    with pytest.raises(engine_chat.ChatError) as raised:
        await engine_chat.ask(
            db_session,
            case.id,
            docs[:1],
            QUESTION,
            SYSTEM,
            conversation_id="conv-other",
        )
    assert raised.value.code == engine_chat.MIXED
    assert engine.seen == []


async def test_chat_needs_the_kept_engine_copy(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """엔진 사본이 정리됐거나(03.08 · 처리 직후 정리) 질문을 끈 설치였다가 켠 경우는
    ENGINE_COPY_MISSING 이고 엔진을 부르지 않는다. 질문 기능을 끈 설치는
    CHAT_DISABLED"""
    case, docs = await chat_case(db_session, 41, state=agent_service.DELETED)
    engine = serve(monkeypatch, Engine({}))

    with pytest.raises(engine_chat.ChatError) as raised:
        await engine_chat.ask(db_session, case.id, docs, QUESTION, SYSTEM)
    assert raised.value.code == engine_chat.CHAT_OFF

    monkeypatch.setattr(settings, "clinician_chat_enabled", True)
    with pytest.raises(engine_chat.ChatError) as raised:
        await engine_chat.ask(db_session, case.id, docs, QUESTION, SYSTEM)
    assert raised.value.code == engine_chat.COPY_MISSING
    assert raised.value.documents == docs

    # 사본 기록이 아예 없는 문서(질문을 끈 설치에서 읽은 문서)
    for row in await db_session.scalars(select(EngineCopy)):
        await db_session.delete(row)
    await db_session.commit()
    with pytest.raises(engine_chat.ChatError) as raised:
        await engine_chat.ask(db_session, case.id, docs[:1], QUESTION, SYSTEM)
    assert raised.value.code == engine_chat.COPY_MISSING
    assert engine.seen == []


@pytest.mark.parametrize(
    ("answer", "product", "category"),
    [
        (
            {
                "id": "job-c1",
                "status": "failed",
                "error": {"code": "context_length_exceeded", "step": "chat"},
            },
            "CONTENT_TOO_LONG",
            engine_errors.TOO_LONG,
        ),
        (
            {
                "id": "job-c1",
                "status": "failed",
                "error": {"code": "model_server_error", "step": "chat"},
            },
            "ENGINE_UNAVAILABLE",
            engine_errors.SYSTEM,
        ),
        (
            {"id": "job-c1", "status": "failed", "error": {"code": "not_in_table"}},
            "UNKNOWN",
            engine_errors.CHECK,
        ),
    ],
)
async def test_chat_job_failures_follow_the_engine_error_table(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    chat_on: None,
    answer: dict[str, Any],
    product: str,
    category: str,
) -> None:
    """작업 계층 오류 code 는 엔진 오류 대응표로 판정한다. 대화 기록에는 code 와 머리글
    요약만 남는다"""
    case, docs = await chat_case(db_session)
    serve(
        monkeypatch,
        Engine(
            {
                ("POST", "/v2/conversations"): [
                    httpx.Response(200, json={"id": "conv-1"})
                ],
                ("POST", "/v2/responses"): [
                    httpx.Response(200, json={"id": "job-c1", "status": "queued"})
                ],
                ("GET", "/v2/responses/job-c1"): [headed(200, answer, "req-failed")],
            }
        ),
    )
    with pytest.raises(engine_chat.ChatError) as raised:
        await engine_chat.ask(db_session, case.id, docs, QUESTION, SYSTEM)
    error = raised.value
    assert error.code == engine_chat.ENGINE_FAILED
    assert error.verdict is not None
    assert (error.verdict.product, error.verdict.category) == (product, category)
    assert error.conversation_id == "conv-1"
    assert error.trace is not None and error.trace["requestId"] == "req-failed"
    row = await db_session.scalar(select(EngineConversation))
    assert row is not None and row.code == answer["error"]["code"]
    assert row.job_ids == ["job-c1"]


async def test_chat_gateway_errors_follow_the_engine_error_table(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch, chat_on: None
) -> None:
    """게이트웨이 계층(HTTP 4xx · 5xx 본문의 error.code)도 같은 대응표다. 대화를
    만들지 못하면 대화 기록이 없다"""
    case, docs = await chat_case(db_session)
    serve(
        monkeypatch,
        Engine(
            {
                ("POST", "/v2/conversations"): [
                    httpx.Response(
                        401, json={"error": {"code": "invalid_license", "type": "x"}}
                    )
                ]
            }
        ),
    )
    with pytest.raises(engine_chat.ChatError) as raised:
        await engine_chat.ask(db_session, case.id, docs, QUESTION, SYSTEM)
    verdict = raised.value.verdict
    assert verdict is not None
    assert (verdict.product, verdict.layer, verdict.code) == (
        "LICENSE_ERROR",
        engine_errors.GATEWAY,
        "invalid_license",
    )
    assert verdict.recheck_license is True
    assert await db_session.scalar(select(EngineConversation)) is None


async def test_withdrawn_question_is_not_sent(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch, chat_on: None
) -> None:
    """wanted: 순서를 기다리는 사이 중단한 질문은 엔진을 한 번도 부르지 않는다"""
    case, docs = await chat_case(db_session)
    engine = serve(monkeypatch, Engine({}))

    async def wanted() -> bool:
        return False

    with pytest.raises(engine_chat.ChatError) as raised:
        await engine_chat.ask(
            db_session, case.id, docs, QUESTION, SYSTEM, wanted=wanted
        )
    assert raised.value.code == engine_chat.WITHDRAWN
    assert engine.calls() == []
    assert await db_session.scalar(select(EngineConversation)) is None


async def test_chat_reports_the_job_id_before_the_answer(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch, chat_on: None
) -> None:
    """on_job: 엔진이 질문 작업을 받으면 답을 기다리기 전에 작업 번호로 부른다(의료진
    [답변 중단]이 취소에 쓴다). 콜백이 실패해도 질문은 끝까지 간다(12-16 의료진 요청)"""
    case, docs = await chat_case(db_session)
    engine = serve(
        monkeypatch,
        Engine(
            {
                ("POST", "/v2/conversations"): [
                    headed(200, {"id": "conv-1"}, "req-conv")
                ],
                ("POST", "/v2/responses"): [
                    headed(200, {"id": "job-c1", "status": "queued"}, "req-ask")
                ],
                ("GET", "/v2/responses/job-c1"): [
                    headed(200, completed([]), "req-poll")
                ],
            }
        ),
    )
    heard: list[tuple[str, list[str], list[str]]] = []

    async def on_job(job_id: str) -> None:
        row = await db_session.scalar(select(EngineConversation))
        assert row is not None
        heard.append((job_id, engine.calls(), list(row.job_ids)))

    answer = await engine_chat.ask(
        db_session, case.id, docs, QUESTION, SYSTEM, on_job=on_job
    )
    # 작업 번호를 기록에 남긴 뒤, 답을 읽기 전에 불렀다
    assert heard == [
        ("job-c1", ["POST /v2/conversations", "POST /v2/responses"], ["job-c1"])
    ]
    assert answer.job_id == "job-c1"

    async def broken(job_id: str) -> None:
        raise RuntimeError("콜백 실패")

    again = await engine_chat.ask(
        db_session,
        case.id,
        docs,
        QUESTION,
        SYSTEM,
        conversation_id="conv-1",
        on_job=broken,
    )
    assert again.text == ANSWER and again.job_id == "job-c1"
