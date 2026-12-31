"""감사 기록 조회와 내보내기 (ADM 06.01 · 06.02 · 06.02a)

감사 원장(`audit_events`)을 보안담당자에게 보인다. 원장 본문(detail)은 내보내지 않고
시각, 행위, 결과, 행위자, 대상 참조, 요청번호만 낸다(환자 원문, 비밀번호, 토큰, 질문
문장 제외). 인쇄와 파일 저장 기록은 업무 목적을 함께 보인다(TEST-ADM-AUD-03).
원장은 추가만 되고 이 모듈에는 고치거나 지우는 경로가 없다.
"""

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import Select, and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.audit_events import AuditEvent
from app.models.console import VendorAccount
from app.models.local_account import LocalAccount
from app.models.mediup import Case
from app.services import clock
from app.services.console import jobs as store
from app.services.console import roles
from app.services.mediup import audit_view

# ③ 유형과 행위 묶음. 행위 이름을 위에서부터 맞춰 첫 묶음에 넣는다
# (이름 그대로, 앞부분, 들어 있는 글자)
GROUPS: tuple[tuple[str, frozenset[str], tuple[str, ...], tuple[str, ...]], ...] = (
    (
        "ACCOUNT_SECURITY",
        frozenset({"ACCOUNT_LOCKED", "ACCOUNT_UNLOCKED", "ACCOUNT_RESET"}),
        ("PASSWORD_", "TEMP_PASSWORD_", "ACCOUNT_RESET"),
        (),
    ),
    (
        "LOGIN",
        frozenset({"LOGOUT", "SESSION_REVOKED", "ADMIN_SESSION_END"}),
        ("LOGIN", "SESSION_", "CONSOLE_LOGIN"),
        (),
    ),
    ("DENIED", frozenset({"ROLE_REQUIRED", "INTAKE_LIMITED"}), (), ("_DENIED",)),
    (
        "INTAKE_LIMIT",
        frozenset({"INTAKE_LIMIT_STARTED", "INTAKE_LIMIT_ENDED"}),
        (),
        (),
    ),
    ("SOURCE_OPEN", frozenset(), ("SOURCE_OPEN",), ()),
    ("CASE_OPEN", frozenset({"CASE_CONSULTATION"}), ("CASE_OPEN",), ()),
    ("COPY", frozenset(), ("COPY",), ()),
    ("PRINT_EXPORT", frozenset({"EXPORT_CREATE", "EXPORT_DOWNLOAD"}), ("PRINT",), ()),
    (
        "PERMISSION",
        frozenset({"USER_PERMISSION_CHANGED", "APPROVE_EXCEPTION_CHANGED"}),
        ("SUPERVISOR_", "ROLE_"),
        ("PERMISSION",),
    ),
    (
        "SETTINGS",
        frozenset(
            {
                "SETTINGS_APPLIED",
                "POLICY_APPLIED",
                "EVT-POL-APPLY",
                "EVT-POL-APPLY-FAILED",
                "EVT-POL-COMPLETE",
                "EVT-TWO-PERSON",
                "EVT-APPROVAL",
            }
        ),
        (),
        (),
    ),
    ("SCREEN_SWITCH", frozenset(), ("CONSOLE_SWITCH", "SCREEN_SWITCH", "DUAL_"), ()),
    (
        "SUPPORT_ACCESS",
        frozenset(),
        ("SUPPORT_ACCESS", "EXTERNAL_", "EVT-VENDOR-"),
        (),
    ),
    (
        "PATIENT_CHECK",
        frozenset({"REGNO_CLEARED"}),
        ("PATIENT_", "IDENTITY_"),
        (),
    ),
    ("INTAKE_VIOLATION", frozenset(), (), ("VIOLATION",)),
    (
        "ASSIGNMENT",
        frozenset({"CASE_REASSIGNED"}),
        ("ASSIGNEE_", "CASE_ASSIGNMENT", "REASSIGN"),
        (),
    ),
    (
        "DRAFT_EDIT",
        frozenset({"DRAFT_SAVED", "DRAFT_DISCARDED"}),
        ("ITEM_",),
        (),
    ),
    (
        "APPROVAL",
        frozenset({"APPROVED", "REOPENED", "APPROVAL_BLOCKED"}),
        ("APPROVAL_", "RETRACT"),
        (),
    ),
    (
        "REPROCESS",
        frozenset({"SUMMARY_REGENERATE"}),
        ("REPROCESS",),
        (),
    ),
    ("QUESTION", frozenset({"RECORD_QUESTION"}), ("CHAT_",), ()),
    ("FOLDER", frozenset(), ("FOLDER_",), ()),
    (
        "INTAKE",
        frozenset({"CASE_CREATE", "INTAKE_DELEGATED", "INTAKE_ASSIGNEE_REQUIRED"}),
        ("INTAKE_", "BULK_", "UPLOAD_"),
        (),
    ),
    (
        "RETENTION",
        frozenset({"ENGINE_STORE_DELETED"}),
        ("EVT-RET-", "RETENTION_", "HOLD_"),
        (),
    ),
    (
        "DELETION",
        frozenset(),
        ("DELETION_", "CASE_DELETE", "RECOVERY_", "PURGE_"),
        (),
    ),
    (
        "JOBS",
        frozenset({"QUEUE_HOLD", "QUEUE_RESUME"}),
        ("QUEUE_",),
        (),
    ),
)
GROUP_NAMES = tuple(g[0] for g in GROUPS)
SUCCESS, FAILED, DENIED = "SUCCESS", "FAILED", "DENIED"
# 행위자 유형(상태 정의)
CLINICIAN, SUPPORT, INTAKE, ADMIN, SYSTEM, EXTERNAL = (
    "CLINICIAN",
    "SUPPORT",
    "INTAKE",
    "ADMIN",
    "SYSTEM",
    "EXTERNAL",
)
PERIODS = {"7d": 7, "30d": 30, "90d": 90}
MAX_DAYS = 90
PAGE = 50
# 대상 참조로 그대로 보여도 되는 짧은 번호(작업, 알림, 오류, 내보내기 번호 등)
SAFE_REF = re.compile(r"^[A-Z]{2,5}-[0-9A-Z]{1,12}(?:-[0-9A-Z]{1,12})?$")
REF_KEYS = ("ref", "jobRef", "targetRef", "alert", "errorRef", "exportRef")
# 업무 목적을 보이는 행위(인쇄, 파일 저장, 감사 내보내기)
PURPOSE_KINDS = ("PRINT_EXPORT",)
PURPOSE_EVENTS = frozenset({"EVT-EXPORT-REQUEST"})
PRINCIPAL = re.compile(
    r"^(person|operator|manager|auditor):([A-Za-z0-9_-]{1,64}):(.+)$"
)


def event_name(row: AuditEvent) -> str:
    detail = row.detail or {}
    name = detail.get("event") or detail.get("operation")
    if isinstance(name, str) and name:
        return name.upper() if not name.startswith("EVT-") else name
    return audit_view.ACTIONS.get(row.action, row.action)


def group_of(name: str) -> str | None:
    for key, exact, prefixes, contains in GROUPS:
        if name in exact:
            return key
        if any(name.startswith(p) for p in prefixes):
            return key
        if any(c in name for c in contains):
            return key
    return None


def result_of(row: AuditEvent, name: str) -> str:
    detail = row.detail or {}
    stamp = detail.get(audit_view.CONTEXT) or {}
    if (
        name.endswith("_DENIED")
        or name in ("ROLE_REQUIRED", "INTAKE_LIMITED", "LOGIN_FORBIDDEN")
        or stamp.get("result") == "denied"
        or detail.get("httpStatus") in (401, 403)
    ):
        return DENIED
    if (
        "FAILED" in name
        or "REJECTED" in name
        or name.endswith("_ERROR")
        or stamp.get("result") == "failure"
        or detail.get("result") in ("FAILED", "REJECTED", "ERROR")
    ):
        return FAILED
    return SUCCESS


@dataclass(frozen=True)
class Person:
    name: str
    kind: str
    org: str | None = None


async def people(db: AsyncSession, tenant: str) -> dict[str, Person]:
    """로그인 아이디 · 참조(person:/operator:) → 이름과 행위자 유형"""
    rows = await db.scalars(select(LocalAccount).where(LocalAccount.tenant == tenant))
    out: dict[str, Person] = {}
    for row in rows:
        if row.role == "clinician":
            kind = CLINICIAN
        elif row.role == "support":
            kind = SUPPORT
        elif row.role == "intake":
            kind = INTAKE
        else:
            kind = ADMIN
        who = Person(row.display, kind)
        out[row.login] = who
        out[row.subject] = who
        ops = Person(row.display, ADMIN) if row.ops_roles else who
        out[f"operator:{tenant}:{row.subject}"] = ops
        out[f"person:{tenant}:{row.subject}"] = who
        # 서명 참조만 남은 기록(운영콘솔 로그인 등)은 가린 행위자 참조로 찾는다
        out[audit_view._reference("USR", tenant, "operator", row.subject)] = ops
        out[audit_view._reference("USR", tenant, "person", row.subject)] = who
    # ⑧ 외부 지원 건별 임시 계정(08.06a): 로그인 아이디와 소속
    for acc in await db.scalars(
        select(VendorAccount).where(
            VendorAccount.tenant == tenant, VendorAccount.login.is_not(None)
        )
    ):
        ext = Person(acc.login or "", EXTERNAL, acc.affiliation)
        out[acc.login or ""] = ext
        out[f"vendor:{tenant}:vendor-{acc.id}"] = ext
    return out


def actor_of(row: AuditEvent, known: dict[str, Person]) -> Person:
    raw = (row.actor or "").strip()
    if not raw:
        stamp = (row.detail or {}).get(audit_view.CONTEXT) or {}
        signed = known.get(str(stamp.get("actorRef") or ""))
        if signed is not None:
            return signed
    if not raw or raw == "system":
        return Person("", SYSTEM)
    # 의료진 화면 기록은 actor 에 표시 이름, subject 에 참조를 적는다
    subject = (row.detail or {}).get("subject")
    found = known.get(subject) if isinstance(subject, str) else None
    found = found or known.get(raw)
    if found is None:
        match = PRINCIPAL.match(raw)
        if match:
            found = known.get(match.group(3))
    if found is not None:
        return found
    detail = row.detail or {}
    org = detail.get("org")
    if isinstance(org, str) and org:
        # ⑧ 외부 지원 행위자는 소속을 함께 보인다
        return Person(raw, EXTERNAL, org)
    # 계정을 찾지 못한 행위자(지운 계정 등)는 아이디만 보인다
    return Person(raw, ADMIN)


def target_of(row: AuditEvent) -> str | None:
    """⑥ 대상 참조: 작업, 알림, 오류, 내보내기처럼 화면에 보이는 짧은 번호만"""
    detail = row.detail or {}
    for key in REF_KEYS:
        value = detail.get(key)
        if isinstance(value, str) and SAFE_REF.match(value):
            return value
    return None


def object_of(row: AuditEvent, tenant: str) -> str:
    """⑨ 상세의 대상 참조: 기록 대상의 가린 참조(OBJ-…). 원래 번호는 드러내지 않는다"""
    stamp = (row.detail or {}).get(audit_view.CONTEXT) or {}
    if isinstance(stamp.get("targetRef"), str):
        return str(stamp["targetRef"])
    return audit_view._reference("OBJ", tenant, row.entity, row.entity_id)


def ref_of(row: AuditEvent) -> str:
    return f"AUD-{row.id:08d}"


def parse_ref(value: str) -> int | None:
    match = re.fullmatch(r"AUD-(\d{1,12})", value.strip().upper())
    return int(match.group(1)) if match else None


def purpose_of(row: AuditEvent, name: str, group: str | None) -> str | None:
    if group not in PURPOSE_KINDS and name not in PURPOSE_EVENTS:
        return None
    value = (row.detail or {}).get("purpose")
    return value[:200] if isinstance(value, str) and value else None


def changed_items(row: AuditEvent) -> list[str]:
    """⑨ 변경 전후 값 참조: 바뀐 항목 이름만(값은 내보내지 않는다)"""
    detail = row.detail or {}
    names: list[str] = []
    for key in ("items", "changes"):
        found = detail.get(key)
        if isinstance(found, list):
            for item in found:
                if isinstance(item, dict):
                    label = item.get("item") or item.get("key")
                    if isinstance(label, str):
                        names.append(label[:80])
    return names[:50]


CASE_ENTITY = "Case"
STORE_DELETED = "ENGINE_STORE_DELETED"
# 068 전 기록은 계기 값이 없다. 그때는 03.08 · 파기 API 만 남겼다(Q-302)
OLD_TRIGGER = "RETENTION"
TRIGGER_OF_SCOPE = {"SETUP_CHECK": "SETUP_CHECK"}


def engine_cleanup_of(row: AuditEvent) -> dict[str, Any]:
    """06.01 ENGINE_STORE_DELETED: 지운 작업 번호, 다시 조회한 남은 수, 정리 계기만"""
    detail = row.detail or {}
    trigger = detail.get("cleanupTrigger") or TRIGGER_OF_SCOPE.get(
        str(detail.get("scope")), OLD_TRIGGER
    )
    ids = detail.get("purgedResponseIds")
    remaining = detail.get("recheckRemaining")
    return {
        "trigger": str(trigger),
        "purgedResponseIds": [str(i)[:80] for i in ids][:50]
        if isinstance(ids, list)
        else [],
        "recheckRemaining": remaining if isinstance(remaining, int) else None,
    }


def case_no(text: str) -> int | None:
    """'014' · '문서 접수 014' · '#14' 같은 문서 접수번호(01.01 찾기와 같은 규칙)"""
    number = text.strip().removeprefix("문서 접수").strip().removeprefix("#")
    if number.isascii() and number.isdigit() and len(number) < 10:
        return int(number)
    return None


async def case_numbers(
    db: AsyncSession, tenant: str, found: list[AuditEvent]
) -> dict[str, int]:
    """접수 건 기록의 문서 접수번호(⑥ 대상 참조 '문서 접수 014')"""
    ids = {r.entity_id for r in found if r.entity == CASE_ENTITY}
    if not ids:
        return {}
    pairs = await db.execute(
        select(Case.public_id, Case.display_no).where(
            Case.public_id.in_(ids), store.scope(tenant)
        )
    )
    return {public_id: number for public_id, number in pairs.all()}


def view(
    row: AuditEvent,
    tenant: str,
    known: dict[str, Person],
    *,
    full: bool = False,
    numbers: dict[str, int] | None = None,
) -> dict[str, Any]:
    name = event_name(row)
    group = group_of(name)
    who = actor_of(row, known)
    out: dict[str, Any] = {
        "ref": ref_of(row),
        "at": clock.aware(row.at)
        .astimezone(clock.zone())
        .isoformat(timespec="seconds"),
        "actorType": who.kind,
        "actor": who.name,
        "org": who.org,
        "action": name,
        "group": group,
        "result": result_of(row, name),
        "targetRef": target_of(row),
        "intakeNo": f"{numbers[row.entity_id]:03d}"
        if numbers and row.entity == CASE_ENTITY and row.entity_id in numbers
        else None,
        "purpose": purpose_of(row, name, group),
        "requestId": row.request_id
        if re.fullmatch(r"[0-9a-fA-F-]{8,64}", row.request_id or "")
        else None,
    }
    if full:
        # ⑨ 접속 위치는 원장에 남기지 않아 비운다(Q-206)
        out["location"] = None
        out["objectRef"] = object_of(row, tenant)
        out["changedItems"] = changed_items(row)
        if name == STORE_DELETED:
            out["engineCleanup"] = engine_cleanup_of(row)
    return out


# ---------------------------------------------------------------- 조회 조건


@dataclass(frozen=True)
class Query:
    start: date
    end: date
    group: str | None = None
    result: str | None = None
    q: str | None = None
    max_id: int | None = None

    def dump(self) -> dict[str, Any]:
        return {
            "start": self.start.isoformat(),
            "end": self.end.isoformat(),
            "group": self.group,
            "result": self.result,
            "q": self.q,
            "maxId": self.max_id,
        }

    @staticmethod
    def load(value: dict[str, Any]) -> "Query":
        return Query(
            start=date.fromisoformat(value["start"]),
            end=date.fromisoformat(value["end"]),
            group=value.get("group"),
            result=value.get("result"),
            q=value.get("q"),
            max_id=value.get("maxId"),
        )


class PeriodError(ValueError):
    pass


def period(name: str | None, start: date | None, end: date | None) -> tuple[date, date]:
    """④ 기본 최근 7일. 직접 고르면 오늘까지 최대 90일"""
    today = clock.today()
    if name in PERIODS:
        return today - timedelta(days=PERIODS[name] - 1), today
    last = end or today
    first = start or (last - timedelta(days=6))
    if last > today or first > last or (last - first).days >= MAX_DAYS:
        raise PeriodError
    return first, last


def base(tenant: str, query: Query) -> Select[tuple[AuditEvent]]:
    """기관 범위: 서명 참조의 기관, 기록에 적은 기관, 기관 단위 기록(접수 제한 등)만.
    기관을 알 수 없는 줄은 보이지 않는다(Q-205)"""
    stmt = select(AuditEvent).where(
        or_(
            AuditEvent.detail[audit_view.CONTEXT]["tenant"].as_string() == tenant,
            AuditEvent.detail["tenant"].as_string() == tenant,
            AuditEvent.detail["subject"].as_string().startswith(f"person:{tenant}:"),
            AuditEvent.actor.startswith(f"operator:{tenant}:"),
            AuditEvent.actor.startswith(f"person:{tenant}:"),
            AuditEvent.entity_id == tenant,
        ),
        AuditEvent.at >= clock.day_start(query.start),
        AuditEvent.at < clock.day_start(query.end) + timedelta(days=1),
    )
    if query.max_id is not None:
        stmt = stmt.where(AuditEvent.id <= query.max_id)
    return stmt


async def search_terms(
    db: AsyncSession, tenant: str, q: str, known: dict[str, Person]
) -> Any:
    """② 사용자 이름 또는 참조번호. 이름은 같은 이름 계정의 아이디와 참조로 찾는다"""
    text = q.strip()
    ref_id = parse_ref(text)
    if ref_id is not None:
        return AuditEvent.id == ref_id
    keys = [k for k, p in known.items() if p.name == text]
    clauses = [AuditEvent.request_id == text, AuditEvent.actor == text]
    number = case_no(text)
    if number is not None:
        cases = await db.scalars(
            select(Case.public_id).where(store.scope(tenant), Case.display_no == number)
        )
        ids = list(cases)
        if ids:
            clauses.append(
                and_(AuditEvent.entity == CASE_ENTITY, AuditEvent.entity_id.in_(ids))
            )
    if SAFE_REF.match(text):
        clauses += [AuditEvent.detail[key].as_string() == text for key in REF_KEYS]
    if keys:
        clauses.append(AuditEvent.actor.in_(keys))
    return or_(*clauses)


async def rows(
    db: AsyncSession,
    tenant: str,
    query: Query,
    known: dict[str, Person],
    *,
    before: int | None = None,
    limit: int | None = PAGE,
) -> list[AuditEvent]:
    """조건에 맞는 원장 줄(최신 먼저). 묶음과 결과는 이름으로 판정해 거른다"""
    stmt = base(tenant, query)
    if query.q:
        stmt = stmt.where(await search_terms(db, tenant, query.q, known))
    if before is not None:
        stmt = stmt.where(AuditEvent.id < before)
    stmt = stmt.order_by(AuditEvent.id.desc())
    out: list[AuditEvent] = []
    # 묶음 판정은 이름으로 하므로 나눠 읽으며 거른다
    chunk = 500
    offset = 0
    while True:
        batch = list(await db.scalars(stmt.offset(offset).limit(chunk)))
        for row in batch:
            name = event_name(row)
            if query.group and group_of(name) != query.group:
                continue
            if query.result and result_of(row, name) != query.result:
                continue
            out.append(row)
            if limit is not None and len(out) > limit:
                return out
        if len(batch) < chunk:
            return out
        offset += chunk


def can_export(actor_roles: frozenset[str], extras: set[str]) -> bool:
    return roles.SECURITY in actor_roles and "audit_export" in extras


def now_iso() -> str:
    return clock.now().isoformat(timespec="seconds")


def day_label(value: datetime) -> str:
    return clock.aware(value).astimezone(clock.zone()).date().isoformat()
