"""운영콘솔 브라우저 세션 (ADM 00.02, 00.03)

의료진 세션과 따로 둔다. 겸임 계정이 의료진 화면에서 들어온 세션은 의료진 세션에 묶여
의료진 로그아웃이나 만료 때 함께 끝난다. 운영콘솔 로그아웃은 이 세션만 끝낸다.
"""

import hashlib
import secrets
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.clinical_session import ClinicalSession
from app.models.console import ConsoleSession
from app.models.local_account import LocalAccount
from app.services import audit_log, clock

COOKIE = "__Host-mediup-console"
WARNING_SECONDS = 120
ENTITY = "ConsoleSession"

# 의료진 02.01a 비밀번호 변경(의료진 세션이 만든다). 운영콘솔은 이 주소로 보내기만 한다
# 화면 A: 첫 로그인과 다시 발급 뒤 강제 변경
# 화면 B: 계정 정보에서 본인 변경(00.03 ③-1)
PASSWORD_FIRST = "/mediup/password/first"
PASSWORD_CHANGE = "/mediup/password"
FROM_CONSOLE = "?from=console"
# 00.01 [다른 계정 사용]이 가는 의료진 02.01. 로그인하면 운영콘솔로 돌아온다
CLINICAL_LOGIN = "/mediup/login" + FROM_CONSOLE

# ADMIN_SESSION_END(00.02) 사유. 운영콘솔 로그아웃은 ADMIN_LOGOUT(00.03)으로 따로 남는다
IDLE_TIMEOUT = "IDLE_TIMEOUT"
CLINICAL_SESSION_ENDED = "CLINICAL_SESSION_ENDED"


def password_first() -> str:
    return PASSWORD_FIRST + FROM_CONSOLE


def ended(db: AsyncSession, tenant: str, subject: str, reason: str) -> None:
    audit_log.record(
        db,
        audit_log.UPDATE,
        subject,
        entity=ENTITY,
        detail={"event": "ADMIN_SESSION_END", "reason": reason},
        principal_ref=f"operator:{tenant}:{subject}",
    )


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def now() -> datetime:
    return clock.now()


async def issue(
    db: AsyncSession,
    tenant: str,
    subject: str,
    account_version: int,
    minutes: int,
    *,
    previous: str | None = None,
    parent: str | None = None,
) -> tuple[str, datetime]:
    at = now()
    stale = ConsoleSession.expires_at <= at
    if previous:
        stale = stale | (ConsoleSession.token_hash == digest(previous))
    gone = await db.execute(
        delete(ConsoleSession)
        .where(stale)
        .returning(
            ConsoleSession.tenant, ConsoleSession.subject, ConsoleSession.expires_at
        )
        .execution_options(synchronize_session=False)
    )
    for org, who, until in gone.all():
        if until.replace(tzinfo=UTC) <= at:
            ended(db, org, who, IDLE_TIMEOUT)
    token = secrets.token_urlsafe(32)
    expiry = at + timedelta(minutes=minutes)
    db.add(
        ConsoleSession(
            token_hash=digest(token),
            tenant=tenant,
            subject=subject,
            account_version=account_version,
            parent_token_hash=parent,
            expires_at=expiry,
            created_at=at,
        )
    )
    return token, expiry


async def find(
    db: AsyncSession, token: str | None, tenant: str
) -> ConsoleSession | None:
    if not token:
        return None
    row = await db.scalar(
        select(ConsoleSession).where(
            ConsoleSession.token_hash == digest(token),
            ConsoleSession.tenant == tenant,
        )
    )
    if row is None or row.expires_at.replace(tzinfo=UTC) <= now():
        return None
    return row


async def close_stale(db: AsyncSession, token: str | None, tenant: str) -> bool:
    """쿠키가 가리키는 세션이 만료됐으면 지우고 ADMIN_SESSION_END 를 남긴다"""
    if not token:
        return False
    subject = await db.scalar(
        delete(ConsoleSession)
        .where(
            ConsoleSession.token_hash == digest(token),
            ConsoleSession.tenant == tenant,
            ConsoleSession.expires_at <= now(),
        )
        .returning(ConsoleSession.subject)
    )
    if subject is None:
        return False
    ended(db, tenant, subject, IDLE_TIMEOUT)
    return True


async def close_orphan(db: AsyncSession, row: ConsoleSession) -> None:
    """의료진 로그아웃이나 만료로 겸임 계정의 운영콘솔 세션도 끝났다(00.02)"""
    await db.execute(
        delete(ConsoleSession).where(ConsoleSession.token_hash == row.token_hash)
    )
    ended(db, row.tenant, row.subject, CLINICAL_SESSION_ENDED)


async def parent_alive(db: AsyncSession, row: ConsoleSession) -> bool:
    if not row.parent_token_hash:
        return True
    parent = await db.get(ClinicalSession, row.parent_token_hash)
    return parent is not None and parent.expires_at.replace(tzinfo=UTC) > now()


async def extend(db: AsyncSession, token_hash: str, minutes: int) -> datetime | None:
    at = now()
    deadline = at + timedelta(minutes=minutes)
    return await db.scalar(
        update(ConsoleSession)
        .where(ConsoleSession.token_hash == token_hash, ConsoleSession.expires_at > at)
        .values(expires_at=deadline)
        .execution_options(synchronize_session=False)
        .returning(ConsoleSession.expires_at)
    )


async def end(db: AsyncSession, token_hash: str) -> str | None:
    return await db.scalar(
        delete(ConsoleSession)
        .where(ConsoleSession.token_hash == token_hash)
        .returning(ConsoleSession.subject)
    )


async def revoke_all(db: AsyncSession, row: LocalAccount) -> int:
    """그 계정의 의료진 세션(겸임 계정이 연 운영콘솔 세션 포함)과 운영콘솔 세션을
    모두 끝낸다.

    접근 중지(02.03)와 임시 비밀번호 다시 발급(02.02 ⑤-7-2)이 쓴다.
    """
    reference = f"person:{row.tenant}:{row.subject}"
    parents = select(ClinicalSession.token_hash).where(
        ClinicalSession.subject == reference
    )
    console = await db.scalars(
        delete(ConsoleSession)
        .where(
            or_(
                (ConsoleSession.tenant == row.tenant)
                & (ConsoleSession.subject == row.subject),
                ConsoleSession.parent_token_hash.in_(parents),
            )
        )
        .returning(ConsoleSession.token_hash)
        .execution_options(synchronize_session=False)
    )
    ended = len(list(console))
    clinical = await db.scalars(
        delete(ClinicalSession)
        .where(
            or_(
                ClinicalSession.subject == reference,
                ClinicalSession.parent_token_hash.in_(parents),
            )
        )
        .returning(ClinicalSession.token_hash)
        .execution_options(synchronize_session=False)
    )
    return ended + len(list(clinical))


async def end_for(db: AsyncSession, tenant: str, subject: str) -> int:
    """접근 중지 · 계정 회수 때 그 계정의 운영콘솔 세션을 모두 끝낸다"""
    rows = await db.scalars(
        delete(ConsoleSession)
        .where(ConsoleSession.tenant == tenant, ConsoleSession.subject == subject)
        .returning(ConsoleSession.token_hash)
    )
    return len(list(rows))
