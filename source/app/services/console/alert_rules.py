"""운영 알림 기준 (ADM 05.04)

병원 설정 이름 `alerts` 의 값. 화면은 설정 초안으로 저장하고 03.05 에서 적용한다.
경고 기준과 지연 기준은 제품이 임의 수치를 넣지 않는다(미설정이면 그 알림이 생기지
않음). 저장 공간 접수 제한 기준(⑬ 95% · 90%)은 제품 기본값이라 여기에 두지 않고 설치
값으로 읽는다(`limit_percent`). 알림 본문에는 구성 요소, 오류 코드, 건수만 담는다.

알림은 콘솔 안에만 표시한다(⑦ 항상 켜짐). 병원 내부 연계 통지(⑨ 문자, 메신저)는 병원
승인 뒤 별도로 구축하므로 v1.0 에는 전달 경로가 없다.
"""

import logging
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.services import clock
from app.services.console import roles

logger = logging.getLogger(__name__)

AREA = "alerts"
# ③ ⑤ ⑥ ⑧ 기준 알림. 받는 역할은 ⑧ 담당자 하나로 고른다
STORAGE_WARN = "STORAGE_WARN"
PROCESSING_DELAY = "PROCESSING_DELAY"
ENGINE_DOWN = "ENGINE_DOWN"
# ⑬ 접수 제한 기준을 넘어 새 접수를 막았을 때(경고 기준과 따로)
STORAGE_FULL = "STORAGE_FULL"
# ⑫ 자동 인입과 계정 알림. 받는 역할의 기본값은 기획 문구 그대로 [제안]
FOLDER_UNREACHABLE = "INTAKE_FOLDER_UNREACHABLE"
CUTOFF_PROCESSING = "CUTOFF_PROCESSING"
SUPERVISOR_ENDING = "SUPERVISOR_ENDING"
FOLDER_FAILED = "FOLDER_FAILED"
BASIC = (STORAGE_WARN, PROCESSING_DELAY, ENGINE_DOWN)
EVENTS = (FOLDER_UNREACHABLE, CUTOFF_PROCESSING, SUPERVISOR_ENDING, FOLDER_FAILED)
TYPES = (*BASIC, *EVENTS)
RECIPIENT_DEFAULTS = {
    STORAGE_WARN: [roles.OPERATOR],
    PROCESSING_DELAY: [roles.OPERATOR],
    ENGINE_DOWN: [roles.OPERATOR],
    FOLDER_UNREACHABLE: [roles.SYSTEM],
    CUTOFF_PROCESSING: [roles.OPERATOR],
    SUPERVISOR_ENDING: [roles.ACCOUNTS],
    FOLDER_FAILED: [roles.SYSTEM],
}
# ⑥ 처리 지연 기준의 입력 범위(분)
DELAY_RANGE = (1, 24 * 60)
# ⑦ 알림 전달 방식: 콘솔 내 표시는 늘 켜짐. 병원 내부 연계(⑨)는 병원 승인 뒤 별도 구축
CONSOLE = "CONSOLE"
CHANNELS = (CONSOLE,)

PROBLEM_TEXT = {
    "WARN_NOT_BELOW_LIMIT": (
        "경고 기준은 접수 제한 기준 {limit}%보다 낮게 입력해 주세요."
    ),
    "DELAY_OUT_OF_RANGE": "1분에서 1440분 사이로 입력해 주세요.",
    "DELAY_INCOMPLETE": "지연 시간과 지속 조건을 함께 입력해 주세요.",
    "RECIPIENT_REQUIRED": "알림을 받을 역할을 하나 이상 골라 주세요.",
}


def limit_percent() -> int:
    """⑬ 접수 제한 기준(사용률 %). 설치 값 [제안, 실무 조정 가능]"""
    return settings.mediup_storage_limit_percent


def release_percent() -> int:
    """⑬ 제한을 푸는 사용률(%). 이 값 아래로 내려가면 푼다"""
    return settings.mediup_storage_release_percent


def problem_text(code: str) -> str:
    return PROBLEM_TEXT.get(code, PROBLEM_TEXT["RECIPIENT_REQUIRED"]).format(
        limit=limit_percent()
    )


def defaults() -> dict[str, Any]:
    return {
        "storageWarnPercent": None,
        "delayMinutes": None,
        "delaySustainMinutes": None,
        "recipients": {k: list(v) for k, v in RECIPIENT_DEFAULTS.items()},
    }


def _number(item: object) -> int | None:
    return item if type(item) is int else None


def normalize(value: object) -> dict[str, Any]:
    out = defaults()
    if not isinstance(value, dict):
        return out
    for key in ("storageWarnPercent", "delayMinutes", "delaySustainMinutes"):
        out[key] = _number(value.get(key))
    chosen = value.get("recipients")
    if isinstance(chosen, dict):
        for name in TYPES:
            picked = chosen.get(name)
            if isinstance(picked, list):
                out["recipients"][name] = [r for r in roles.OPS_ROLES if r in picked]
    return out


def problems(value: dict[str, Any]) -> list[dict[str, Any]]:
    """⑤ 경고 기준은 ⑬ 제한 기준보다 낮아야 한다. ⑥ 지연 시간과 지속 조건은 함께"""
    found: list[dict[str, Any]] = []
    warn = value.get("storageWarnPercent")
    if warn is not None and not 1 <= warn < limit_percent():
        found.append({"code": "WARN_NOT_BELOW_LIMIT", "field": "storageWarnPercent"})
    delay, sustain = value.get("delayMinutes"), value.get("delaySustainMinutes")
    low, high = DELAY_RANGE
    for name, item in (("delayMinutes", delay), ("delaySustainMinutes", sustain)):
        if item is not None and not low <= item <= high:
            found.append({"code": "DELAY_OUT_OF_RANGE", "field": name})
    if (delay is None) != (sustain is None):
        found.append(
            {
                "code": "DELAY_INCOMPLETE",
                "field": "delayMinutes" if delay is None else "delaySustainMinutes",
            }
        )
    for name, chosen in value["recipients"].items():
        if not chosen:
            found.append({"code": "RECIPIENT_REQUIRED", "field": f"recipients.{name}"})
    return found


# ---------------------------------------------------------------- API-ADM-ALERT-02


def to_rules(value: dict[str, Any]) -> list[dict[str, Any]]:
    """rules[{type, threshold, duration, dedupWindow, recipients, channels}]

    threshold: 저장 공간은 사용률(%), 처리 지연은 지연 시간(분). duration: 처리 지연의
    지속 조건(분). dedupWindow: 같은 원인은 알림이 열려 있는 동안 한 건(01.02 재발)이라
    따로 정하는 창이 없다(null).
    """
    thresholds = {
        STORAGE_WARN: value["storageWarnPercent"],
        PROCESSING_DELAY: value["delayMinutes"],
    }
    return [
        {
            "type": name,
            "threshold": thresholds.get(name),
            "duration": value["delaySustainMinutes"]
            if name == PROCESSING_DELAY
            else None,
            "dedupWindow": None,
            "recipients": list(value["recipients"][name]),
            "channels": list(CHANNELS),
        }
        for name in TYPES
    ]


def from_rules(rules: list[dict[str, Any]], base: dict[str, Any]) -> dict[str, Any]:
    out = normalize(base)
    for rule in rules:
        name = rule["type"]
        if name == STORAGE_WARN:
            out["storageWarnPercent"] = rule.get("threshold")
        if name == PROCESSING_DELAY:
            out["delayMinutes"] = rule.get("threshold")
            out["delaySustainMinutes"] = rule.get("duration")
        out["recipients"][name] = [
            r for r in roles.OPS_ROLES if r in (rule.get("recipients") or [])
        ]
    return out


@dataclass(frozen=True)
class Rules:
    storage_warn_percent: int | None
    delay_minutes: int | None
    delay_sustain_minutes: int | None
    recipients: dict[str, frozenset[str]]

    def receivers(self, kind: str) -> frozenset[str]:
        return self.recipients.get(kind, frozenset(RECIPIENT_DEFAULTS.get(kind, ())))


def load(value: object) -> Rules:
    v = normalize(value)
    return Rules(
        storage_warn_percent=v["storageWarnPercent"],
        delay_minutes=v["delayMinutes"],
        delay_sustain_minutes=v["delaySustainMinutes"],
        recipients={k: frozenset(r) for k, r in v["recipients"].items()},
    )


async def applied(db: AsyncSession, tenant: str) -> Rules:
    """적용 중인 기준. 값을 읽지 못하면 예외가 그대로 올라간다"""
    from app.services.console import settings as store

    row = await store.applied_row(db, tenant, AREA)
    return load(row.value if row else None)


def is_set(rules: Rules) -> bool:
    return rules.storage_warn_percent is not None or rules.delay_minutes is not None


# ---------------------------------------------------------------- 알림 규칙(작업자)


@dataclass
class _Watch:
    at: float | None = None
    # 처리 지연이 처음 보인 시각(⑥ 지속 조건)
    delayed_since: datetime | None = None


_watch: dict[str, _Watch] = {}


def _due(tenant: str, force: bool) -> bool:
    watch = _watch.setdefault(tenant, _Watch())
    now = time.monotonic()
    if not force and (
        watch.at is not None
        and now - watch.at < settings.mediup_console_alert_check_seconds
    ):
        return False
    watch.at = now
    return True


async def storage_guard(db: AsyncSession, tenant: str, percent: int | None) -> None:
    """⑬ 사용률이 제한 기준 이상이면 새 접수 제한(STORAGE_FULL)과 알림, 해제 기준
    아래로 내려가면 푼다. 그 사이에서는 지금 상태를 그대로 둔다. 커밋은 부르는 쪽"""
    from app.services.console import alerts, intake_limit

    if percent is None:
        return
    if percent >= limit_percent():
        if await intake_limit.start(db, tenant, intake_limit.STORAGE_FULL):
            await alerts.raise_alert(
                db, tenant, STORAGE_FULL, alerts.CRITICAL, [alerts.DELAY]
            )
    elif percent < release_percent():
        await intake_limit.end(db, tenant, intake_limit.STORAGE_FULL)
        # 01.02 해결: 해제 기준 아래로 내려가 접수 제한을 풀었을 때(Q-174)
        await alerts.settle(db, tenant, STORAGE_FULL, True)


async def _delayed(db: AsyncSession, tenant: str, minutes: int) -> int:
    from app.services.console import jobs

    line = clock.now() - timedelta(minutes=minutes)
    await jobs.sync(db, tenant)
    rows = await jobs.unfinished(db, tenant)
    return sum(1 for r in rows if clock.aware(r.job.created_at) <= line)


async def _raise_once(
    db: AsyncSession,
    tenant: str,
    code: str,
    level: str,
    impact: list[str],
    count: int | None = None,
) -> None:
    """같은 원인의 알림이 열려 있으면 더하지 않는다(확인 간격마다 재발을 쌓지 않음).
    해결 상태(종료 전)면 재발로 진행 중에 되돌린다"""
    from app.services.console import alerts

    if alerts.needs_raise(await alerts.current(db, tenant, code)):
        await alerts.raise_alert(db, tenant, code, level, impact, count=count)


async def check(
    db: AsyncSession, tenant: str, *, force: bool = False, percent: int | None = None
) -> None:
    """저장 공간 · 처리 지연 · 엔진 장애 알림과 저장 공간 접수 제한. 간격마다 한 번.

    기준이 없는 알림은 만들지 않는다. 인터넷이 막혀도 콘솔 알림은 만든다(외부 전달
    없음, TEST-ADM-ALERT-02). 조건이 풀린 것을 재면 해결, 해결 뒤 30분 재발이 없으면
    종료(01.02 Q-174). 값을 못 읽거나 기준이 없으면 해결하지 않는다. 커밋한다.
    """
    if not _due(tenant, force):
        return
    from app.services.console import alerts, health

    if percent is None:
        percent = health.disk_percent()
    await storage_guard(db, tenant, percent)
    rules = await applied(db, tenant)
    warn = rules.storage_warn_percent
    if warn is not None and percent is not None:
        if percent >= warn:
            await _raise_once(db, tenant, STORAGE_WARN, alerts.WARNING, [])
        else:
            await alerts.settle(db, tenant, STORAGE_WARN, True)
    watch = _watch[tenant]
    if rules.delay_minutes is not None and rules.delay_sustain_minutes is not None:
        count = await _delayed(db, tenant, rules.delay_minutes)
        now = clock.now().astimezone(UTC)
        if count == 0:
            watch.delayed_since = None
            await alerts.settle(db, tenant, PROCESSING_DELAY, True)
        else:
            watch.delayed_since = watch.delayed_since or now
            if now - watch.delayed_since >= timedelta(
                minutes=rules.delay_sustain_minutes
            ):
                await _raise_once(
                    db, tenant, PROCESSING_DELAY, alerts.WARNING, [alerts.DELAY], count
                )
    engine = health.summary()
    if engine.status == health.CRITICAL:
        await _raise_once(
            db,
            tenant,
            ENGINE_DOWN,
            alerts.CRITICAL,
            [alerts.DELAY, alerts.READ, alerts.QUESTION],
        )
    elif engine.status in (health.OK, health.WARNING):
        # 확인 불가(UNKNOWN)는 풀린 것이 아니다
        await alerts.settle(db, tenant, ENGINE_DOWN, True)
    await alerts.close_due(db, tenant)
    await db.commit()
