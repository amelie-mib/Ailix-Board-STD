"""병원 공지 (ADM 08.03, 의료진 03.01 · 03.02b 목록 위, 02.01 로그인 화면)

저장소는 v2.0 에서 만든 hospital_notices 를 그대로 쓴다. 초안(draft)과 게시본
(published)을 따로 두고, 수정 게시는 게시 판(published_version)을 올려 의료진이
닫았어도 다시 보이게 한다(08.03 상태 정의 '수정 게시').
표시 위치는 목록 위(list)와 로그인 화면(login) 두 곳뿐이다. 작업 화면 상단(work)에는
두지 않는다(12-14 PO 결정 D-03). 공지는 서비스를 막지 않는다.

의료진 화면이 쓰는 함수: `list_top` · `dismiss`. 로그인 화면 공지는
`app/routers/public_notices.py`(API-PUB-NOTICE-01).
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import exists, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sq_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.hospital_notice import HospitalNotice, NoticeDismissal
from app.models.mediup import Counter
from app.services import clock

MAINTENANCE, INCIDENT = "maintenance", "incident"
LIST, LOGIN = "list", "login"
# API 이름(API-ADM-NOTICE-01) ↔ 저장 이름
TYPES = {"MAINTENANCE": MAINTENANCE, "INCIDENT": INCIDENT}
TARGETS = {"LIST_TOP": LIST, "LOGIN": LOGIN}
TYPE_NAME = {v: k for k, v in TYPES.items()}
TARGET_NAME = {v: k for k, v in TARGETS.items()}
DRAFT, SCHEDULED, ACTIVE, ENDED = "DRAFT", "SCHEDULED", "ACTIVE", "ENDED"


def utc(value: datetime | None) -> datetime | None:
    return value if value is None or value.tzinfo else value.replace(tzinfo=UTC)


def stamp(value: datetime | None) -> str | None:
    found = utc(value)
    return found.isoformat() if found else None


def parse(text: str | None) -> datetime | None:
    """ISO 시각. 시간대가 없으면 병원 시간(08.03 ④ '병원 시간 기준'). UTC 로 돌려준다
    (SQLite 는 시간대를 버리고 글자로 비교하므로 저장 전에 맞춘다)"""
    if not text:
        return None
    value = datetime.fromisoformat(text)
    return (value if value.tzinfo else value.replace(tzinfo=clock.zone())).astimezone(
        UTC
    )


def local(text: str | None) -> str | None:
    """입력 칸에 넣을 병원 시간 'YYYY-MM-DDTHH:MM'"""
    value = parse(text)
    return value.astimezone(clock.zone()).strftime("%Y-%m-%dT%H:%M") if value else None


def state(n: HospitalNotice, now: datetime) -> str:
    """작성 중 / 예약(시작 전) / 게시 중 / 종료"""
    start, end = utc(n.starts_at), utc(n.ends_at)
    if not n.published_version:
        return DRAFT
    if n.ended_at or (end and end <= now):
        return ENDED
    return SCHEDULED if start and start > now else ACTIVE


@dataclass(frozen=True)
class Content:
    """설정 초안 한 벌(저장 모양은 v2.0 과 같다)"""

    kind: str
    title: str
    impact: str
    starts_at: datetime | None
    ends_at: datetime | None
    targets: tuple[str, ...]

    @classmethod
    def of(cls, data: dict[str, Any] | None) -> "Content":
        data = data or {}
        return cls(
            kind=data.get("kind") or MAINTENANCE,
            title=data.get("title") or "",
            impact=data.get("impact") or "",
            starts_at=parse(data.get("startsAt")),
            ends_at=parse(data.get("endsAt")),
            targets=tuple(
                p for p in data.get("placements") or [] if p in (LIST, LOGIN)
            ),
        )

    def stored(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "title": self.title,
            "impact": self.impact,
            "feature": "",
            "existingSummaryAccess": False,
            "startsAt": self.starts_at.isoformat() if self.starts_at else None,
            "endsAt": self.ends_at.isoformat() if self.ends_at else None,
            "audience": "all",
            "placements": list(self.targets),
        }

    def view(self) -> dict[str, Any]:
        start = self.starts_at.isoformat() if self.starts_at else None
        end = self.ends_at.isoformat() if self.ends_at else None
        return {
            "type": TYPE_NAME.get(self.kind, "MAINTENANCE"),
            "title": self.title,
            "impact": self.impact,
            "startAt": start,
            "endAt": end,
            "startLocal": local(start),
            "endLocal": local(end),
            "targets": [TARGET_NAME[t] for t in self.targets],
        }

    def missing(self) -> list[str]:
        """게시에 빠진 칸. 예정 점검은 종료 시각 필수, 장애 안내는 종료 미정 허용(⑦)"""
        out = []
        if not self.title.strip():
            out.append("title")
        if not self.impact.strip():
            out.append("impact")
        if self.starts_at is None:
            out.append("startAt")
        if self.kind == MAINTENANCE and self.ends_at is None:
            out.append("endAt")
        if not self.targets:
            out.append("targets")
        return out


def view(n: HospitalNotice, now: datetime) -> dict[str, Any]:
    draft = Content.of(n.draft)
    return {
        "id": n.number,
        "state": state(n, now),
        "revision": n.revision,
        "version": n.published_version,
        "draft": draft.view(),
        "published": Content.of(n.published).view() if n.published else None,
        # 게시본과 다른 초안이 있다(수정 게시 대기)
        "changed": bool(n.published) and n.published != n.draft,
        "publishedAt": stamp(n.published_at),
        "updatedAt": stamp(n.updated_at),
    }


async def serial(db: AsyncSession, tenant: str) -> None:
    """같은 병원 공지 게시를 한 줄로 세운다(겹침 검사)"""
    insert = pg_insert if db.get_bind().dialect.name == "postgresql" else sq_insert
    await db.execute(
        insert(Counter)
        .values(name="clinical_notices:" + tenant, value=0)
        .on_conflict_do_update(
            index_elements=[Counter.name], set_={"value": Counter.value}
        )
    )


async def overlapping(
    db: AsyncSession, tenant: str, n: HospitalNotice, content: Content, now: datetime
) -> bool:
    """같은 기간 · 같은 표시 위치에 게시 중이거나 예약된 다른 공지
    (⑦ 예외 '같은 기간 중복 공지: 경고 후 선택')"""
    start = max(content.starts_at or now, now)
    query = select(HospitalNotice).where(
        HospitalNotice.tenant == tenant,
        HospitalNotice.number != n.number,
        HospitalNotice.published_version > 0,
        HospitalNotice.ended_at.is_(None),
        or_(HospitalNotice.ends_at.is_(None), HospitalNotice.ends_at > start),
    )
    if content.ends_at:
        query = query.where(HospitalNotice.starts_at < content.ends_at)
    for other in await db.scalars(query):
        if set(content.targets) & set(Content.of(other.published).targets):
            return True
    return False


def suspect(content: Content) -> bool:
    """제목과 영향에 등록번호처럼 보이는 숫자 덩어리(⑬ 예외 [제안])"""
    from app.services.console.incidents import long_number

    return long_number(content.title, content.impact)


# ---------------------------------------------------------------- 의료진 화면


async def list_top(
    db: AsyncSession, tenant: str, subject_ref: str, now: datetime | None = None
) -> list[dict[str, Any]]:
    """03.01 · 03.02b 목록 위 공지. 로그인한 사용자 누구에게나 보인다. 본인이 닫은
    판은 빼고, 진행 중 장애 먼저, 예정 점검 다음, 같은 구분은 시작 시각 순"""
    now = now or datetime.now(UTC)
    dismissed = exists().where(
        NoticeDismissal.number == HospitalNotice.number,
        NoticeDismissal.subject == subject_ref,
        NoticeDismissal.version == HospitalNotice.published_version,
    )
    rows = await db.scalars(
        select(HospitalNotice).where(
            HospitalNotice.tenant == tenant,
            HospitalNotice.ended_at.is_(None),
            HospitalNotice.published_version > 0,
            HospitalNotice.starts_at <= now,
            or_(HospitalNotice.ends_at.is_(None), HospitalNotice.ends_at > now),
            ~dismissed,
        )
    )
    found = []
    for n in rows:
        content = Content.of(n.published)
        if LIST not in content.targets:
            continue
        item = {
            "id": n.number,
            "version": n.published_version,
            "type": TYPE_NAME.get(content.kind, "MAINTENANCE"),
            "title": content.title,
            "impact": content.impact,
            "startAt": content.starts_at.isoformat() if content.starts_at else None,
            "endAt": content.ends_at.isoformat() if content.ends_at else None,
            "updatedAt": stamp(n.published_at),
        }
        rank = 0 if content.kind == INCIDENT else 1
        found.append((rank, item["startAt"] or "", item))
    found.sort(key=lambda x: (x[0], x[1]))
    return [item for _, _, item in found]


async def dismiss(
    db: AsyncSession, tenant: str, number: str, version: int, subject_ref: str
) -> bool:
    """[닫기]: 그 판만 닫는다. 새 판이 게시되면 다시 보인다. 없는 공지는 False"""
    n = await db.get(HospitalNotice, number)
    if (
        n is None
        or n.tenant != tenant
        or n.published_version != version
        or state(n, datetime.now(UTC)) != ACTIVE
        or LIST not in Content.of(n.published).targets
    ):
        return False
    insert = pg_insert if db.get_bind().dialect.name == "postgresql" else sq_insert
    await db.execute(
        insert(NoticeDismissal)
        .values(number=n.number, version=version, subject=subject_ref)
        .on_conflict_do_nothing()
    )
    return True
