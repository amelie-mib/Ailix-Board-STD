"""ADM 07.06 ⑳-1 엔진 사본 정리 확인(AI 엔진사 3차 회신 H-11, TEST-ADM-SETUP-02)

합성 문서로 완료 작업과 실패 작업을 하나씩 만든다. 처리 직후 정리(H-6)와 같은 함수를
쓴다: `agent_service.extract` 가 작업이 끝나면 파일을 `purge_derived=true` 로 지우고,
그 기록을 `engine_cleanup.store` 가 engine_copies 표에 남긴다. 정한 시간
(ENGINE_INDEX_SETTLE_SECONDS) 뒤 derived 를 다시 불러(`engine_cleanup.apply_recheck`)
모든 파일이 0건이거나 404 이고 삭제 응답에 지운 작업 번호(purged_response_ids)가 있으면
확인 완료다. 감사 ENGINE_STORE_DELETED 에는 작업 번호와 남은 수만 남긴다.

엔진 호출은 몇십 초가 걸려 요청 안에서 기다리지 않는다. [점검 실행]은 실행을 걸어 두고
(`run`), 다시 조회 시각이 지나면 [결과 확인](`finish`)이 결과를 적는다. 이 항목은
점검으로만 '확인 완료'가 된다(Q-292).
"""

import io
import logging
from datetime import datetime, timedelta
from typing import Any

from PIL import Image, ImageDraw
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.console import SetupChecklist
from app.services import clock, engine, engine_cleanup
from app.services.agent_service import (
    CHECKING,
    DELETED,
    JOB_TIMEOUT,
    AgentJobError,
    agent_service,
    purging,
)
from app.services.console import setup
from app.services.engine_errors import MISSING_RESULT
from app.services.mediup import forms

logger = logging.getLogger(__name__)

KEY = "engine_cleanup"
# engine_copies.document_id: 접수 문서가 아닌 설치 점검의 사본
DOCUMENT = 0
RUNNING, SETTLING, FINISHED = "RUNNING", "SETTLING", "FINISHED"
# 실행이 이 시간 넘게 RUNNING 이면 끊긴 것으로 본다(서버 재시작 등)
STALE = timedelta(minutes=15)
# 결과 코드. 파일명 · 값은 없다
COMPLETED_JOB_NOT_MADE = "COMPLETED_JOB_NOT_MADE"
FAILED_JOB_NOT_MADE = "FAILED_JOB_NOT_MADE"
NOT_PURGED = "NOT_PURGED"
RUN_INTERRUPTED = "RUN_INTERRUPTED"
# 실패 작업을 만드는 합성 입력: PDF 머리만 있고 몸이 깨진 파일 [검증 필요] Q-292
BROKEN_PDF = b"%PDF-1.7\n% MediUp setup check: synthetic broken file\n"


def synthetic_pdf() -> bytes:
    """환자 정보 없는 한 쪽짜리 합성 문서(A4, 150dpi 그림 한 장)"""
    page = Image.new("RGB", (1240, 1754), "white")
    ImageDraw.Draw(page).text(
        (120, 120), "MediUp setup check - synthetic document", fill="black"
    )
    out = io.BytesIO()
    page.save(out, "PDF", resolution=150.0)
    return out.getvalue()


def run_of(row: SetupChecklist) -> dict[str, Any]:
    return dict(setup.item_state(row, KEY).get("run") or {})


def view(row: SetupChecklist, now: datetime | None = None) -> dict[str, Any] | None:
    """07.06 ⑳-1 패널의 실행 상태. 실행한 적이 없으면 None"""
    found = run_of(row)
    if not found:
        return None
    now = now or clock.now()
    if found.get("state") == RUNNING and _stale(found, now):
        found = {**found, "state": FINISHED, "result": RUN_INTERRUPTED}
    settle_at = found.get("settleAt")
    settled = isinstance(settle_at, str) and _at(settle_at) <= now
    return {
        "state": found.get("state"),
        "startedAt": found.get("startedAt"),
        "settleAt": settle_at,
        "settled": settled,
        "result": found.get("result"),
        "jobIds": found.get("jobIds") or [],
        "purgedResponseIds": found.get("purgedResponseIds") or [],
        "recheckRemaining": found.get("recheckRemaining"),
        "finishedAt": found.get("finishedAt"),
    }


def _at(text: str) -> datetime:
    return clock.aware(datetime.fromisoformat(text))


def _stale(found: dict[str, Any], now: datetime) -> bool:
    started = found.get("startedAt")
    return not started or _at(started) + STALE < now


def running(row: SetupChecklist, now: datetime | None = None) -> bool:
    found = run_of(row)
    return found.get("state") == RUNNING and not _stale(found, now or clock.now())


def _put(row: SetupChecklist, item: dict[str, Any], by: str | None) -> None:
    items = dict(row.items or {})
    items[KEY] = item
    row.items = items
    row.version += 1
    row.updated_by = by
    row.updated_at = clock.now()


def mark_running(row: SetupChecklist, by: str) -> None:
    """[점검 실행]: 앞 결과를 지우고 확인 필요로 둔다"""
    _put(
        row,
        {
            "state": setup.CHECK,
            "run": {"state": RUNNING, "startedAt": clock.now().isoformat()},
        },
        by,
    )


def mark_interrupted(row: SetupChecklist, by: str) -> None:
    """실행 중 예외. 결과는 문제 있음, 사유는 끊긴 실행"""
    found = {**run_of(row), "state": FINISHED, "result": RUN_INTERRUPTED}
    _put(row, {"state": setup.PROBLEM, "run": found}, by)


def item_state(row: SetupChecklist) -> str:
    return str(setup.item_state(row, KEY)["state"])


async def _make(
    pdf: bytes, schema: dict[str, Any], *, fail: bool
) -> tuple[str | None, str | None]:
    """작업 하나를 만든다. (작업 번호, 만들지 못한 사유)"""
    try:
        found = await agent_service.extract(pdf, schema)
    except AgentJobError as error:
        made = error.job_id and error.code not in (JOB_TIMEOUT, MISSING_RESULT)
        if fail and made:
            return error.job_id, None
        return None, error.code
    except Exception as error:  # noqa: BLE001 - 사유 코드만 남긴다
        return None, type(error).__name__
    if fail:
        # 깨진 파일인데 엔진이 완료로 끝냈다. 실패 작업을 만들지 못했다
        return None, "COMPLETED"
    job = (found.get("engine") or {}).get("jobId")
    return (str(job) if job else None), None


async def run(db: AsyncSession, tenant: str, by: str) -> dict[str, Any]:
    """완료 작업과 실패 작업을 만들고 사본 정리 기록을 남긴다. 커밋한다"""
    schema = forms.current().extraction()
    # 질문 기능을 켠 설치도 합성 작업은 바로 지운다. 지우는 함수(`_purge`)는 03.08 과
    # 같다(H-6 예외)
    with engine.copies() as kept, purging():
        done, done_code = await _make(synthetic_pdf(), schema, fail=False)
        failed, failed_code = await _make(BROKEN_PDF, schema, fail=True)
    rows = engine_cleanup.store(db, DOCUMENT, None, kept)
    now = clock.now()
    for made in rows:
        # 감사는 [결과 확인]에서 SETUP_CHECK 로 쓴다. 처리 직후 정리 감사에 넣지 않는다
        made.audited_at = now
    result = None
    if done is None:
        result = f"{COMPLETED_JOB_NOT_MADE}:{done_code}"
    elif failed is None:
        result = f"{FAILED_JOB_NOT_MADE}:{failed_code}"
    found: dict[str, Any] = {
        "state": SETTLING if result is None else FINISHED,
        "startedAt": now.isoformat(),
        "jobIds": [j for j in (done, failed) if j],
        "fileIds": [r.file_id for r in rows],
        "purgedResponseIds": sorted({p for r in rows for p in r.purged_response_ids}),
        "settleAt": (now + engine_cleanup.settle()).isoformat(),
        "result": result,
    }
    row = await setup.sheet(db, tenant)
    if row not in db:
        db.add(row)
    _put(
        row,
        {"state": setup.CHECK if result is None else setup.PROBLEM, "run": found},
        by,
    )
    await db.commit()
    return found


async def finish(db: AsyncSession, row: SetupChecklist, by: str) -> dict[str, Any]:
    """다시 조회 시각 뒤 결과를 적는다. 남은 사본이 없고 지운 작업 번호가 있으면 확인
    완료, 아니면 문제 있음. 커밋은 부르는 쪽"""
    found = run_of(row)
    now = clock.now()
    copies = await engine_cleanup.by_files(db, list(found.get("fileIds") or []))
    check = [c for c in copies if c.state == CHECKING]
    if check:
        answers = await agent_service.recheck([c.file_id for c in check])
        for copy, answer in zip(check, answers, strict=True):
            engine_cleanup.apply_recheck(copy, answer, now)
    if any(c.state == CHECKING for c in copies):
        # 다시 조회하지 못했다. 결과를 적지 않는다
        return found
    remaining = sum(c.recheck_total or 0 for c in copies)
    ok = (
        len(copies) == len(found.get("fileIds") or [])
        and len(copies) >= 2
        and all(c.state == DELETED and c.purged_response_ids for c in copies)
    )
    result = None
    if not ok:
        left = next((c.code for c in copies if c.code), None)
        result = left or NOT_PURGED
    found.update(
        state=FINISHED,
        result=result,
        purgedResponseIds=sorted({p for c in copies for p in c.purged_response_ids}),
        recheckRemaining=remaining,
        finishedAt=now.isoformat(),
    )
    item = dict(setup.item_state(row, KEY))
    item.update(
        state=setup.DONE if ok else setup.PROBLEM,
        checkedOn=clock.today().isoformat() if ok else None,
        evidenceRef="ENGINE_STORE_DELETED" if ok else None,
        run=found,
    )
    _put(row, item, by)
    return found
