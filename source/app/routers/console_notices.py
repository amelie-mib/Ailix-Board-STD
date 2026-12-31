"""운영콘솔 내부 공지와 유지보수 안내 API (ADM 08.03)

API-ADM-NOTICE-01(가칭). 실제 경로는 docs/api-map.md.
운영자가 열고, 저장 · 게시 · 게시 종료는 추가 권한 '공지 게시'가 있어야 한다.
목록 위(의료진 03.01 · 03.02b)와 로그인 화면(의료진 02.01 화면 B)에만 보이고,
로그인 화면 공지는 인증 없이 제목 · 기간 · 영향만 내려간다(public_notices).
공지는 서비스를 막지 않는다.
"""

from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sq_insert

from app.dependencies.console import ConsoleActor, require_roles
from app.exceptions import AppException
from app.models.hospital_notice import HospitalNotice
from app.routers import public_notices
from app.routers.console_accounts import DB, reply
from app.routers.console_audit import extras
from app.services import audit_log
from app.services.console import health, licenses, policy, roles
from app.services.console import notices as store

router = APIRouter(prefix="/api/v1/console/notices", include_in_schema=False)
Operator = Annotated[ConsoleActor, Depends(require_roles(roles.OPERATOR))]
ENTITY = "HospitalNotice"
POST = "notice_post"
PAGE = 50

TypeName = Literal["MAINTENANCE", "INCIDENT"]
TargetName = Literal["LIST_TOP", "LOGIN"]


def forbidden() -> AppException:
    return AppException("NOTICE_FORBIDDEN", "공지 게시 권한이 없습니다.", 403)


def missing() -> AppException:
    return AppException("NOTICE_NOT_FOUND", "공지를 찾을 수 없습니다.", 404)


def changed() -> AppException:
    return AppException(
        "NOTICE_CHANGED", "다른 변경이 반영됐습니다. 최신 공지를 확인해 주세요.", 409
    )


def time_invalid() -> AppException:
    return AppException(
        "NOTICE_TIME_INVALID", "종료 시각이 시작 시각보다 빠릅니다.", 422
    )


class DraftIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    type: TypeName = "MAINTENANCE"
    title: str = Field(default="", max_length=100)
    impact: str = Field(default="", max_length=600)
    startAt: str | None = Field(default=None, max_length=40)
    endAt: str | None = Field(default=None, max_length=40)
    targets: list[TargetName] = Field(default=["LIST_TOP", "LOGIN"], max_length=2)

    @field_validator("startAt", "endAt")
    @classmethod
    def readable(cls, value: str | None) -> str | None:
        if not value:
            return None
        try:
            store.parse(value)
        except ValueError as exc:
            raise ValueError("시각 형식") from exc
        return value

    def content(self) -> store.Content:
        if len(self.targets) != len(set(self.targets)):
            raise AppException(
                "NOTICE_TARGET_INVALID", "표시 대상을 확인해 주세요.", 422
            )
        start, end = store.parse(self.startAt), store.parse(self.endAt)
        if start and end and end < start:
            raise time_invalid()
        return store.Content(
            kind=store.TYPES[self.type],
            title=self.title,
            impact=self.impact,
            starts_at=start,
            ends_at=end,
            targets=tuple(
                store.TARGETS[t] for t in ("LIST_TOP", "LOGIN") if t in self.targets
            ),
        )


class SaveIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=0)
    draft: DraftIn


class RevisionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=0)


class PublishIn(RevisionIn):
    allowOverlap: bool = False
    allowSuspect: bool = False
    # 시스템 시각 불일치(05.03) 경고를 보고도 게시
    allowClock: bool = False


def record(db: DB, actor: ConsoleActor, n: HospitalNotice, event: str) -> None:
    """NOTICE_CREATED · NOTICE_PUBLISHED · NOTICE_UPDATED · NOTICE_ENDED. 제목과 영향
    본문은 남기지 않는다(구분 · 대상 · 판 번호만)"""
    content = store.Content.of(n.draft)
    audit_log.record(
        db,
        audit_log.UPDATE,
        n.number,
        actor=actor.login,
        entity=ENTITY,
        detail={
            "event": event,
            "tenant": actor.tenant,
            "type": store.TYPE_NAME.get(content.kind),
            "targets": [store.TARGET_NAME[t] for t in content.targets],
            "version": n.published_version,
            "revision": n.revision,
        },
        principal_ref=actor.ref,
    )


async def may_post(db: DB, actor: ConsoleActor) -> bool:
    return POST in await extras(db, actor)


async def poster(db: DB, actor: ConsoleActor) -> None:
    if not await may_post(db, actor):
        raise forbidden()


async def owned(db: DB, actor: ConsoleActor, number: UUID) -> HospitalNotice | None:
    n = await db.get(HospitalNotice, str(number), populate_existing=True)
    if n is not None and n.tenant != actor.tenant:
        raise missing()
    return n


@router.get("")
async def list_notices(actor: Operator, db: DB) -> JSONResponse:
    """공지 목록. 게시 중 · 예약 먼저, 그다음 작성 중, 종료는 최근 것"""
    now = datetime.now(UTC)
    rows = list(
        await db.scalars(
            select(HospitalNotice)
            .where(HospitalNotice.tenant == actor.tenant)
            .order_by(HospitalNotice.updated_at.desc(), HospitalNotice.number)
            .limit(PAGE)
        )
    )
    order = {store.ACTIVE: 0, store.SCHEDULED: 1, store.DRAFT: 2, store.ENDED: 3}
    items = sorted(
        (store.view(n, now) for n in rows), key=lambda v: order[str(v["state"])]
    )
    return reply(
        {
            "items": items,
            "can": {"post": await may_post(db, actor)},
            "serverTime": now.isoformat(),
            # ④ 시각 타일: 05.03 시간 동기화. 값을 받지 못하면 경고 없이 서버 시각만
            "clock": licenses.time_sync()["status"],
        }
    )


@router.get("/prefill")
async def prefill(
    actor: Operator, db: DB, component: Annotated[str, Query(max_length=40)]
) -> JSONResponse:
    """⑥ 05.02 에서 넘어오면 기능별 영향을 채운다. 영향 있는 기능만 낸다"""
    if not health.is_known(component):
        raise missing()
    parts = await health.collect(db, actor.tenant, None)
    part = next(p for p in parts if p.id == component)
    impact = health.impact(part, await policy.qa_allowed(db))
    calm = health.impact(health.Component(component, health.OK, None), False)
    return reply(
        {
            "component": component,
            "status": part.status,
            "impact": {k: v for k, v in impact.items() if v != calm.get(k)},
        }
    )


@router.get("/{number}")
async def detail(number: UUID, actor: Operator, db: DB) -> JSONResponse:
    n = await owned(db, actor, number)
    if n is None:
        raise missing()
    return reply(store.view(n, datetime.now(UTC)))


@router.put("/{number}")
async def save(number: UUID, body: SaveIn, actor: Operator, db: DB) -> JSONResponse:
    """⑪ [임시 저장]. 번호는 화면이 만든 요청 번호(requestId)라 다시 보내도 한 건"""
    await poster(db, actor)
    content = body.draft.content()
    await store.serial(db, actor.tenant)
    n = await owned(db, actor, number)
    now = datetime.now(UTC)
    stored = content.stored()
    if n and n.draft == stored and n.revision in (body.revision, body.revision + 1):
        return reply(store.view(n, now))
    if (n.revision if n else 0) != body.revision:
        raise changed()
    create = n is None
    if n is None:
        insert = pg_insert if db.get_bind().dialect.name == "postgresql" else sq_insert
        made = await db.scalar(
            insert(HospitalNotice)
            .values(
                number=str(number),
                tenant=actor.tenant,
                revision=0,
                published_version=0,
                draft=stored,
                updated_at=now,
            )
            .on_conflict_do_nothing()
            .returning(HospitalNotice.number)
        )
        if made is None:
            raise missing()
        n = await db.get(HospitalNotice, str(number))
        assert n is not None
    n.draft, n.updated_at = stored, now
    n.revision += 1
    record(db, actor, n, "NOTICE_CREATED" if create else "NOTICE_DRAFT_SAVED")
    await db.commit()
    return reply(store.view(n, now))


async def current(
    db: DB, actor: ConsoleActor, number: UUID, revision: int
) -> HospitalNotice:
    await store.serial(db, actor.tenant)
    n = await owned(db, actor, number)
    if n is None:
        raise missing()
    if n.revision != revision:
        raise changed()
    return n


@router.post("/{number}/publish")
async def publish(
    number: UUID, body: PublishIn, actor: Operator, db: DB
) -> JSONResponse:
    """⑩ 미리보기 → [게시]. 시작 전이면 예약, 지났으면 바로 게시 중"""
    await poster(db, actor)
    n = await current(db, actor, number, body.revision)
    now = datetime.now(UTC)
    content = store.Content.of(n.draft)
    if content.missing():
        raise AppException(
            "NOTICE_INCOMPLETE",
            "시작과 종료 시각과 게시 대상을 확인해 주세요.",
            422,
            details={"fields": content.missing()},
        )
    if content.starts_at and content.ends_at and content.ends_at < content.starts_at:
        raise time_invalid()
    if content.ends_at and content.ends_at <= now:
        raise AppException(
            "NOTICE_WINDOW_ENDED",
            "종료 시각이 지났습니다. 게시 기간을 확인해 주세요.",
            422,
        )
    if not body.allowSuspect and store.suspect(content):
        raise AppException(
            "NOTICE_SUSPECT_PHI",
            "제목이나 영향에 등록번호로 보이는 숫자가 있습니다.",
            409,
        )
    if not body.allowOverlap and await store.overlapping(
        db, actor.tenant, n, content, now
    ):
        raise AppException(
            "NOTICE_OVERLAP",
            "같은 기간과 대상에 게시하는 다른 공지가 있습니다. 함께 게시하시겠습니까?",
            409,
        )
    if not body.allowClock and licenses.clock_mismatch():
        # 시스템 시각 불일치(05.03): 게시 전 경고. 값을 받지 못하면 경고하지 않는다
        raise AppException(
            "NOTICE_CLOCK_MISMATCH",
            "시스템 시각이 내부 시간원과 맞지 않습니다. 게시 시각을 확인해 주세요.",
            409,
        )
    first = n.published_version == 0
    n.published = dict(n.draft)
    n.starts_at = content.starts_at
    n.ends_at = content.ends_at
    n.ended_at = None
    n.published_at = now
    n.updated_at = now
    n.revision += 1
    n.published_version += 1
    record(db, actor, n, "NOTICE_PUBLISHED" if first else "NOTICE_UPDATED")
    await db.commit()
    public_notices.forget()
    return reply(store.view(n, now))


@router.post("/{number}/end")
async def end(number: UUID, body: RevisionIn, actor: Operator, db: DB) -> JSONResponse:
    """⑫ [게시 종료]: 확인 뒤 즉시 내린다"""
    await poster(db, actor)
    n = await current(db, actor, number, body.revision)
    now = datetime.now(UTC)
    if store.state(n, now) not in (store.ACTIVE, store.SCHEDULED):
        raise changed()
    n.ended_at = now
    n.updated_at = now
    n.revision += 1
    record(db, actor, n, "NOTICE_ENDED")
    await db.commit()
    public_notices.forget()
    return reply(store.view(n, now))
