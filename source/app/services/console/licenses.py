"""라이선스와 시간 동기화 (ADM 05.03)

- 제품 라이선스: 반입한 파일(MENINBLOX 서명)을 검증해 통과하면 적용한다. 적용한 파일이
  없으면 '확인 불가'(미확인)다. 유효와 미확인을 구분한다(TEST-ADM-LIC-01).
- 엔진 라이선스: `GET /api/license/status`(인증 없는 경로, 운영콘솔 서버에서만 부름)를
  10분마다, 라이선스 오류를 받으면 바로 다시 조회한다. `valid` 가 false 면 새 접수 제한
  (LICENSE_EXPIRED)을 시작하고 true 면 푼다. 만료일은 알림과 남은 일수에만 쓴다.
  유예는 없다.
  엔진 키 등록 화면은 없다(AI 엔진사가 등록).
- 시간: 설치가 내부 시간원 상태를 적는 파일(`MEDIUP_TIME_SYNC_FILE`)을 읽는다. 없으면
  '확인 불가'이고, 06.01 · 08.03 은 경고 없이 서버 시각만 보인다(Q-223).
"""

import json
import logging
import time
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.console import EngineLicenseCheck, LicenseFile
from app.services import clock, outbound_tls
from app.services.console import intake_limit

logger = logging.getLogger(__name__)

VALID, EXPIRING, EXPIRED, UNKNOWN = "VALID", "EXPIRING", "EXPIRED", "UNKNOWN"
# 시간: 정상 / 차이 경고 / 동기화 실패 / 확인 불가
OK, DRIFT, SYNC_FAILED = "OK", "DRIFT", "SYNC_FAILED"
STATUS_PATH = "/api/license/status"
PRODUCT = "MediUp"
PASSED, FAILED = "PASSED", "FAILED"
# 검증 실패 사유(파일)
SIZE, HASH, FORMAT, SIGNATURE, NO_KEY, WRONG_PRODUCT, ALREADY_EXPIRED = (
    "SIZE",
    "HASH",
    "FORMAT",
    "SIGNATURE",
    "NO_KEY",
    "PRODUCT",
    "EXPIRED",
)
VERIFY_FAILED_TEXT = (
    "라이선스 파일을 확인할 수 없습니다. 반입 승인된 원본 파일인지 확인해 주세요."
)
EXPIRED_NOTICE = (
    "라이선스 갱신 전까지 새 자료를 처리할 수 없습니다. 기존 기록은 볼 수 있습니다."
)
MAX_FILE_BYTES = 64 * 1024


def label(seq: int) -> str:
    return f"LIC-{seq:03d}"


def days_left(end: date | None, today: date) -> int | None:
    return None if end is None else (end - today).days


def expiry_state(end: date | None, today: date) -> str:
    if end is None:
        return UNKNOWN
    left = (end - today).days
    if left < 0:
        return EXPIRED
    return EXPIRING if left <= settings.mediup_license_warn_days else VALID


# ---------------------------------------------------------------- 제품 라이선스


async def product(db: AsyncSession, tenant: str) -> LicenseFile | None:
    """적용 중인 제품 라이선스: 검증을 통과한 마지막 파일"""
    row: LicenseFile | None = await db.scalar(
        select(LicenseFile)
        .where(LicenseFile.tenant == tenant, LicenseFile.result == PASSED)
        .order_by(LicenseFile.seq.desc())
        .limit(1)
    )
    return row


def product_view(row: LicenseFile | None, today: date) -> dict[str, Any]:
    if row is None:
        return {"status": UNKNOWN, "applied": False}
    return {
        "status": expiry_state(row.expires_on, today),
        "applied": True,
        "ref": label(row.seq),
        "edition": row.edition,
        "version": row.version,
        "features": list(row.features or []),
        "expiresOn": row.expires_on.isoformat() if row.expires_on else None,
        "daysLeft": days_left(row.expires_on, today),
        "fileName": row.file_name,
        "sha256": row.sha256,
        "appliedAt": clock.aware(row.created_at).isoformat(),
    }


@dataclass(frozen=True)
class Checked:
    ok: bool
    reason: str | None = None
    body: dict[str, Any] | None = None


def check_file(raw: bytes, size: int, sha256: str, today: date) -> Checked:
    """파일 검증(⑫). 크기 · 해시 · 서명 · 제품 · 만료를 본다

    실패하면 적용하지 않는다.
    """
    import hashlib

    from app.services.console import signed

    if len(raw) != size or size > MAX_FILE_BYTES:
        return Checked(False, SIZE)
    if hashlib.sha256(raw).hexdigest() != sha256.lower():
        return Checked(False, HASH)
    try:
        body = signed.verified(signed.parse(raw), "license")
    except signed.Unsigned as exc:
        return Checked(False, exc.reason)
    if body.get("product") != PRODUCT:
        return Checked(False, WRONG_PRODUCT)
    try:
        expires = date.fromisoformat(str(body.get("expiresOn")))
    except ValueError:
        return Checked(False, FORMAT)
    if expires < today:
        return Checked(False, ALREADY_EXPIRED)
    return Checked(True, None, body)


# ---------------------------------------------------------------- 엔진 라이선스


@dataclass
class _Watch:
    at: float | None = None
    asked: bool = False


_watch = _Watch()


def request_check() -> None:
    """라이선스 관련 오류를 받았다. 다음 작업자 바퀴에서 바로 다시 조회한다(③)"""
    _watch.asked = True


def _due(force: bool) -> bool:
    now = time.monotonic()
    if (
        force
        or _watch.asked
        or _watch.at is None
        or now - _watch.at >= settings.mediup_engine_license_check_seconds
    ):
        _watch.at = now
        _watch.asked = False
        return True
    return False


def parse_date(value: object) -> date | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


async def fetch(transport: httpx.AsyncBaseTransport | None = None) -> dict[str, Any]:
    # 엔진 문서 읽기와 같은 TLS 설정(병원 내부 인증 기관 OUTBOUND_CA_FILE)
    async with httpx.AsyncClient(
        base_url=settings.engine_vendor_base_url,
        timeout=10.0,
        transport=transport,
        verify=outbound_tls.verify(),
    ) as client:
        response = await client.get(STATUS_PATH)
    response.raise_for_status()
    data = response.json()
    if not isinstance(data, dict):
        raise ValueError("license status")
    return data


async def engine_row(db: AsyncSession, tenant: str) -> EngineLicenseCheck | None:
    return await db.get(EngineLicenseCheck, tenant)


def engine_view(row: EngineLicenseCheck | None, today: date) -> dict[str, Any]:
    if row is None or not row.reachable:
        return {
            "status": UNKNOWN,
            "checkedAt": clock.aware(row.checked_at).isoformat() if row else None,
        }
    status = EXPIRED if row.valid is False else expiry_state(row.expiration_date, today)
    if row.valid is True and status in (UNKNOWN, EXPIRED):
        # 만료일은 알림과 남은 일수에만 쓴다. 유효 여부는 valid 가 정한다
        status = VALID
    return {
        "status": status,
        "valid": row.valid,
        "engineStatus": row.status,
        "version": row.version,
        "expirationDate": row.expiration_date.isoformat()
        if row.expiration_date
        else None,
        "registeredDate": row.registered_date.isoformat()
        if row.registered_date
        else None,
        "daysLeft": days_left(row.expiration_date, today),
        "checkedAt": clock.aware(row.checked_at).isoformat(),
    }


async def check_engine(
    db: AsyncSession,
    tenant: str,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> EngineLicenseCheck:
    """엔진 라이선스를 한 번 조회해 남기고 새 접수 제한을 맞춘다. 커밋은 부르는 쪽"""
    row = await engine_row(db, tenant)
    if row is None:
        row = EngineLicenseCheck(tenant=tenant, checked_at=clock.now(), reachable=False)
        db.add(row)
    row.checked_at = clock.now()
    try:
        data = await fetch(transport)
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("엔진 라이선스 조회 실패: %s", type(exc).__name__)
        row.reachable = False
        row.error = type(exc).__name__[:64]
        row.status = row.valid = row.version = None
        row.expiration_date = row.registered_date = None
    else:
        valid = data.get("valid")
        row.reachable = isinstance(valid, bool)
        row.valid = valid if isinstance(valid, bool) else None
        row.error = None if row.reachable else "FORMAT"
        status = data.get("status")
        row.status = str(status)[:32] if status is not None else None
        version = data.get("version")
        row.version = str(version)[:64] if version is not None else None
        row.expiration_date = parse_date(data.get("expirationDate"))
        row.registered_date = parse_date(data.get("registeredDate"))
    await db.flush()
    await enforce(db, tenant)
    return row


async def enforce(db: AsyncSession, tenant: str) -> None:
    """만료면 새 접수 제한(LICENSE_EXPIRED)을 켜고, 엔진 valid 가 true 이고 제품
    라이선스가 만료가 아니면 끈다. 조회하지 못했으면 지금 상태를 그대로 둔다"""
    today = clock.today()
    engine = await engine_row(db, tenant)
    engine_expired: bool | None = None
    if engine is not None and engine.reachable:
        engine_expired = engine.valid is False
    applied = await product(db, tenant)
    product_expired = (
        applied is not None and expiry_state(applied.expires_on, today) == EXPIRED
    )
    if engine_expired or product_expired:
        await intake_limit.start(db, tenant, intake_limit.LICENSE_EXPIRED)
    elif engine_expired is False:
        await intake_limit.end(db, tenant, intake_limit.LICENSE_EXPIRED)


async def poll(
    db: AsyncSession,
    tenant: str,
    *,
    force: bool = False,
    transport: httpx.AsyncBaseTransport | None = None,
) -> None:
    """작업자 바퀴마다 부른다. 간격이 지났거나 라이선스 오류를 받았을 때만 조회. 커밋"""
    if not _due(force):
        return
    await check_engine(db, tenant, transport=transport)
    await db.commit()


# ---------------------------------------------------------------- 시간과 인증서


def time_sync(now: datetime | None = None) -> dict[str, Any]:
    """④ ⑦ 시간원과 마지막 동기화

    값을 받지 못하면 '확인 불가'이고, 없는 값으로 경고하지 않는다.
    """
    now = now or clock.now()
    out: dict[str, Any] = {"status": UNKNOWN, "serverTime": now.isoformat()}
    name = settings.mediup_time_sync_file
    if not name:
        return out
    try:
        data = json.loads(Path(name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return out
    if not isinstance(data, dict) or not isinstance(data.get("synced"), bool):
        return out
    offset = data.get("offsetSeconds")
    offset = float(offset) if isinstance(offset, int | float) else None
    synced_at = data.get("lastSyncAt")
    source = data.get("source")
    out.update(
        source=str(source)[:80] if source else None,
        lastSyncAt=str(synced_at)[:40] if synced_at else None,
        offsetSeconds=offset,
    )
    if not data["synced"]:
        out["status"] = SYNC_FAILED
    elif offset is None:
        out["status"] = UNKNOWN
    elif abs(offset) > settings.mediup_time_drift_warn_seconds:
        out["status"] = DRIFT
    else:
        out["status"] = OK
    return out


def clock_mismatch(view: dict[str, Any] | None = None) -> bool:
    """06.01 · 08.03 에 시계 불일치를 알릴지. 값을 받지 못했으면 알리지 않는다"""
    return (view or time_sync())["status"] in (DRIFT, SYNC_FAILED)


def certificates(items: list[dict[str, Any]], today: date) -> list[dict[str, Any]]:
    """⑧ 인증서: 07.06 ⑦ 에서 입력한 만료일. 만료 30일 전부터 만료 임박"""
    out = []
    for item in items:
        end = parse_date(item.get("expiresOn"))
        left = days_left(end, today)
        if end is None:
            status = UNKNOWN
        elif left is not None and left < 0:
            status = EXPIRED
        elif left is not None and left <= settings.mediup_cert_warn_days:
            status = EXPIRING
        else:
            status = VALID
        out.append(
            {
                "name": item.get("name"),
                "expiresOn": end.isoformat() if end else None,
                "daysLeft": left,
                "plan": item.get("plan"),
                "status": status,
            }
        )
    return out


async def expiring(db: AsyncSession, tenant: str) -> dict[str, list[str]]:
    """05.04 만료 알림 기준 [PO 기본값]과 01.01 확인 항목. 만료 임박 · 만료만 센다"""
    from app.services.console import setup

    today = clock.today()
    found: dict[str, list[str]] = {"license": [], "certificate": []}
    applied = product_view(await product(db, tenant), today)
    if applied["status"] in (EXPIRING, EXPIRED):
        found["license"].append("PRODUCT")
    engine = engine_view(await engine_row(db, tenant), today)
    if engine["status"] in (EXPIRING, EXPIRED) or (
        engine.get("daysLeft") is not None
        and engine["daysLeft"] <= settings.mediup_license_warn_days
    ):
        found["license"].append("ENGINE")
    sheet = await setup.sheet(db, tenant)
    for cert in certificates(sheet.certificates or [], today):
        if cert["status"] in (EXPIRING, EXPIRED):
            found["certificate"].append(str(cert["name"] or ""))
    return found


def aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)
