"""운영 작업: 업데이트와 복구 (ADM 07.02 · 07.03 · 07.04 · 07.07 · 07.08 · 07.09)

- 실행 전 검증: 07.02 복구 준비(RST-…), 07.03 패키지 검증(PKG-…). 통과한 마지막 검증만
  실행에 쓴다. 파일을 바꿔 다시 검증하면 앞 검증은 쓸 수 없다.
- 실행(07.07): 작업 번호(OPS-…)로 서버에 남고 브라우저를 닫아도 이어진다. 같은
  requestId 는 같은 작업이고, 끝나지 않은 작업이 있으면 새로 시작하지 않는다(중복 실행
  없음). 실행이 시작되면 새 접수 제한(MAINTENANCE)과 엔진 보내기 멈춤이 켜진다.
- 단계 결과는 현장 설치 도구가 보고한다(`python -m app.console_report ops`). 확인되지
  않은 진행률은 만들지 않는다. 보고가 끊기면 '상태 확인 필요'(UNKNOWN, 07.08)이고, 같은
  작업 번호로 실제 단계 보고가 다시 오면 그 단계부터 이어진다(TEST-OPS-02).
- 재개(07.09): 필수 점검이 모두 통과해야 한다. 실패나 확인 불가면 제한은 그대로다.
- 외부 통신을 하지 않는다. 외부망이 막혀도 작업은 멈추지 않는다(TEST-OPS-01).
"""

from datetime import datetime, timedelta
from typing import Any
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.console import OpsOperation, OpsValidation
from app.services import audit_log, clock
from app.services.console import intake_limit

UPDATE, RESTORE = "UPDATE", "RESTORE"
KINDS = (UPDATE, RESTORE)
RUNNING, SUCCEEDED, FAILED, UNKNOWN, CANCELLED, RESUMED = (
    "RUNNING",
    "SUCCEEDED",
    "FAILED",
    "UNKNOWN",
    "CANCELLED",
    "RESUMED",
)
# 끝나지 않아 새 작업을 막는 상태. 실패 · 확인 불가는 복구 작업으로 이어 받는다
OPEN_STATES = (RUNNING, SUCCEEDED, FAILED, UNKNOWN)
# 단계 상태
WAITING, ACTIVE, DONE, STOPPED = "WAITING", "RUNNING", "DONE", "FAILED"
PHASES = {
    UPDATE: ("PRECHECK", "PREPARE", "APPLY", "MIGRATE", "VERIFY", "RESUME"),
    RESTORE: ("PRECHECK", "PREPARE", "RESTORE", "REAPPLY", "VERIFY", "RESUME"),
}
# 이 단계에 들어가기 전까지만 취소할 수 있다(서버 판정)
POINT_OF_NO_RETURN = 2
# 장애 종류(07.08 '네트워크, 프로세스, 전원 장애를 단계별로 구분 기록')
FAILURE_KINDS = ("NETWORK", "PROCESS", "POWER", "CHECK")
# 07.09 점검. 설치 도구가 보고하는 것과 서버가 보는 것(SCHEMA · BACKUP)
CHECKS = {
    UPDATE: ("VERSIONS", "AUTH", "SOURCE_VIEW", "RESULT_VIEW", "SYNTHETIC", "PRESERVE"),
    RESTORE: (
        "VERSIONS",
        "AUTH",
        "SOURCE_VIEW",
        "RESULT_VIEW",
        "SYNTHETIC",
        "PRESERVE",
        "DELETION_RESTORE",
    ),
}
CHECK_RESULTS = ("PASSED", "FAILED")
AFFECTED = list(intake_limit.SCOPES[intake_limit.MAINTENANCE])
NOT_CANCELLABLE = "지금 단계에서는 취소할 수 없습니다. 창을 닫아도 작업은 계속됩니다."
ENTITY = "OpsOperation"
PREFIX = {UPDATE: "PKG", RESTORE: "RST"}


def label(seq: int) -> str:
    return f"OPS-{seq:03d}"


def parse(ref: str) -> int | None:
    text = ref.strip().upper()
    if not text.startswith("OPS-") or not text[4:].isdigit() or len(text) > 14:
        return None
    return int(text[4:])


def validation_label(kind: str, seq: int) -> str:
    return f"{PREFIX[kind]}-{seq:03d}"


def parse_validation(ref: str) -> tuple[str, int] | None:
    text = ref.strip().upper()
    for kind, prefix in PREFIX.items():
        head = prefix + "-"
        if text.startswith(head) and text[len(head) :].isdigit() and len(text) < 16:
            return kind, int(text[len(head) :])
    return None


# ---------------------------------------------------------------- 검증


async def add_validation(
    db: AsyncSession,
    tenant: str,
    kind: str,
    *,
    request_id: str,
    approval_ref: str,
    actor: tuple[str, str],
    checks: list[dict[str, Any]],
    detail: dict[str, Any],
    target_ref: str | None = None,
    file_name: str | None = None,
    size: int | None = None,
    sha256: str | None = None,
) -> OpsValidation:
    top = await db.scalar(
        select(func.max(OpsValidation.seq)).where(
            OpsValidation.tenant == tenant, OpsValidation.kind == kind
        )
    )
    row = OpsValidation(
        id=str(uuid4()),
        tenant=tenant,
        kind=kind,
        seq=int(top or 0) + 1,
        request_id=request_id,
        target_ref=target_ref,
        file_name=file_name,
        size=size,
        sha256=sha256,
        approval_ref=approval_ref,
        detail=detail,
        checks=checks,
        passed=all(c["result"] in ("PASSED", "NA") for c in checks),
        created_by=actor[1],
        created_name=actor[0],
        created_at=clock.now(),
    )
    db.add(row)
    await db.flush()
    return row


async def validation_by_request(
    db: AsyncSession, tenant: str, request_id: str
) -> OpsValidation | None:
    row: OpsValidation | None = await db.scalar(
        select(OpsValidation).where(
            OpsValidation.tenant == tenant, OpsValidation.request_id == request_id
        )
    )
    return row


async def validation(db: AsyncSession, tenant: str, ref: str) -> OpsValidation | None:
    found = parse_validation(ref)
    if found is None:
        return None
    kind, seq = found
    row: OpsValidation | None = await db.scalar(
        select(OpsValidation).where(
            OpsValidation.tenant == tenant,
            OpsValidation.kind == kind,
            OpsValidation.seq == seq,
        )
    )
    return row


async def latest_validation(
    db: AsyncSession, tenant: str, kind: str
) -> OpsValidation | None:
    row: OpsValidation | None = await db.scalar(
        select(OpsValidation)
        .where(OpsValidation.tenant == tenant, OpsValidation.kind == kind)
        .order_by(OpsValidation.seq.desc())
        .limit(1)
    )
    return row


def validation_view(row: OpsValidation) -> dict[str, Any]:
    return {
        "ref": validation_label(row.kind, row.seq),
        "kind": row.kind,
        "targetRef": row.target_ref,
        "fileName": row.file_name,
        "size": row.size,
        "sha256": row.sha256,
        "approvalRef": row.approval_ref,
        "checks": row.checks,
        "passed": row.passed,
        "detail": row.detail,
        "at": clock.aware(row.created_at).isoformat(),
        "by": row.created_name,
    }


# ---------------------------------------------------------------- 작업


async def by_ref(db: AsyncSession, tenant: str, ref: str) -> OpsOperation | None:
    seq = parse(ref)
    if seq is None:
        return None
    row: OpsOperation | None = await db.scalar(
        select(OpsOperation).where(
            OpsOperation.tenant == tenant, OpsOperation.seq == seq
        )
    )
    return row


async def open_operation(db: AsyncSession, tenant: str) -> OpsOperation | None:
    """끝나지 않은 작업(복구 작업으로 이어 받지 않은 실패 · 확인 불가 포함)"""
    rows = await db.scalars(
        select(OpsOperation)
        .where(OpsOperation.tenant == tenant, OpsOperation.state.in_(OPEN_STATES))
        .order_by(OpsOperation.seq.desc())
    )
    for row in rows:
        if row.state in (FAILED, UNKNOWN) and row.recovered_by:
            continue
        return row
    return None


def current_phase(op: OpsOperation) -> int:
    for i, phase in enumerate(op.phases):
        if phase["state"] != DONE:
            return i
    return len(op.phases) - 1


def cancellable(op: OpsOperation) -> bool:
    """서버 판정: 되돌릴 수 없는 단계(적용 · 복원)가 시작되기 전까지만"""
    if op.state not in (RUNNING, FAILED):
        return False
    return all(p["state"] == WAITING for p in op.phases[POINT_OF_NO_RETURN:])


def rollback(validation_detail: dict[str, Any]) -> bool:
    """DB 구조가 바뀐 버전은 롤백 가능으로 표시하지 않는다(TEST-ADM-UPD-02)"""
    return bool(validation_detail.get("rollback")) and not validation_detail.get(
        "schemaChange"
    )


def audit(
    db: AsyncSession,
    tenant: str,
    op: OpsOperation,
    event: str,
    actor: str,
    principal: str | None,
    **detail: object,
) -> None:
    audit_log.record(
        db,
        audit_log.UPDATE,
        op.id,
        actor=actor,
        entity=ENTITY,
        detail={
            "event": event,
            "tenant": tenant,
            "jobRef": label(op.seq),
            "operationType": op.kind,
            "packageSha256": op.package_sha256,
            **detail,
        },
        principal_ref=principal,
    )


async def start(
    db: AsyncSession,
    tenant: str,
    *,
    kind: str,
    request_id: str,
    target_ref: str,
    validation_ref: str,
    approval_ref: str,
    actor: tuple[str, str],
    pre_backup_ref: str | None,
    engine_backup_ref: str | None = None,
    package_sha256: str | None = None,
    versions: dict[str, Any] | None = None,
    parent: OpsOperation | None = None,
) -> OpsOperation:
    """작업을 만들고 새 접수 제한(MAINTENANCE)을 켠다. 사전 검증과 서비스 준비는 여기서
    끝난다. 적용 · 복원부터는 설치 도구의 보고를 기다린다. 커밋은 부르는 쪽"""
    now = clock.now()
    top = await db.scalar(
        select(func.max(OpsOperation.seq)).where(OpsOperation.tenant == tenant)
    )
    names = PHASES[kind]
    phases = [
        {"key": n, "state": DONE if i < POINT_OF_NO_RETURN else WAITING, "at": None}
        for i, n in enumerate(names)
    ]
    for p in phases[:POINT_OF_NO_RETURN]:
        p["at"] = now.isoformat()
    op = OpsOperation(
        id=str(uuid4()),
        tenant=tenant,
        seq=int(top or 0) + 1,
        request_id=request_id,
        kind=kind,
        target_ref=target_ref,
        validation_ref=validation_ref,
        parent_ref=label(parent.seq) if parent else None,
        state=RUNNING,
        phases=phases,
        checks=[],
        approval_ref=approval_ref,
        pre_backup_ref=pre_backup_ref,
        engine_backup_ref=engine_backup_ref,
        package_sha256=package_sha256,
        versions={"before": versions or {}},
        last_seen_at=now,
        created_by=actor[1],
        created_name=actor[0],
        created_at=now,
        updated_at=now,
        version=1,
    )
    db.add(op)
    await db.flush()
    if parent is not None:
        parent.recovered_by = label(op.seq)
        parent.updated_at = now
    await intake_limit.start(
        db,
        tenant,
        intake_limit.MAINTENANCE,
        actor=actor[1],
        operation=label(op.seq),
    )
    audit(
        db,
        tenant,
        op,
        "EVT-OPS-RECOVERY" if parent else "EVT-OPS-START",
        actor[0],
        actor[1],
        validationRef=validation_ref,
        targetRef=target_ref,
        approvalRef=approval_ref,
        parentJobId=op.parent_ref,
    )
    return op


def refresh(db: AsyncSession, tenant: str, op: OpsOperation) -> bool:
    """보고가 끊긴 작업은 '상태 확인 필요'(UNKNOWN). 실패나 완료로 단정하지 않는다"""
    if op.state != RUNNING:
        return False
    line = clock.now() - timedelta(minutes=settings.mediup_ops_stale_minutes)
    if clock.aware(op.last_seen_at) > line:
        return False
    op.state = UNKNOWN
    op.updated_at = clock.now()
    audit(
        db,
        tenant,
        op,
        "EVT-OPS-UNKNOWN",
        "system",
        None,
        lastKnownPhase=op.phases[current_phase(op)]["key"],
        lastSeenAt=clock.aware(op.last_seen_at).isoformat(),
    )
    return True


class Refused(Exception):
    def __init__(self, code: str, status: int = 409) -> None:
        super().__init__(code)
        self.code = code
        self.status = status


async def report(
    db: AsyncSession,
    tenant: str,
    ref: str,
    *,
    phase: str,
    state: str,
    failure: str | None = None,
    note: str | None = None,
    reporter: str = "installer",
    engine_version: str | None = None,
    model_version: str | None = None,
) -> OpsOperation:
    """설치 도구의 단계 보고. 보고한 단계보다 앞 단계는 끝난 것으로 본다(실제 단계부터
    재개). 오류는 완료로 처리하지 않는다. 커밋은 부르는 쪽

    07.04 ⑦ 설치 도구가 엔진 GET /version 과 모델(AI Pack) 버전을 함께 보내면 업데이트
    뒤 버전(versions.after)으로 남기고 감사에 전후를 적는다."""
    op = await by_ref(db, tenant, ref)
    if op is None:
        raise Refused("OPS_NOT_FOUND", 404)
    names = [p["key"] for p in op.phases]
    if phase not in names[POINT_OF_NO_RETURN:-1] or state not in (
        ACTIVE,
        DONE,
        STOPPED,
    ):
        raise Refused("OPS_REPORT_INVALID", 422)
    if op.state not in (RUNNING, UNKNOWN):
        raise Refused("OPS_FINISHED")
    if state == STOPPED and failure not in FAILURE_KINDS:
        raise Refused("OPS_REPORT_INVALID", 422)
    now = clock.now()
    index = names.index(phase)
    was = op.state
    phases = [dict(p) for p in op.phases]
    for p in phases[:index]:
        if p["state"] != DONE:
            p.update(state=DONE, at=now.isoformat())
    phases[index] = {**phases[index], "state": state, "at": now.isoformat()}
    op.phases = phases
    op.last_seen_at = now
    op.updated_at = now
    if state == STOPPED:
        op.state = FAILED
        op.failure = {"phase": phase, "kind": failure, "note": (note or "")[:200]}
    else:
        op.state = RUNNING
        # '서비스 점검'까지 끝나면 07.09 재개 확인으로
        if phases[names.index("VERIFY")]["state"] == DONE:
            op.state = SUCCEEDED
    compared = record_after(op, engine_version, model_version)
    op.version += 1
    audit(
        db,
        tenant,
        op,
        "EVT-OPS-FAILED" if state == STOPPED else "EVT-OPS-PHASE",
        reporter,
        None,
        phase=phase,
        phaseState=state,
        failure=failure,
        recovered=was == UNKNOWN,
        **compared,
    )
    return op


def record_after(
    op: OpsOperation, engine: str | None, model: str | None
) -> dict[str, Any]:
    """07.04 ⑦ 업데이트 뒤 버전을 남기고 감사에 쓸 전후 값을 돌려준다(받은 것만)"""
    got = {k: v.strip()[:40] for k, v in (("engine", engine), ("model", model)) if v}
    got = {k: v for k, v in got.items() if v}
    if not got:
        return {}
    versions = dict(op.versions or {})
    before = versions.get("before") or {}
    versions["after"] = {**(versions.get("after") or {}), **got}
    op.versions = versions
    return {
        "versions": {
            k: {"before": before.get(k), "after": v} for k, v in sorted(got.items())
        }
    }


async def report_check(
    db: AsyncSession,
    tenant: str,
    ref: str,
    *,
    key: str,
    result: str,
    detail: str | None = None,
    reporter: str = "installer",
) -> OpsOperation:
    """07.09 점검 결과 보고(설치 도구가 합성 자료로 돌려 본 결과 등)"""
    op = await by_ref(db, tenant, ref)
    if op is None:
        raise Refused("OPS_NOT_FOUND", 404)
    if key not in CHECKS[op.kind] or result not in CHECK_RESULTS:
        raise Refused("OPS_REPORT_INVALID", 422)
    if op.state in (CANCELLED, RESUMED):
        raise Refused("OPS_FINISHED")
    now = clock.now()
    kept = [c for c in op.checks or [] if c["key"] != key]
    kept.append(
        {
            "key": key,
            "result": result,
            "detail": (detail or "")[:200],
            "at": now.isoformat(),
        }
    )
    op.checks = kept
    op.last_seen_at = now
    op.updated_at = now
    op.version += 1
    audit(db, tenant, op, "EVT-OPS-CHECK", reporter, None, check=key, result=result)
    return op


async def last_model(db: AsyncSession, tenant: str) -> str | None:
    """07.04 ② 마지막으로 입력 · 보고된 모델(AI Pack) 버전(뒤 값이 앞 값보다 우선)"""
    rows = await db.scalars(
        select(OpsOperation)
        .where(OpsOperation.tenant == tenant)
        .order_by(OpsOperation.seq.desc())
        .limit(20)
    )
    for row in rows:
        versions = row.versions or {}
        for side in ("after", "before"):
            found = (versions.get(side) or {}).get("model")
            if found:
                return str(found)
    return None


def check_rows(op: OpsOperation, server: dict[str, str]) -> list[dict[str, Any]]:
    """보고받은 점검과 서버가 본 점검(server). 받지 못한 것은 '확인 전'(통과 아님)"""
    got = {c["key"]: c for c in op.checks or []}
    rows = []
    for key in CHECKS[op.kind]:
        found = got.get(key)
        rows.append(
            {
                "key": key,
                "required": True,
                "result": found["result"] if found else "PENDING",
                "detail": found.get("detail") if found else None,
                "at": found.get("at") if found else None,
            }
        )
    for key, result in server.items():
        rows.append(
            {
                "key": key,
                "required": True,
                "result": result,
                "detail": None,
                "at": clock.now().isoformat(),
            }
        )
    return rows


def passed(rows: list[dict[str, Any]]) -> bool:
    return all(r["result"] == "PASSED" for r in rows if r["required"])


async def cancel(
    db: AsyncSession, tenant: str, op: OpsOperation, actor: tuple[str, str]
) -> None:
    """취소 불가 단계면 직접 API 도 거부한다(TEST-OPS-01). 커밋은 부르는 쪽"""
    if not cancellable(op):
        raise Refused("OPS_NOT_CANCELLABLE")
    op.state = CANCELLED
    op.updated_at = clock.now()
    op.version += 1
    await intake_limit.end(
        db, tenant, intake_limit.MAINTENANCE, actor=actor[1], operation=label(op.seq)
    )
    audit(db, tenant, op, "EVT-OPS-CANCELLED", actor[0], actor[1])


async def resume(
    db: AsyncSession,
    tenant: str,
    op: OpsOperation,
    rows: list[dict[str, Any]],
    actor: tuple[str, str],
    approval_ref: str | None,
) -> None:
    """필수 점검이 하나라도 통과하지 않으면 재개를 거부한다(TEST-OPS-03)"""
    if op.state != SUCCEEDED:
        raise Refused("OPS_NOT_READY")
    if not passed(rows):
        raise Refused("OPS_CHECKS_FAILED")
    now = clock.now()
    phases = [dict(p) for p in op.phases]
    phases[-1] = {**phases[-1], "state": DONE, "at": now.isoformat()}
    op.phases = phases
    op.state = RESUMED
    op.resumed_by = actor[1]
    op.resumed_at = now
    op.updated_at = now
    op.version += 1
    await intake_limit.end(
        db, tenant, intake_limit.MAINTENANCE, actor=actor[1], operation=label(op.seq)
    )
    audit(
        db,
        tenant,
        op,
        "EVT-OPS-RESUMED",
        actor[0],
        actor[1],
        approvalRef=approval_ref,
        checks={r["key"]: r["result"] for r in rows},
    )


def view(op: OpsOperation, now: datetime | None = None) -> dict[str, Any]:
    index = current_phase(op)
    return {
        "ref": label(op.seq),
        "kind": op.kind,
        "state": op.state,
        "targetRef": op.target_ref,
        "validationRef": op.validation_ref,
        "parentRef": op.parent_ref,
        "recoveredBy": op.recovered_by,
        "phases": op.phases,
        "phase": op.phases[index]["key"],
        "cancellable": cancellable(op),
        "lastSeenAt": clock.aware(op.last_seen_at).isoformat(),
        "affectedServices": AFFECTED,
        "failure": op.failure,
        "approvalRef": op.approval_ref,
        "preBackupRef": op.pre_backup_ref,
        "engineBackupRef": op.engine_backup_ref,
        "versions": op.versions,
        "createdAt": clock.aware(op.created_at).isoformat(),
        "createdBy": op.created_name,
        "resumedAt": clock.aware(op.resumed_at).isoformat() if op.resumed_at else None,
        "version": op.version,
    }
