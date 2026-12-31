"""인입 규칙 위반 묶음 조회(ADM 04.01, 의료진 03.02b ⑪, 12-14 PO 지시 4번)

감시(watcher)가 남긴 미해결 위반 줄을 환자 폴더 하나 · 사유 하나 단위로 묶는다.
폴더 위치는 진료과/담당의 폴더까지만 남아 있고 환자 폴더 이름과 파일명은 없다.
운영콘솔에는 폴더 위치를 내지 않는다(건수와 사유만).
"""

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.console import IntakeFile
from app.services.console import watcher

# 기준값을 붙이는 사유와 단위(03.02b ⑪ '크기 초과(파일당 {최대 용량}까지)')
LIMIT_UNITS = {watcher.TOO_LARGE: "MB", watcher.TOO_MANY: "FILES"}


@dataclass(frozen=True)
class Group:
    source_ref: str
    key: str
    reason: str
    folder: str
    owner_ref: str | None
    file_count: int
    limit: int | None
    saved_at: datetime | None

    @property
    def ref(self) -> str:
        """줄 표지. 해시 앞자리와 사유(같은 폴더에 사유가 둘이면 두 줄)"""
        return f"{self.key[:16]}-{self.reason}"

    def threshold(self) -> dict[str, object] | None:
        unit = LIMIT_UNITS.get(self.reason)
        if unit is None or self.limit is None:
            return None
        return {"value": self.limit, "unit": unit}


async def open_groups(
    db: AsyncSession,
    tenant: str,
    sources: set[str] | None = None,
    start: datetime | None = None,
    end: datetime | None = None,
) -> list[Group]:
    """미해결 위반 묶음. 저장 시각은 묶음의 마지막 파일, 새것부터"""
    query = (
        select(
            IntakeFile.source_ref,
            IntakeFile.group_key,
            IntakeFile.reason,
            func.min(IntakeFile.folder),
            func.min(IntakeFile.owner_ref),
            func.sum(func.coalesce(IntakeFile.files, 1)),
            func.max(IntakeFile.limit_value),
            func.max(func.coalesce(IntakeFile.saved_at, IntakeFile.created_at)),
        )
        .where(
            IntakeFile.tenant == tenant,
            IntakeFile.outcome == watcher.VIOLATION,
            IntakeFile.violation_state == watcher.OPEN,
        )
        .group_by(IntakeFile.source_ref, IntakeFile.group_key, IntakeFile.reason)
    )
    if sources is not None:
        query = query.where(IntakeFile.source_ref.in_(sorted(sources)))
    if start is not None:
        query = query.where(IntakeFile.created_at >= start)
    if end is not None:
        query = query.where(IntakeFile.created_at < end)
    found = [
        Group(
            source_ref=source_ref,
            key=key or "",
            reason=reason or watcher.FOLDER_NAME,
            folder=folder or watcher.HIDDEN,
            owner_ref=owner,
            file_count=int(count or 0),
            limit=limit,
            saved_at=saved,
        )
        for source_ref, key, reason, folder, owner, count, limit, saved in (
            await db.execute(query)
        ).tuples()
    ]
    found.sort(key=lambda g: g.saved_at.isoformat() if g.saved_at else "", reverse=True)
    return found


@dataclass(frozen=True)
class Summary:
    """04.01 한 줄: 받는 곳과 위반 사유가 같으면 한 줄(Figma 04.01, OD-02)"""

    source_ref: str
    reason: str
    open_count: int
    limit: int | None
    last_saved_at: datetime | None

    def threshold(self) -> dict[str, object] | None:
        unit = LIMIT_UNITS.get(self.reason)
        if unit is None or self.limit is None:
            return None
        return {"value": self.limit, "unit": unit}


def summarize(groups: list[Group]) -> list[Summary]:
    """미해결 건수는 묶음(환자 폴더 하나 · 사유 하나) 수. 01.01 확인 항목과 같은 단위"""
    merged: dict[tuple[str, str], list[Group]] = {}
    for group in groups:
        merged.setdefault((group.source_ref, group.reason), []).append(group)
    out = []
    for (source_ref, reason), members in merged.items():
        saved = [g.saved_at for g in members if g.saved_at is not None]
        limits = [g.limit for g in members if g.limit is not None]
        out.append(
            Summary(
                source_ref=source_ref,
                reason=reason,
                open_count=len(members),
                limit=max(limits) if limits else None,
                last_saved_at=max(saved) if saved else None,
            )
        )
    out.sort(
        key=lambda x: x.last_saved_at.isoformat() if x.last_saved_at else "",
        reverse=True,
    )
    return out
