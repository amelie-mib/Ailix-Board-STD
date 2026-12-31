"""API-PUB-NOTICE-01 로그인 화면 공지(ADM 08.03 ⑬, 의료진 02.01 화면 B)

인증 없이 부른다. 게시 중이고 로그인 화면이 대상인 공지의 제목 · 기간 · 영향만
내려 준다. 작성자, 대상 설정, 내부 메모는 내려 주지 않는다(TEST-NOTICE-02).
공지 편집 화면은 묶음 9.
그때까지 '로그인 화면 대상'은 공지 저장소의 표시 위치에 login 이 있는 공지다(Q-116).
진행 중 장애, 예정 점검 순으로 서버가 정렬해 최대 2건(08.03 ⑬-1). 요청 빈도를 넘으면
429 `RATE_LIMITED`, 운영콘솔 기관이 없는 설치는 404.
조회가 실패해도 로그인 화면은 공지 없이 열린다(화면 쪽 처리).
"""

import threading
import time
from collections import defaultdict, deque
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.exceptions import AppException
from app.models.database import get_db
from app.models.hospital_notice import HospitalNotice

router = APIRouter(prefix="/api/v1/public", include_in_schema=False)
DB = Annotated[AsyncSession, Depends(get_db)]
LOGIN = "login"
INCIDENT = "incident"
MAX_LOGIN_NOTICES = 2  # 08.03 ⑬-1


class Limiter:
    """주소마다 최근 1분 요청 수. 복제본 1 전제라 프로세스 안에 둔다"""

    def __init__(self) -> None:
        self._seen: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def allow(self, who: str) -> bool:
        now = time.monotonic()
        with self._lock:
            seen = self._seen[who]
            while seen and now - seen[0] > 60:
                seen.popleft()
            if len(seen) >= settings.mediup_public_notice_rate_per_minute:
                return False
            seen.append(now)
            return True

    def reset(self) -> None:
        with self._lock:
            self._seen.clear()


limiter = Limiter()
_cache: dict[str, tuple[float, list[dict[str, Any]]]] = {}


def reset() -> None:
    limiter.reset()
    _cache.clear()


def forget() -> None:
    """공지를 게시하거나 내리면 캐시를 비워 바로 보이게 한다(08.03)"""
    _cache.clear()


def iso(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


async def current(db: AsyncSession, tenant: str) -> list[dict[str, Any]]:
    now = datetime.now(UTC)
    rows = await db.scalars(
        select(HospitalNotice)
        .where(
            HospitalNotice.tenant == tenant,
            HospitalNotice.ended_at.is_(None),
            HospitalNotice.published_version > 0,
            HospitalNotice.starts_at <= now,
            or_(HospitalNotice.ends_at.is_(None), HospitalNotice.ends_at > now),
        )
        .order_by(HospitalNotice.published_at.desc(), HospitalNotice.number)
    )
    found = []
    for row in rows:
        published = row.published or {}
        if LOGIN not in (published.get("placements") or []):
            continue
        # 인증 없이 보이므로 이 네 값만(08.03 ⑬). 종료 미정이면 endAt 을 싣지 않는다
        item: dict[str, Any] = {
            "title": published.get("title") or "",
            "startAt": iso(published.get("startsAt")),
            "impact": published.get("impact") or "",
        }
        end = iso(published.get("endsAt"))
        if end:
            item["endAt"] = end
        rank = 0 if published.get("kind") == INCIDENT else 1
        found.append((rank, item["startAt"] or "", item))
    # ⑬-1 진행 중 장애 먼저, 예정 점검 다음. 같은 구분은 시작 시각 순 [제안]. 최대 2건
    found.sort(key=lambda x: (x[0], x[1]))
    return [item for _, _, item in found[:MAX_LOGIN_NOTICES]]


@router.get("/notices/login")
async def login_notices(request: Request, db: DB) -> Response:
    tenant = settings.mediup_console_tenant
    if not tenant:
        return Response(status_code=404, headers={"Cache-Control": "no-store"})
    who = request.client.host if request.client else "unknown"
    if not limiter.allow(who):
        raise AppException(
            "RATE_LIMITED", "요청이 너무 많습니다. 잠시 뒤 다시 시도해 주세요.", 429
        )
    keep = settings.mediup_public_notice_cache_seconds
    hit = _cache.get(tenant)
    if keep and hit and time.monotonic() - hit[0] < keep:
        items = hit[1]
    else:
        items = await current(db, tenant)
        _cache[tenant] = (time.monotonic(), items)
    return JSONResponse(items, headers={"Cache-Control": f"public, max-age={keep}"})
