"""장애 분석 자료 (ADM 08.02)

장애 참조번호 하나에 대해 지원에 필요한 최소 운영 정보만 모은다. 버전과 구성 요소 상태,
오류 코드 · 시각 · 요청 참조번호 · 단계 이력과 엔진 응답 머리글(엔진 요청 ID, 처리 시간,
엔진 버전, Q-236)이 전부이고 환자 정보, 파일명, 문서 내용은 처음부터 넣지 않는다.
생성 뒤 한 번 더 검사해 환자 정보로 보이는 값이 있으면 자료를 버린다(반출 단계 검사는
보조 수단, TEST-ADM-SUP-01).
"""

import hashlib
import json
import re
from collections.abc import Iterator
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.console import ErrorRecord, Incident, ProcessingJob, SupportBundle
from app.models.mediup import CaseDocument, DocumentReading
from app.services import clock
from app.services.console import health
from app.services.console import incidents as incident_store
from app.services.console import jobs as job_store

VERSIONS, ERRORS = "VERSIONS", "ERRORS"
INCLUDES = (VERSIONS, ERRORS)
# 구성 확인 → 생성 중 → 검사 중 → 반출 대기(승인 필요)
# → 반출 완료 / 검사 실패 / 반출 거절.
# 생성과 검사는 요청 하나 안에서 끝나므로 저장하는 상태는 아래 넷이다
AWAITING, EXPORTED, CHECK_FAILED, REJECTED = (
    "AWAITING",
    "EXPORTED",
    "CHECK_FAILED",
    "REJECTED",
)
FORMAT = "mediup-support-bundle/1"
REF = re.compile(r"^SB-(\d{1,9})$")
MAX_ERRORS = 200
# 번호 · 시각 칸은 숫자가 길어도 식별자다. 형식만 맞으면 숫자 검사를 건너뛴다
ID_FORMATS: dict[str, re.Pattern[str]] = {
    "incidentRef": incident_store.REF,
    "errorRef": re.compile(r"^ERR-[0-9A-F]{8}$"),
    "groupRef": re.compile(r"^ERR-[0-9A-F]{8}$"),
    "job": job_store.JOB_REF,
    "requestId": re.compile(r"^[0-9a-f-]{36}$"),
    # 엔진이 돌려준 값. 숫자만으로 된 값은 식별자로 보지 않고 검사에 건다
    "engineRequestId": re.compile(r"^(?=.*[A-Za-z-])[A-Za-z0-9._:-]{1,128}$"),
    "engineVersion": re.compile(r"^(?=.*[A-Za-z.])[A-Za-z0-9._+-]{1,64}$"),
}
# 작업 하나에 싣는 문서 읽기 수 상한
MAX_READINGS = 20
TIME_KEYS = {"at", "observedAt", "createdAt", "finishedAt", "generatedAt"}
TIME = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?([+-]\d{2}:\d{2}|Z)?$")
FILE_NAME = re.compile(
    r"\.(pdf|jpe?g|png|gif|bmp|tiff?|hwpx?|docx?|xlsx?|pptx?|dcm|txt|csv)\b",
    re.IGNORECASE,
)
RRN = re.compile(r"\d{6}-?[1-8]\d{6}")


def label(seq: int) -> str:
    return f"SB-{seq:03d}"


def parse(ref: str) -> int | None:
    found = REF.match(ref.strip().upper())
    return int(found.group(1)) if found else None


async def find(db: AsyncSession, tenant: str, ref: str) -> SupportBundle | None:
    seq = parse(ref)
    if seq is None:
        return None
    found: SupportBundle | None = await db.scalar(
        select(SupportBundle).where(
            SupportBundle.tenant == tenant, SupportBundle.seq == seq
        )
    )
    return found


async def versions(db: AsyncSession, tenant: str) -> dict[str, Any]:
    """⑤ 시스템 버전과 구성 요소 상태. 상태 값과 오류 코드만(수치 · 문구 없음)"""
    parts = await health.collect(db, tenant, None)
    return {
        "app": settings.version,
        "components": [
            {
                "id": p.id,
                "status": p.status,
                "version": p.version,
                "errorCode": p.error_code,
                "observedAt": health.iso(p.observed_at),
            }
            for p in parts
        ],
    }


async def errors(db: AsyncSession, tenant: str, incident: Incident) -> list[Any]:
    """⑥ 오류 코드, 시각, 요청 참조번호와 단계 이력. 장애에 연결한 문의번호만"""
    ref = incident_store.label(incident.seq)
    linked = list(incident.error_refs or [])
    rows = list(
        await db.scalars(
            select(ErrorRecord)
            .where(
                ErrorRecord.tenant == tenant,
                or_(
                    ErrorRecord.incident_ref == ref,
                    ErrorRecord.error_ref.in_(linked or [""]),
                ),
            )
            .order_by(ErrorRecord.at)
            .limit(MAX_ERRORS)
        )
    )
    seqs = {r.job_seq for r in rows if r.job_seq is not None}
    found: list[ProcessingJob] = (
        list(
            await db.scalars(
                select(ProcessingJob).where(
                    ProcessingJob.tenant == tenant, ProcessingJob.seq.in_(seqs)
                )
            )
        )
        if seqs
        else []
    )
    engine = {j.seq: await engine_calls(db, j.case_id) for j in found}
    steps = {
        j.seq: {
            "job": job_store.label(j.seq),
            "kind": j.kind,
            "state": j.state,
            "stage": j.result_stage,
            "status": j.result_status,
            "requestId": j.request_id,
            "createdAt": health.iso(j.created_at),
            "finishedAt": health.iso(j.finished_at),
            "engine": engine[j.seq],
        }
        for j in found
    }
    return [
        {
            "errorRef": r.error_ref,
            "groupRef": r.group_ref,
            "kind": r.kind,
            "code": r.code,
            "screenId": r.screen_id,
            "at": health.iso(r.at),
            "steps": steps.get(r.job_seq) if r.job_seq is not None else None,
        }
        for r in rows
    ]


async def engine_calls(db: AsyncSession, case_id: int) -> list[dict[str, Any]]:
    """③ 접수 건 문서 읽기의 엔진 응답 머리글(04.02 ④ 와 같은 원본, Q-236).
    머리글을 남기기 전의 읽기는 넣지 않는다"""
    rows = await db.scalars(
        select(DocumentReading)
        .join(CaseDocument, CaseDocument.document_id == DocumentReading.document_id)
        .where(
            CaseDocument.case_id == case_id, DocumentReading.engine_calls.is_not(None)
        )
        .order_by(DocumentReading.id)
        .limit(MAX_READINGS)
    )
    return [
        {
            "status": r.status,
            "engineRequestId": r.engine_request_id,
            "processingMs": r.engine_processing_ms,
            "engineVersion": r.engine_version,
            "calls": [
                {
                    "step": c.get("step"),
                    "status": c.get("status"),
                    "engineRequestId": c.get("requestId"),
                    "processingMs": c.get("processingMs"),
                    "engineVersion": c.get("version"),
                }
                for c in r.engine_calls or []
            ],
        }
        for r in rows
    ]


async def gather(
    db: AsyncSession,
    tenant: str,
    incident: Incident,
    include: list[str],
    approval_ref: str,
) -> dict[str, Any]:
    content: dict[str, Any] = {
        "format": FORMAT,
        "incidentRef": incident_store.label(incident.seq),
        "approvalRef": approval_ref,
        "generatedAt": clock.now().isoformat(timespec="seconds"),
        "include": list(include),
    }
    if VERSIONS in include:
        content["versions"] = await versions(db, tenant)
    if ERRORS in include:
        content["errors"] = await errors(db, tenant, incident)
    return content


def _walk(value: Any, path: str) -> Iterator[tuple[str, str, str]]:
    if isinstance(value, dict):
        for key, item in value.items():
            yield from _walk(item, f"{path}.{key}" if path else str(key))
    elif isinstance(value, list):
        for i, item in enumerate(value):
            yield from _walk(item, f"{path}[{i}]")
    elif isinstance(value, str):
        key = re.sub(r"\[\d+\]$", "", path.rsplit(".", 1)[-1])
        yield path, key, value


def scan(content: dict[str, Any]) -> list[str]:
    """생성 뒤 검사: 환자 정보로 보이는 값이 있는 칸의 위치. 값은 돌려주지 않는다.
    파일 이름, 주민등록번호 꼴, 등록번호처럼 긴 숫자(식별자 칸은 형식이 맞으면 제외)"""
    hits: list[str] = []
    for path, key, text in _walk(content, ""):
        if key == "approvalRef":
            # 병원 승인 번호는 사람이 적은 값이라 숫자는 보지 않는다
            if FILE_NAME.search(text) or RRN.search(text):
                hits.append(path)
            continue
        if FILE_NAME.search(text) or RRN.search(text):
            hits.append(path)
            continue
        pattern = ID_FORMATS.get(key)
        if pattern is not None and pattern.match(text):
            continue
        if key in TIME_KEYS and TIME.match(text):
            continue
        if incident_store.long_number(text):
            hits.append(path)
    return hits


def encode(content: dict[str, Any]) -> bytes:
    return json.dumps(content, ensure_ascii=False, sort_keys=True, indent=2).encode()


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def view(b: SupportBundle) -> dict[str, Any]:
    return {
        "bundleId": label(b.seq),
        "incidentRef": b.incident_ref,
        "include": list(b.include or []),
        "approvalRef": b.approval_ref,
        "state": b.state,
        "checkResult": {
            "passed": b.state != CHECK_FAILED,
            "hits": len(b.check_hits or []),
        },
        "digest": b.digest,
        "size": b.size,
        "requestedBy": b.requested_name,
        "requestedAt": incident_store.iso(b.created_at),
        "decidedBy": b.decided_name,
        "decidedAt": incident_store.iso(b.decided_at),
        "rejectReason": b.reject_reason,
        "downloads": b.downloads,
    }
