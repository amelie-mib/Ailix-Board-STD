"""병원 계정 표시와 계산 (ADM 02.01, 02.02, 02.05)

역할 표기는 의료진 01.01 계정 정보의 역할 줄과 한 글자도 다르지 않게
이 모듈 하나에서 만든다.
"""

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.i18n import text
from app.models.account_control import AccountControl
from app.models.console import AccountSupervisor
from app.models.local_account import LocalAccount
from app.services import clock
from app.services.console import roles
from app.services.console.settings import Applied

ENDING_DAYS = 7
# 날짜(종료일, 7일 안, 유효기간)는 병원 날짜로 센다. 다른 화면과 같은 Asia/Seoul

SERVICE_LABEL = {
    "clinician": "console.role.clinician",
    "support": "console.role.support",
    "intake": "console.role.intake",
}
POSITION_LABEL = {
    "SPECIALIST": "console.position.specialist",
    "RESIDENT": "console.position.resident",
}
OPS_LABEL = {
    "operator": "console.ops.operator",
    "account_manager": "console.ops.account_manager",
    "policy_manager": "console.ops.policy_manager",
    "security_officer": "console.ops.security_officer",
    "system_admin": "console.ops.system_admin",
}
# 02.01 계정 상태(API-ADM-USER-01 status). 이름은 의료진 00.08 과 같다
ACTIVE, SUSPENDED, LOCKED = "ACTIVE", "SUSPENDED", "LOCKED"
PASSWORD_CHANGE_REQUIRED = "PASSWORD_CHANGE_REQUIRED"
TEMP_PASSWORD_EXPIRED = "TEMP_PASSWORD_EXPIRED"
STATUS_LABEL = {
    ACTIVE: "console.status.active",
    SUSPENDED: "console.status.suspended",
    LOCKED: "console.status.locked",
    PASSWORD_CHANGE_REQUIRED: "console.status.password_change_required",
    TEMP_PASSWORD_EXPIRED: "console.status.temp_password_expired",
}
STATUS_TONE = {
    ACTIVE: "success",
    SUSPENDED: "error",
    LOCKED: "warning",
    PASSWORD_CHANGE_REQUIRED: "neutral",
    TEMP_PASSWORD_EXPIRED: "warning",
}


@dataclass(frozen=True)
class Supervision:
    count: int
    nearest_end: date | None

    def ending(self, today: date) -> bool:
        return bool(
            self.nearest_end and self.nearest_end - today <= timedelta(ENDING_DAYS)
        )


def current(until: datetime | None, now: datetime) -> bool:
    return until is not None and until.replace(tzinfo=UTC) > now


def today() -> date:
    """병원 날짜로 오늘. 시각은 clock 한 곳에서 읽는다"""
    return clock.today()


def approve_state(row: LocalAccount, applied: Applied) -> tuple[bool | None, bool]:
    """(승인 권한, 예외인가). 의료진이 아니면 (None, False)"""
    if row.role != "clinician" or row.position not in roles.POSITIONS:
        return None, False
    exception = row.approve_exception
    if isinstance(exception, dict) and isinstance(exception.get("value"), bool):
        return exception["value"], True
    return applied.approve_defaults[row.position], False


def clinical_ceiling(role: str, approve: bool | None) -> list[str]:
    allowed = set(roles.SERVICE_PERMISSIONS.get(role, frozenset()))
    if role == "clinician" and approve:
        allowed.add("approve")
    return sorted(allowed)


def service_text(row: LocalAccount, locale: str) -> str | None:
    if row.role not in SERVICE_LABEL:
        return None
    name = text(SERVICE_LABEL[row.role], locale)
    if row.role == "clinician" and row.position in POSITION_LABEL:
        name = text(
            "console.role.with_position",
            locale,
            role=name,
            position=text(POSITION_LABEL[row.position], locale),
        )
    return name


def role_text(
    row: LocalAccount, supervision: Supervision | None, locale: str, on: date
) -> str:
    """02.01 ⑤ 역할 칸. 의료진 서비스 역할은 01.01 역할 줄과 같은 말"""
    parts: list[str] = []
    service = service_text(row, locale)
    if service:
        if supervision is not None and (
            row.role == "support"
            or (row.role == "clinician" and row.position == "RESIDENT")
        ):
            service = text(
                "console.role.supervisors",
                locale,
                role=service,
                n=supervision.count,
            )
            if supervision.ending(on) and supervision.nearest_end:
                service += text(
                    "console.role.ending",
                    locale,
                    date=supervision.nearest_end.strftime("%m-%d"),
                )
        parts.append(service)
    ops = [r for r in roles.OPS_ROLES if r in (row.ops_roles or [])]
    if ops:
        parts.append(
            text(
                "console.role.ops",
                locale,
                roles=", ".join(text(OPS_LABEL[r], locale) for r in ops),
            )
        )
    return ", ".join(parts)


def approve_text(row: LocalAccount, applied: Applied, locale: str) -> str:
    """02.01 ⑥ 승인 권한 칸. 의료진만 값이 있고 그 밖은 '–'"""
    value, exception = approve_state(row, applied)
    if value is None:
        return "–"
    key = {
        (True, False): "console.approve.yes",
        (False, False): "console.approve.no",
        (True, True): "console.approve.yes_exception",
        (False, True): "console.approve.no_exception",
    }[(value, exception)]
    return text(key, locale)


def status(row: LocalAccount, control: AccountControl | None, now: datetime) -> str:
    if row.state == "revoked" or (control is not None and control.suspended):
        return SUSPENDED
    if current(row.hold_until, now):
        return LOCKED
    if row.state == "temporary":
        # 첫 로그인 전이거나 다시 발급한 뒤. 사용 기한(72시간 [제안])이 지나면
        # '임시 비밀번호 기한 지남'
        if row.initial_until is None or current(row.initial_until, now):
            return PASSWORD_CHANGE_REQUIRED
        return TEMP_PASSWORD_EXPIRED
    return ACTIVE


def reference(row: LocalAccount) -> str:
    return f"person:{row.tenant}:{row.subject}"


async def supervision(
    db: AsyncSession, tenant: str, on: date
) -> dict[str, Supervision]:
    rows = await db.scalars(
        select(AccountSupervisor).where(
            AccountSupervisor.tenant == tenant,
            AccountSupervisor.ended_at.is_(None),
            AccountSupervisor.ends_on >= on,
        )
    )
    found: dict[str, list[date]] = {}
    for row in rows:
        found.setdefault(row.subject, []).append(row.ends_on)
    return {k: Supervision(len(v), min(v)) for k, v in found.items()}


async def controls(db: AsyncSession, tenant: str) -> dict[str, AccountControl]:
    rows = await db.scalars(
        select(AccountControl).where(
            AccountControl.subject.startswith(f"person:{tenant}:", autoescape=True)
        )
    )
    return {row.subject: row for row in rows}


def summary(
    row: LocalAccount,
    *,
    control: AccountControl | None,
    supervision: Supervision | None,
    applied: Applied,
    locale: str,
    now: datetime,
) -> dict[str, Any]:
    state = status(row, control, now)
    value, exception = approve_state(row, applied)
    on = now.astimezone(clock.zone()).date()
    return {
        "userRef": row.subject,
        "name": row.display,
        "loginId": row.login,
        "dept": row.department,
        "role": row.role,
        "clinicalRank": row.position,
        "opsRoles": [r for r in roles.OPS_ROLES if r in (row.ops_roles or [])],
        "approve": {"value": value, "isException": exception},
        "supervisors": {
            "count": supervision.count if supervision else 0,
            "nearestEnd": supervision.nearest_end.isoformat()
            if supervision and supervision.nearest_end
            else None,
            "ending": bool(supervision and supervision.ending(on)),
        },
        "status": state,
        "statusText": text(STATUS_LABEL[state], locale),
        "statusTone": STATUS_TONE[state],
        "roleText": role_text(row, supervision, locale, on),
        "approveText": approve_text(row, applied, locale),
        "version": row.version,
    }
