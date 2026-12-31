"""ADM 04.04 처리 대기와 대기열 운영

대기와 지연을 실패와 나눠 보인다(TEST-ADM-QUEUE-01). v1.0 은 조회만 하고 대기열 조치는
두지 않는다. 대기열은 07.07 운영 작업(새 접수 제한 MAINTENANCE)이 멈추고 끝나면 대기
순서대로 다시 보낸다(`intake_limit.start` · `end`). 작업 번호, 단계, 상태, 시각만 내려
주고 환자 정보, 파일명, 질문 원문은 없다.
"""

from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from sqlalchemy import select

from app.config import settings
from app.dependencies.console import ConsoleActor, require_roles
from app.models.console import ProcessingJob
from app.models.mediup import Case, DocumentReading, ReadingStatus
from app.models.reading_queue import ReadingQueue
from app.routers.console_accounts import DB, record, reply
from app.services import audit_log, clock, engine_chat, solution_status, worker
from app.services.console import intake_limit, policy, roles
from app.services.console import jobs as store

router = APIRouter(prefix="/api/v1/console/queue", tags=["console-queue"])
Viewer = Annotated[ConsoleActor, Depends(require_roles(roles.OPERATOR, roles.SYSTEM))]
QUESTION = "QUESTION"
DELAYED = "DELAYED"
WAITING = "WAITING"
UNKNOWN = "UNKNOWN"


def delay_seconds(kind: str) -> int:
    """③ 지연 기준(설치 값). 요약(문서 처리)과 질문을 따로 잰다"""
    if kind == QUESTION:
        return settings.mediup_console_queue_delay_chat_seconds
    return settings.mediup_console_queue_delay_summary_seconds


def since(at: datetime | None, now: datetime) -> int | None:
    if at is None:
        return None
    return max(0, int((now - at.replace(tzinfo=at.tzinfo or UTC)).total_seconds()))


def judged(wait: int | None, kind: str = "INTAKE") -> str:
    return DELAYED if wait is not None and wait > delay_seconds(kind) else WAITING


async def document_rows(db: DB, tenant: str, now: datetime) -> list[dict[str, Any]]:
    """접수 건마다 마지막 작업 중 대기, 처리 중, 다시 처리 중인 것"""
    await store.sync(db, tenant)
    pairs = list(
        (
            await db.execute(
                select(ProcessingJob, Case)
                .join(Case, Case.id == ProcessingJob.case_id)
                .where(ProcessingJob.tenant == tenant, store.scope(tenant))
                .order_by(ProcessingJob.seq)
            )
        ).tuples()
    )
    latest = await store.latest_seqs(db, list({c.id for _, c in pairs}))
    rows: list[dict[str, Any]] = []
    for job, case in pairs:
        if job.seq != latest.get(case.id):
            continue
        row = await store.evaluate(db, job, case, latest[case.id])
        if row.status not in store.WAITING:
            continue
        wait = since(job.created_at, now)
        rows.append(
            {
                "jobRef": store.label(job.seq),
                "kind": job.kind,
                "stage": row.stage,
                "status": judged(wait),
                "at": store.iso(job.created_at),
                "waitSec": wait,
            }
        )
    rows.sort(key=lambda r: -(r["waitSec"] or 0))
    return rows


async def question_row(now: datetime) -> dict[str, Any] | None:
    """질문 응답 대기(⑦). 엔진 작업 중 source=chat 이 아직 끝나지 않은 것을 센다
    (2차 회신 U-04, 묶음 6 회신 Q-139 ~ Q-142). 질문 원문은 엔진에서도 읽지 않고
    건수와 가장 오래된 작업 시각만. 엔진에서 세지 못하면 상태 UNKNOWN 으로 0 을
    그리지 않는다. 그때 건수 · 시각 · 대기 시간은 None 이고 지연으로 보지 않는다
    (Q-296)"""
    found = await engine_chat.waiting()
    if found is None:
        return {
            "jobRef": None,
            "kind": QUESTION,
            "stage": QUESTION,
            "status": UNKNOWN,
            "at": None,
            "waitSec": None,
            "count": None,
        }
    if not found.count:
        return None
    wait = since(found.oldest, now)
    return {
        "jobRef": None,
        "kind": QUESTION,
        "stage": QUESTION,
        "status": judged(wait, QUESTION),
        "at": store.iso(found.oldest) if found.oldest else None,
        "waitSec": wait,
        "count": found.count,
    }


async def throughput(db: DB, now: datetime) -> dict[str, Any]:
    """④ 최근 1시간에 끝난 문서 읽기 수와 평균 처리 시간. 적으면 '수집 중'"""
    edge = now - timedelta(hours=1)
    rows = list(
        (
            await db.execute(
                select(DocumentReading.submitted_at, DocumentReading.finished_at).where(
                    DocumentReading.status == ReadingStatus.DONE,
                    DocumentReading.finished_at >= edge,
                )
            )
        ).tuples()
    )
    spans = [
        (
            done.replace(tzinfo=done.tzinfo or UTC)
            - sent.replace(tzinfo=sent.tzinfo or UTC)
        ).total_seconds()
        for sent, done in rows
        if sent is not None and done is not None
    ]
    minimum = settings.mediup_console_queue_throughput_min
    collecting = len(rows) < minimum
    return {
        "completedLastHour": len(rows),
        "averageSec": None
        if collecting or not spans
        else round(sum(spans) / len(spans)),
        "collecting": collecting,
        "minimum": minimum,
    }


def collection(paused: bool) -> str | None:
    """대기열 중단 · 상태 수집 지연. 모르면 그리지 않는다"""
    if paused:
        return "PAUSED"
    age = worker.beat_age_seconds()
    if age is not None and age > solution_status.WORKER_STALE_SECONDS:
        return "STALE"
    return None


@router.get("")
async def queue_view(actor: Viewer, db: DB) -> JSONResponse:
    """API-ADM-QUEUE-01 GET. 조회만 한다(v1.0 은 대기열 조치 없음)"""
    now = clock.now()
    docs = await document_rows(db, actor.tenant, now)
    qa = await policy.qa_allowed(db)
    question = await question_row(now) if qa else None
    items = docs + ([question] if question else [])
    gate = await db.get(ReadingQueue, 1)
    paused = bool(gate and gate.paused)
    limit = await intake_limit.status(db, actor.tenant)
    maintenance = limit.reason == intake_limit.MAINTENANCE
    timed = [r for r in items if r["waitSec"] is not None]
    oldest = max(timed, key=lambda r: r["waitSec"]) if timed else None
    if question and question["status"] == UNKNOWN:
        # 질문이 얼마나 기다렸는지 모르면 가장 오래 기다린 시간도 모른다(Figma 04.04 ⑦)
        oldest = None
    delayed = any(r["status"] == DELAYED for r in items)
    record(db, actor, "queue", "ADMIN_QUEUE_VIEW", audit_log.READ, count=len(docs))
    await db.commit()
    return reply(
        {
            "waitingCount": len(docs),
            # 엔진에서 세지 못하면 None(화면은 0 을 그리지 않는다)
            "questionCount": question["count"] if question else 0,
            "qaEnabled": qa,
            # 엔진에 질문 작업 수를 물은 시각(Q-301). 질문 기능이 없으면 None
            "chatCheckedAt": store.iso(now) if qa else None,
            "oldestAt": oldest["at"] if oldest else None,
            "oldestWaitSec": oldest["waitSec"] if oldest else None,
            "delayThreshold": {
                "summarySec": delay_seconds("INTAKE"),
                "chatSec": delay_seconds(QUESTION),
            },
            "delayed": delayed,
            "maintenance": maintenance,
            "throughput": await throughput(db, now),
            # 정상 대기(None) · 대기열 중단(PAUSED) · 상태 수집 지연(STALE)
            "state": collection(paused or maintenance),
            "items": items,
        }
    )
