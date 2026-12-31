"""백업과 복구 (ADM 07.01 현황, 07.05 범위와 일정, 07.02 복구 영향)

백업 파일이 만들어진 것과 그 백업으로 복구되는 것은 다른 상태다(TEST-ADM-BKP-01).
MENINBLOX 저장소 백업은 백업 작업이 결과를 보고하고(`python -m app.console_report
backup`), 엔진 저장소 백업은 AI 엔진사가 런북대로 수행한 기록을 시스템관리자가 입력한다
(⑦-1 [PO 기본값]). 보고를 받지 못하면 '확인 불가'이고 정상으로 보지 않는다.

07.05 정책은 병원 설정 영역 `backup` 의 설정 초안으로 저장하고 03.05 에서 적용한다.
"""

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.console import BackupRun, DeletionTrack, ProcessingJob
from app.models.mediup import Approval, Case
from app.services import clock
from app.services.console import retention

AREA = "backup"
MENINBLOX, ENGINE = "MENINBLOX", "ENGINE"
REPORT, MANUAL = "REPORT", "MANUAL"
RUNNING, CREATED, PARTIAL, FAILED = "RUNNING", "CREATED", "PARTIAL", "FAILED"
RESULTS = (RUNNING, CREATED, PARTIAL, FAILED)
# 복구 검증: 미실시 / 시험 확인 / 시험 실패
NONE, PASSED = "NONE", "PASSED"
VERIFY_RESULTS = (PASSED, FAILED)
SAME_DEVICE, SEPARATE = "SAME_DEVICE", "SEPARATE"
# ⑤ 백업 대상. 검색 색인은 재생성, 엔진 모델은 패키지 재설치, 엔진 저장소는 AI 엔진사
SCOPE = ("DB", "FILES", "SETTINGS", "AUDIT", "CHAT")
OTHER_METHODS = (("INDEX", "REBUILD"), ("MODEL", "REINSTALL"), ("ENGINE", "ENGINE_VENDOR"))
CYCLES = {"DAILY": 24, "WEEKLY": 24 * 7}
TEST_CYCLES = ("MONTHLY", "QUARTERLY")
KEY_MISSING = "암호키를 확인할 수 없어 이 백업으로는 복구할 수 없습니다."
KEY_REQUIRED = (
    "암호키 위치를 확인할 수 없습니다. 키가 없으면 이 백업으로 복구할 수 없습니다."
)
SKEW = "DB와 문서 백업 시각이 달라 복구 시 일부 문서가 맞지 않을 수 있습니다."
NOT_COLLECTED = "백업 상태를 가져오지 못했습니다. 백업 서버 연결을 확인해 주세요."


def label(seq: int) -> str:
    return f"B-{seq:03d}"


def parse(ref: str) -> int | None:
    text = ref.strip().upper()
    if not text.startswith("B-") or not text[2:].isdigit() or len(text) > 12:
        return None
    return int(text[2:])


def key_missing(run: BackupRun) -> bool:
    """키 누락: 암호화한 백업인데 키 위치가 없다. 이 백업으로는 복구할 수 없다"""
    return run.encrypted and not (run.key_ref or "").strip()


def skew_minutes(run: BackupRun) -> int | None:
    times = []
    for part in ("DB", "FILES"):
        raw = (run.scope_times or {}).get(part)
        if raw:
            try:
                times.append(clock.aware(datetime.fromisoformat(raw)))
            except ValueError:
                return None
    if len(times) != 2:
        return None
    return int(abs((times[0] - times[1]).total_seconds()) // 60)


def skewed(run: BackupRun) -> bool:
    found = skew_minutes(run)
    return found is not None and found > settings.mediup_backup_skew_minutes


def restorable(run: BackupRun) -> bool:
    return run.kind == MENINBLOX and run.result == CREATED and not key_missing(run)


def period(retention_value: dict[str, Any]) -> dict[str, Any]:
    """백업 보존 기간: 03.04a '백업' 값 하나(PO 결정 Q-262). 07.05 ⑦ 은 읽기만"""
    item = retention_value["classes"][retention.BACKUP]
    return {"duration": item.get("duration"), "unit": item.get("unit")}


def expires_at(run: BackupRun, backup_period: dict[str, Any] | None) -> str | None:
    """07.01 백업 만료 예정: 백업 시각 + 03.04a '백업' 보존 기간. 엔진 저장소 기록
    (⑦-1 인프라 백업 보존 기간)과 기간 미설정은 계산하지 않는다"""
    if run.kind != MENINBLOX or not backup_period or not backup_period["duration"]:
        return None
    due = retention.add_period(
        clock.aware(run.finished_at), backup_period["duration"], backup_period["unit"]
    )
    # 날짜만 보이므로 병원 시간대로 둔다
    return due.astimezone(clock.zone()).isoformat()


def view(run: BackupRun, backup_period: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "ref": label(run.seq),
        "kind": run.kind,
        "source": run.source,
        "at": clock.aware(run.finished_at).isoformat(),
        "startedAt": clock.aware(run.started_at).isoformat()
        if run.started_at
        else None,
        "result": run.result,
        "scope": list(run.scope or []),
        "failedScope": list(run.failed_scope or []),
        "scopeTimes": dict(run.scope_times or {}),
        "skewMinutes": skew_minutes(run),
        "skewed": skewed(run),
        "keyRef": run.key_ref,
        "keyMissing": key_missing(run),
        "encrypted": run.encrypted,
        "storage": run.storage,
        "sizeBytes": run.size_bytes,
        "durationSeconds": run.duration_seconds,
        "performer": run.performer,
        "affiliation": run.affiliation,
        # ⑦-1 엔진 저장소 기록의 인프라 백업 보존 기간(병원 입력). 03.04a 와 별개
        "retentionDays": run.retention_days,
        "expiresAt": expires_at(run, backup_period),
        "verifyState": run.verify_state,
        "verifiedOn": run.verified_on.isoformat() if run.verified_on else None,
        "verifyNote": run.verify_note,
        "restorable": restorable(run),
        "version": run.version,
    }


async def runs(db: AsyncSession, tenant: str, limit: int = 30) -> list[BackupRun]:
    return list(
        await db.scalars(
            select(BackupRun)
            .where(BackupRun.tenant == tenant)
            .order_by(BackupRun.seq.desc())
            .limit(limit)
        )
    )


async def by_ref(db: AsyncSession, tenant: str, ref: str) -> BackupRun | None:
    seq = parse(ref)
    if seq is None:
        return None
    row: BackupRun | None = await db.scalar(
        select(BackupRun).where(BackupRun.tenant == tenant, BackupRun.seq == seq)
    )
    return row


async def _next_seq(db: AsyncSession, tenant: str) -> int:
    top = await db.scalar(
        select(func.max(BackupRun.seq)).where(BackupRun.tenant == tenant)
    )
    return int(top or 0) + 1


async def by_request(
    db: AsyncSession, tenant: str, request_id: str
) -> BackupRun | None:
    row: BackupRun | None = await db.scalar(
        select(BackupRun).where(
            BackupRun.tenant == tenant, BackupRun.request_id == request_id
        )
    )
    return row


async def add(db: AsyncSession, tenant: str, **values: Any) -> BackupRun:
    """보고나 입력 한 건. 같은 request_id 는 같은 기록. 커밋은 부르는 쪽"""
    request_id = str(values.pop("request_id", None) or uuid4())
    again = await by_request(db, tenant, request_id)
    if again is not None:
        return again
    now = clock.now()
    run = BackupRun(
        id=str(uuid4()),
        tenant=tenant,
        seq=await _next_seq(db, tenant),
        request_id=request_id,
        finished_at=values.pop("finished_at", None) or now,
        verify_state=NONE,
        version=1,
        created_at=now,
        failed_scope=values.pop("failed_scope", None) or [],
        scope_times=values.pop("scope_times", None) or {},
        **values,
    )
    db.add(run)
    await db.flush()
    return run


@dataclass(frozen=True)
class Summary:
    last: BackupRun | None
    collected: bool
    verified: BackupRun | None


def _schedule_hours(policy: dict[str, Any]) -> int | None:
    cycle = (policy.get("schedule") or {}).get("cycle")
    return CYCLES.get(cycle) if isinstance(cycle, str) else None


async def summary(
    db: AsyncSession, tenant: str, policy: dict[str, Any], now: datetime | None = None
) -> Summary:
    """② 마지막 백업(MENINBLOX), 상태 미수집 여부, ③ 마지막 복구 시험"""
    now = now or clock.now()
    rows = [r for r in await runs(db, tenant, 100) if r.kind == MENINBLOX]
    last = rows[0] if rows else None
    collected = last is not None
    hours = _schedule_hours(policy)
    if last is not None and hours is not None:
        due = clock.aware(last.finished_at) + timedelta(
            hours=hours + settings.mediup_backup_report_grace_hours
        )
        collected = now <= due
    verified = next((r for r in rows if r.verify_state != NONE), None)
    return Summary(last, collected, verified)


# ---------------------------------------------------------------- 07.05 정책


def defaults() -> dict[str, Any]:
    return {
        "schedule": {"cycle": None, "time": None, "weekday": None},
        "storage": None,
        "keyRef": None,
        "restoreTest": {"cycle": None, "next": None},
    }


def normalize(value: object) -> dict[str, Any]:
    out = defaults()
    if not isinstance(value, dict):
        return out
    schedule = value.get("schedule")
    if isinstance(schedule, dict):
        cycle = schedule.get("cycle")
        out["schedule"] = {
            "cycle": cycle if cycle in CYCLES else None,
            "time": schedule.get("time")
            if isinstance(schedule.get("time"), str)
            else None,
            "weekday": schedule.get("weekday")
            if isinstance(schedule.get("weekday"), int)
            else None,
        }
    storage = value.get("storage")
    out["storage"] = storage if storage in (SAME_DEVICE, SEPARATE) else None
    key = value.get("keyRef")
    out["keyRef"] = key.strip() if isinstance(key, str) and key.strip() else None
    test = value.get("restoreTest")
    if isinstance(test, dict):
        out["restoreTest"] = {
            "cycle": test.get("cycle") if test.get("cycle") in TEST_CYCLES else None,
            "next": test.get("next") if isinstance(test.get("next"), str) else None,
        }
    return out


def is_set(value: dict[str, Any]) -> bool:
    return bool((value.get("schedule") or {}).get("cycle"))


def problems(value: dict[str, Any]) -> list[dict[str, Any]]:
    """키 누락은 저장 거부(07.05 예외). 일정이 있으면 키 위치가 있어야 한다"""
    if is_set(value) and not value.get("keyRef"):
        return [{"code": "BACKUP_KEY_MISSING", "field": "keyRef"}]
    return []


def schedule_conflict(value: dict[str, Any], cutoff: str | None) -> bool:
    """일정 충돌(업무 시간) [제안]: 08:00 ~ 18:00 사이, 또는 밤사이 처리 마감
    (03.09 ⑧) 앞뒤 1시간"""
    raw = (value.get("schedule") or {}).get("time")
    if not raw:
        return False
    try:
        hour, minute = (int(p) for p in raw.split(":"))
    except ValueError:
        return False
    at = hour * 60 + minute
    if 8 * 60 <= at < 18 * 60:
        return True
    if cutoff:
        try:
            ch, cm = (int(p) for p in cutoff.split(":"))
        except ValueError:
            return False
        return abs(at - (ch * 60 + cm)) < 60
    return False


# ---------------------------------------------------------------- 07.02 복구 영향


async def impact(db: AsyncSession, tenant: str, run: BackupRun) -> dict[str, int]:
    """복구 지점 이후에 생긴 것. 백업 시점으로 되돌리면 함께 되돌아간다(⑤ ⑩)"""
    at = clock.aware(run.finished_at)
    # 승인은 접수 건을 거쳐 이 병원 것만 센다(담당 참조 앞부분이 병원)
    approvals = await db.scalar(
        select(func.count())
        .select_from(Approval)
        .join(Case, Case.id == Approval.case_id)
        .where(
            Approval.approved_at > at,
            Case.clinician_ref.startswith(f"person:{tenant}:", autoescape=True),
        )
    )
    jobs = await db.scalar(
        select(func.count())
        .select_from(ProcessingJob)
        .where(ProcessingJob.tenant == tenant, ProcessingJob.created_at > at)
    )
    purged = await db.scalar(
        select(func.count())
        .select_from(DeletionTrack)
        .where(DeletionTrack.tenant == tenant, DeletionTrack.purged_at > at)
    )
    return {
        "approvalsAfter": int(approvals or 0),
        "jobsAfter": int(jobs or 0),
        "deletionsAfter": int(purged or 0),
    }


def fresh(run: BackupRun, now: datetime | None = None) -> bool:
    """적용 전 백업으로 인정하는 나이(MEDIUP_UPDATE_BACKUP_MAX_HOURS)"""
    now = now or clock.now()
    return now - clock.aware(run.finished_at) <= timedelta(
        hours=settings.mediup_update_backup_max_hours
    )


def today() -> date:
    return clock.today()
