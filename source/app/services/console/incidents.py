"""기술 지원과 장애 기록 (ADM 08.01)

현장 장애를 참조번호(INC-021) 하나에 모아 조치를 쌓는다. 외부 연결 없이 기록하고
조회한다(TEST-ADM-INC-01). 원인 영역을 나눠 조치 주체(MENINBLOX · AI 엔진사 · 병원)를
빨리 정한다. 메모에 환자 정보를 쓰지 않는다(저장 전 경고). 의료진 신고 기능은 없다.
"""

import re
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.console import Incident
from app.models.local_account import LocalAccount
from app.services import clock
from app.services.console import roles

INCIDENT, INSTALL_CHECK = "INCIDENT", "INSTALL_CHECK"
KINDS = (INCIDENT, INSTALL_CHECK)
# 접수 → 원인 확인 중 → 조치 대기 → 조치 중 → 해결 확인 중 → 종결
RECEIVED, INVESTIGATING, WAITING, ACTING, VERIFYING, CLOSED = (
    "RECEIVED",
    "INVESTIGATING",
    "WAITING",
    "ACTING",
    "VERIFYING",
    "CLOSED",
)
STATES = (RECEIVED, INVESTIGATING, WAITING, ACTING, VERIFYING, CLOSED)
# 제품과 연동(MENINBLOX) · AI 엔진과 실행 환경(AI 엔진사) · 병원 환경과 네트워크(병원)
# · 공동 분석
CAUSES = ("PRODUCT", "ENGINE", "HOSPITAL", "JOINT")
# 조치 기록 종류
CREATE, STATE, NOTE, CONTACT, LINK, OWNER, CAUSE = (
    "CREATE",
    "STATE",
    "NOTE",
    "CONTACT",
    "LINK",
    "OWNER",
    "CAUSE",
)
REF = re.compile(r"^INC-(\d{1,9})$")
# 장애를 맡을 수 있는 역할(08.01 머리 '운영자, 시스템관리자')
STAFF = frozenset({roles.OPERATOR, roles.SYSTEM})


def label(seq: int) -> str:
    return f"INC-{seq:03d}"


def parse(ref: str) -> int | None:
    found = REF.match(ref.strip().upper())
    return int(found.group(1)) if found else None


def long_number(*texts: str) -> bool:
    """등록번호처럼 보이는 숫자 덩어리(08.01 · 08.03 환자 정보 경고 [제안]).
    자릿수는 설치 값 `MEDIUP_NOTICE_SUSPECT_DIGITS`"""
    pattern = re.compile(rf"\d{{{settings.mediup_notice_suspect_digits},}}")
    return any(pattern.search(t or "") for t in texts)


def iso(value: datetime | None) -> str | None:
    return clock.aware(value).isoformat() if value else None


async def people(db: AsyncSession, tenant: str) -> dict[str, LocalAccount]:
    rows = await db.scalars(select(LocalAccount).where(LocalAccount.tenant == tenant))
    return {r.subject: r for r in rows}


def staff(row: LocalAccount | None) -> bool:
    """담당자가 될 수 있는 계정: 쓰는 중이고 운영자나 시스템관리자"""
    return (
        row is not None
        and row.state == "active"
        and bool(set(row.ops_roles or []) & STAFF)
    )


def person(row: LocalAccount | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return {
        "subject": row.subject,
        "name": row.display,
        "dept": row.department,
        "active": staff(row),
    }


def view(
    inc: Incident, known: dict[str, LocalAccount], *, full: bool = False
) -> dict[str, Any]:
    owner = known.get(inc.owner_subject or "")
    data: dict[str, Any] = {
        "ref": label(inc.seq),
        "type": inc.kind,
        "title": inc.title,
        "component": inc.component,
        "causeArea": inc.cause_area,
        "state": inc.state,
        "owner": person(owner),
        "errorRefs": list(inc.error_refs or []),
        "version": inc.version,
        "createdAt": iso(inc.created_at),
        "updatedAt": iso(inc.updated_at),
        "closedAt": iso(inc.closed_at),
    }
    if full:
        data["actions"] = list(inc.actions or [])
    return data


def action(
    who: str, kind: str, *, state: str | None = None, note: str | None = None
) -> dict[str, Any]:
    entry: dict[str, Any] = {"at": clock.now().isoformat(), "by": who, "kind": kind}
    if state:
        entry["state"] = state
    if note:
        entry["note"] = note
    return entry


async def find(db: AsyncSession, tenant: str, ref: str) -> Incident | None:
    seq = parse(ref)
    if seq is None:
        return None
    found: Incident | None = await db.scalar(
        select(Incident).where(Incident.tenant == tenant, Incident.seq == seq)
    )
    return found


async def open_for(
    db: AsyncSession, tenant: str, component: str | None
) -> Incident | None:
    """같은 구성 요소의 진행 중 장애(08.01 예외 '중복 장애: 기존 장애에 연결')"""
    if not component:
        return None
    found: Incident | None = await db.scalar(
        select(Incident)
        .where(
            Incident.tenant == tenant,
            Incident.kind == INCIDENT,
            Incident.component == component,
            Incident.state != CLOSED,
        )
        .order_by(Incident.seq.desc())
        .limit(1)
    )
    return found
