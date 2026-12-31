"""질문 기능의 엔진 호출(AI 엔진사 문서 기반 Chat, 12-15 PO 결정, 커밋 I)

의료진 질문 화면이 부르는 공용 함수(`ask`)다. 운영콘솔은 같은 기록으로 03.08 에서
대화를 지우고(`delete`) 04.04 에서 질문 대기를 센다(`waiting`).

- 범위: 그 접수 건의 요약에 포함된 문서가 엔진에 올라간 파일(50쪽 파트 포함)로만 묻는다.
  문서가 접수 건 문서가 아니거나 다른 접수 건에도 걸려 있으면 엔진을 부르지 않는다
  (ENGINE_MIXED_CASE). 요약에서 빠진 문서는 CHAT_DOCUMENT_EXCLUDED.
- 사본: 질문 기능을 켠 설치가 남긴 사본(engine_copies.state = kept)만 쓴다. 정리됐거나
  질문을 끈 설치였다가 켠 경우처럼 사본이 없으면 ENGINE_COPY_MISSING.
- 대화 번호는 만들자마자 engine_conversations 에 남기고, 질문 작업 번호는 그 대화와 쓴
  사본 기록(engine_copies.job_ids)에 더한다. 03.08 의 '다른 접수 건 작업 섞임' 확인이
  이 번호로 질문 작업을 이 접수 건 것으로 알고, 진행 중이면 요약과 같은 경로로 취소한다.
- 응답 머리글(x-request-id 등)은 요약과 같은 규칙(`agent_service.trace` · `summary`)으로
  대화 기록에 남긴다. 동시 작업 수와 429 · 사용량 소진은 요약과 같은 문(gate)을 쓴다.
- 엔진에 보내는 값은 파일 번호 · 질문 · 시스템 메시지 · source 뿐이고 파일명 · 환자
  정보는 없다. 질문 · 답변 · 시스템 메시지는 로그와 DB 에 남기지 않는다.
- 엔진 오류는 엔진 오류 대응표(`engine_errors`)로 판정해 `ChatError.verdict` 에 싣는다.

엔진 경로는 설치 값이다(`ENGINE_CHAT_*`, `ENGINE_JOBS_PATH`). 대화 만들기와 메시지
보내기의 경로와 응답 모양(인용)은 AI 엔진사 회신으로 확정되지 않았다(Q-295).
"""

import json
import logging
from collections import defaultdict
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.mediup import Case, CaseDocument, EngineConversation, EngineCopy
from app.services import clock, engine_errors
from app.services.agent_service import (
    CHAT_SOURCE,
    KEPT,
    RUNNING,
    AgentJobError,
    EngineQuotaExhausted,
    EngineThrottled,
    QuestionWithdrawn,
    agent_service,
    count_jobs,
    summary,
    trace,
)

logger = logging.getLogger(__name__)

# 앱이 정한 오류 코드(엔진 code 가 아님)
CHAT_OFF = "CHAT_DISABLED"  # 질문 기능을 끈 설치(CLINICIAN_CHAT_ENABLED)
SCOPE_EMPTY = "CHAT_SCOPE_EMPTY"  # 질문 범위 문서가 없음
QUESTION_EMPTY = "CHAT_QUESTION_EMPTY"
MIXED = "ENGINE_MIXED_CASE"  # 다른 접수 건 문서 · 대화가 섞임
EXCLUDED = "CHAT_DOCUMENT_EXCLUDED"  # 요약에 포함되지 않은 문서
COPY_MISSING = "ENGINE_COPY_MISSING"  # 엔진 사본이 없음
CASE_DELETING = "CASE_DELETION_PENDING"  # 삭제 요청이 진행 중인 접수 건
CONVERSATION_GONE = "ENGINE_CONVERSATION_GONE"  # 지웠거나 지우는 중인 대화
WITHDRAWN = "CHAT_WITHDRAWN"  # 보내기 전에 [답변 중단]으로 뺀 질문
ENGINE_FAILED = "ENGINE_CHAT_FAILED"  # 엔진 오류. 판정은 verdict

# 대화 상태
OPEN, DELETED, FAILED = "open", "deleted", "failed"


class ChatError(Exception):
    """질문을 내지 않았거나 엔진이 답하지 못했다. 메시지에 질문 · 답변은 없다"""

    def __init__(
        self,
        code: str,
        *,
        verdict: engine_errors.Verdict | None = None,
        documents: Iterable[int] = (),
        conversation_id: str | None = None,
        trace: dict[str, Any] | None = None,
        retry_in: float | None = None,
    ) -> None:
        super().__init__(code)
        self.code = code
        self.verdict = verdict
        # 문제가 된 문서 id(사본 없음 · 요약 제외 · 섞임)
        self.documents = sorted(set(documents))
        self.conversation_id = conversation_id
        self.trace = trace
        self.retry_in = retry_in


@dataclass(frozen=True)
class Part:
    """질문에 넣는 엔진 파일 하나(문서의 파트)"""

    file_id: str
    document_id: int
    first_page: int | None
    copy_id: int


@dataclass(frozen=True)
class Citation:
    """답변 인용 하나. page 는 문서 쪽(1부터), polygons 는 4점 폴리곤(0 ~ 1 정규화),
    index 는 답변 안 삽입 위치(0부터 세는 유니코드 코드포인트, 2차 회신 U-08 · U-10)"""

    document_id: int
    page: int | None
    polygons: list[list[dict[str, float]]]
    index: int | None

    def view(self) -> dict[str, Any]:
        return {
            "documentId": self.document_id,
            "page": self.page,
            "polygons": self.polygons,
            "index": self.index,
        }


@dataclass(frozen=True)
class Answer:
    """답변 원문, 인용, 대화 번호, 응답 머리글"""

    text: str
    citations: list[Citation]
    conversation_id: str
    job_id: str | None
    # 대표 값 {requestId, processingMs, version}
    trace: dict[str, Any]
    # 호출마다 {step, status, requestId, processingMs, version}
    calls: list[dict[str, Any]] = field(default_factory=list)
    # 범위 밖 파일을 가리켜 버린 인용 수
    dropped: int = 0


# ---------------------------------------------------------------- 범위


async def scope(
    db: AsyncSession, case: Case, document_ids: Iterable[int]
) -> list[Part]:
    """질문에 넣을 엔진 파일. 문서 순서, 문서 안은 쪽 순서. 엔진은 부르지 않는다"""
    from app.services.mediup import status

    wanted = sorted({int(d) for d in document_ids})
    if not wanted:
        raise ChatError(SCOPE_EMPTY)
    owners: dict[int, set[int]] = defaultdict(set)
    for document_id, case_id in (
        await db.execute(
            select(CaseDocument.document_id, CaseDocument.case_id).where(
                CaseDocument.document_id.in_(wanted)
            )
        )
    ).tuples():
        if document_id is not None:
            owners[document_id].add(case_id)
    mixed = [d for d in wanted if owners.get(d) != {case.id}]
    if mixed:
        raise ChatError(MIXED, documents=mixed)
    snap = await status.snapshot(db, case)
    readings = {
        m.slot.document_id: m.reading.id
        for m in snap.included
        if m.reading is not None and m.slot.document_id is not None
    }
    excluded = [d for d in wanted if d not in readings]
    if excluded:
        raise ChatError(EXCLUDED, documents=excluded)
    rows = list(
        await db.scalars(
            select(EngineCopy).where(
                EngineCopy.document_id.in_(wanted),
                EngineCopy.reading_id.in_(list(readings.values())),
                EngineCopy.state == KEPT,
            )
        )
    )
    found: dict[int, list[EngineCopy]] = defaultdict(list)
    for row in rows:
        if readings.get(row.document_id) == row.reading_id:
            found[row.document_id].append(row)
    missing = [d for d in wanted if not found.get(d)]
    if missing:
        raise ChatError(COPY_MISSING, documents=missing)
    parts: list[Part] = []
    for document_id in wanted:
        copies = sorted(found[document_id], key=lambda r: (r.first_page or 0, r.id))
        single = len(copies) == 1
        for row in copies:
            first = (
                row.first_page
                if row.first_page is not None
                else (1 if single else None)
            )
            parts.append(Part(row.file_id, document_id, first, row.id))
    return parts


# ---------------------------------------------------------------- 묻기


async def ask(
    db: AsyncSession,
    case_id: int,
    document_ids: Iterable[int],
    question: str,
    system: str,
    conversation_id: str | None = None,
    *,
    on_job: Callable[[str], Awaitable[None]] | None = None,
    wanted: Callable[[], Awaitable[bool]] | None = None,
) -> Answer:
    """질문 하나를 엔진에 묻는다(공용 함수). 커밋한다

    - case_id: 접수 건 id(cases.id)
    - document_ids: 질문 범위 문서 id(documents.id). 의료진 화면이 정한다
    - question: 질문 문장. system: 시스템 메시지(가드 문구 포함, 부르는 쪽이 정함)
    - conversation_id: 이어서 물을 대화. 없으면 새로 만든다. 다른 접수 건 대화면 MIXED
    - on_job: 엔진이 질문 작업을 받으면 그 작업 번호로 부른다(답을 기다리기 전, 작업
      번호를 기록에 남긴 뒤). 의료진 [답변 중단]이 `agent_service.cancel` 로 취소하는
      데 쓴다. 이 콜백이 실패해도 질문은 이어 가고 경고만 남긴다(12-16 의료진 요청)
    - wanted: 순서를 기다린 뒤 엔진에 보내기 직전에 묻는다. 거짓이면 보내지 않고
      WITHDRAWN(05.07 화면 E [답변 중단])
    """
    from app.services.mediup import cases as case_rows

    if not settings.clinician_chat_enabled:
        raise ChatError(CHAT_OFF)
    if not question.strip():
        raise ChatError(QUESTION_EMPTY)
    case = await db.get(Case, case_id)
    if case is None:
        raise ChatError(MIXED)
    if await case_rows.open_deletion_request(db, case_id):
        raise ChatError(CASE_DELETING)
    conversation: EngineConversation | None = None
    if conversation_id is not None:
        conversation = await db.scalar(
            select(EngineConversation).where(
                EngineConversation.conversation_id == conversation_id
            )
        )
        if conversation is None or conversation.case_id != case_id:
            raise ChatError(MIXED)
        if conversation.state != OPEN:
            raise ChatError(CONVERSATION_GONE, conversation_id=conversation_id)
    parts = await scope(db, case, document_ids)
    copies = {p.copy_id for p in parts}

    async def opened(new_id: str) -> None:
        nonlocal conversation
        now = clock.now()
        conversation = EngineConversation(
            case_id=case_id,
            conversation_id=new_id,
            state=OPEN,
            job_ids=[],
            created_at=now,
            used_at=now,
        )
        db.add(conversation)
        await db.commit()

    job_id: str | None = None

    async def started(new_job: str) -> None:
        nonlocal job_id
        job_id = new_job
        assert conversation is not None
        if new_job not in conversation.job_ids:
            conversation.job_ids = [*conversation.job_ids, new_job]
        conversation.used_at = clock.now()
        for row in await db.scalars(
            select(EngineCopy).where(EngineCopy.id.in_(copies))
        ):
            if new_job not in row.job_ids:
                row.job_ids = [*row.job_ids, new_job]
        await db.commit()
        if on_job is not None:
            try:
                await on_job(new_job)
            except Exception as error:  # noqa: BLE001 - 질문은 이어 간다
                logger.warning("질문 작업 번호 콜백 실패: %s", type(error).__name__)

    with trace() as calls:
        try:
            job = await agent_service.chat(
                conversation_id,
                [p.file_id for p in parts],
                question,
                system,
                opened,
                started,
                wanted,
            )
        except QuestionWithdrawn:
            raise ChatError(WITHDRAWN) from None
        except (
            AgentJobError,
            EngineThrottled,
            EngineQuotaExhausted,
            httpx.HTTPError,
        ) as error:
            note = summary(calls)
            if conversation is not None:
                conversation.trace = note
                conversation.code = _code_of(error)
                await db.commit()
            raise ChatError(
                ENGINE_FAILED,
                verdict=_verdict(error),
                conversation_id=conversation.conversation_id if conversation else None,
                trace=note,
                retry_in=error.retry_in if isinstance(error, EngineThrottled) else None,
            ) from None
    assert conversation is not None
    note = summary(calls)
    conversation.trace = note
    conversation.code = None
    conversation.used_at = clock.now()
    await db.commit()
    text, citations, dropped = read_answer(job, parts)
    return Answer(
        text=text,
        citations=citations,
        conversation_id=conversation.conversation_id,
        job_id=job_id,
        trace=note,
        calls=list(calls),
        dropped=dropped,
    )


def _code_of(error: Exception) -> str:
    if isinstance(error, AgentJobError):
        return error.code[:80]
    if isinstance(error, httpx.HTTPStatusError):
        code = engine_errors.gateway_code(error.response)
        return (code or str(error.response.status_code))[:80]
    if isinstance(error, EngineThrottled):
        return "429"
    if isinstance(error, EngineQuotaExhausted):
        return "quota_exhausted"
    return type(error).__name__


def _verdict(error: Exception) -> engine_errors.Verdict:
    """엔진 오류 대응표 판정. 429 · 사용량 소진은 문서 탓이 아닌 시스템 분류"""
    if isinstance(error, AgentJobError):
        return error.verdict()
    if isinstance(error, EngineThrottled):
        return engine_errors.gateway(429, "too_many_requests")
    if isinstance(error, EngineQuotaExhausted):
        return engine_errors.Verdict(
            engine_errors.PRODUCT[engine_errors.SYSTEM],
            engine_errors.SYSTEM,
            engine_errors.GATEWAY,
            "quota_exhausted",
            None,
            403,
        )
    return engine_errors.of_error(error)


# ---------------------------------------------------------------- 답변 읽기
# [검증 필요] 응답 모양은 AI 엔진사 회신으로 확정되지 않았다(Q-295). 작업 API 의
# output 마지막 메시지에서 output_text 의 text 와 annotations(없으면 additional_values
# 안의 annotations · citations)를 읽는다. 인용은 file_id · page · coordinates · index 를
# 본다. 범위 밖 파일을 가리키는 인용은 버린다.


def _loads(value: Any) -> Any:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return None
    return value


def _pieces(job: dict[str, Any]) -> list[dict[str, Any]]:
    """마지막 출력 항목의 output_text 조각"""
    for item in reversed(job.get("output") or []):
        if not isinstance(item, dict):
            continue
        found = [
            c
            for c in item.get("content") or []
            if isinstance(c, dict) and c.get("type") == "output_text"
        ]
        if found:
            return found
    return []


def _notes(piece: dict[str, Any]) -> list[dict[str, Any]]:
    notes = piece.get("annotations")
    if not isinstance(notes, list):
        extra = _loads(piece.get("additional_values"))
        notes = None
        if isinstance(extra, dict):
            notes = extra.get("annotations") or extra.get("citations")
    return [n for n in notes or [] if isinstance(n, dict)]


def _point(value: Any) -> dict[str, float] | None:
    if not isinstance(value, dict):
        return None
    x, y = value.get("x"), value.get("y")
    if not isinstance(x, (int, float)) or isinstance(x, bool):
        return None
    if not isinstance(y, (int, float)) or isinstance(y, bool):
        return None
    if not (0 <= x <= 1 and 0 <= y <= 1):
        return None
    return {"x": float(x), "y": float(y)}


def _polygons(value: Any) -> list[list[dict[str, float]]]:
    """4점 폴리곤 하나 또는 여러 개"""
    if not isinstance(value, list) or not value:
        return []
    shapes = value if all(isinstance(v, list) for v in value) else [value]
    out: list[list[dict[str, float]]] = []
    for shape in shapes:
        points = [_point(p) for p in shape]
        if len(points) == 4 and all(p is not None for p in points):
            out.append([p for p in points if p is not None])
    return out


def _int(value: Any) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return None


def read_answer(
    job: dict[str, Any], parts: list[Part]
) -> tuple[str, list[Citation], int]:
    """(답변 원문, 인용, 버린 인용 수)"""
    by_file = {p.file_id: p for p in parts}
    pieces = _pieces(job)
    texts: list[str] = []
    citations: list[Citation] = []
    dropped = 0
    offset = 0
    for piece in pieces:
        raw_text = piece.get("text")
        text = raw_text if isinstance(raw_text, str) else ""
        for note in _notes(piece):
            part = by_file.get(str(note.get("file_id") or ""))
            if part is None:
                dropped += 1
                continue
            raw = _int(note.get("page"))
            if raw is None:
                raw = _int(note.get("page_number"))
            page = None
            if raw is not None and raw >= 1 and part.first_page is not None:
                page = part.first_page + raw - 1
            index = _int(note.get("index"))
            if index is None:
                index = _int(note.get("end_index"))
            if index is not None and not 0 <= index <= len(text):
                index = None
            shapes = _polygons(note.get("coordinates") or note.get("polygons"))
            citations.append(
                Citation(
                    document_id=part.document_id,
                    page=page,
                    polygons=shapes,
                    index=None if index is None else offset + index,
                )
            )
        texts.append(text)
        offset += len(text)
    return "".join(texts), citations, dropped


# ---------------------------------------------------------------- 03.08 대화 삭제


async def open_ids(db: AsyncSession, case_id: int) -> list[str]:
    """지우지 않은 대화 번호(03.08 엔진 행이 대화를 먼저 지운다)"""
    rows = await db.scalars(
        select(EngineConversation.conversation_id)
        .where(
            EngineConversation.case_id == case_id,
            EngineConversation.state != DELETED,
        )
        .order_by(EngineConversation.id)
    )
    return list(rows)


async def delete(
    db: AsyncSession, conversation_ids: list[str]
) -> tuple[int, str | None]:
    """대화를 지운다. (이번에 지운 수, 첫 오류 코드). 이미 지운 대화는 건너뛴다.
    커밋은 부르는 쪽"""
    rows = list(
        await db.scalars(
            select(EngineConversation)
            .where(
                EngineConversation.conversation_id.in_(conversation_ids),
                EngineConversation.state != DELETED,
            )
            .order_by(EngineConversation.id)
        )
    )
    if not rows:
        return 0, None
    answers = dict(
        await agent_service.delete_conversations([r.conversation_id for r in rows])
    )
    now = clock.now()
    gone = 0
    first: str | None = None
    for row in rows:
        code = answers.get(row.conversation_id)
        if code is None:
            row.state, row.code, row.deleted_at = DELETED, None, now
            gone += 1
            continue
        row.state, row.code = FAILED, code[:80]
        first = first or code
    return gone, first


# ---------------------------------------------------------------- 04.04 질문 대기


@dataclass(frozen=True)
class Waiting:
    """엔진이 아직 끝내지 않은 질문 작업(source=chat)"""

    count: int
    oldest: datetime | None


async def waiting() -> Waiting | None:
    """질문 대기. 엔진에서 세지 못하면 None(0 으로 그리지 않는다)"""
    try:
        found = await agent_service.jobs(CHAT_SOURCE, RUNNING)
    except (httpx.HTTPError, EngineThrottled, EngineQuotaExhausted, ValueError):
        return None
    rows = [
        r
        for r in found.get("data") or []
        if isinstance(r, dict) and r.get("status") in RUNNING
    ]
    times = [
        float(r["created_at"])
        for r in rows
        if isinstance(r.get("created_at"), (int, float))
        and not isinstance(r.get("created_at"), bool)
    ]
    count = (
        count_jobs(found) if isinstance(found.get("total_count"), int) else len(rows)
    )
    oldest = datetime.fromtimestamp(min(times), UTC) if times else None
    return Waiting(count=count, oldest=oldest)
